"""Assistant page and Capture composer: HIG regressions (fictional data).

The model is never run: the assistant controller's ``send`` is replaced by a
stand-in that only marks it busy, and answers arrive through its signals.
"""
import threading

import pytest
from test_gui import TODAY, app, lib, win  # noqa: F401
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from forest import i18n
from forest.gui import capture_page as C
from forest.llm import prompts


# ------------------------------------------------------------ helpers
def fake_model(page):
    """Let the page send without a model; returns the list of requests."""
    ctl = page.ctl
    sent = []
    ctl.ready = lambda: True

    def send(task, question, notes, people=(), language="", channel="", **kw):
        sent.append((task, question, [n.filename for n in notes]))
        ctl._busy = True
        ctl._stop = threading.Event()
        return ""
    ctl.send = send
    page._update_buttons()
    return sent


def finish(page, text="", err="", stopped=False):
    for piece in ([text] if text else []):
        page.ctl.piece.emit(piece)
    page.ctl._busy = False
    page.ctl.finished.emit(err, stopped)


def pick_task(page, task):
    page.task.buttons[prompts.TASKS.index(task)].click()


def shown(win, app, width=1180, height=860):
    win.resize(width, height)
    win.show()
    app.processEvents()
    return win


def top(widget, ref):
    return widget.mapTo(ref, widget.rect().topLeft()).y()


# ----------------------------------------------------------- assistant
def test_task_switch_keeps_what_was_typed_and_picked(win):
    assert win.show_assistant()
    page = win.assistant_page
    page.question.setPlainText("A long question I don't want to lose")
    page.who.set_stems(["lena-fischer"])
    pick_task(page, prompts.ASK)
    pick_task(page, prompts.DRAFT)
    assert page.question.toPlainText() == "A long question I don't want to lose"
    assert page.who.stems() == ["lena-fischer"]
    assert page.question.accessibleName() == "补充说明"
    pick_task(page, prompts.CHAT)
    assert page.question.accessibleName() == "问题"


def test_return_breaks_line_ctrl_return_sends_and_esc_stops(win, app):
    shown(win, app)
    assert win.show_assistant()
    page = win.assistant_page
    sent = fake_model(page)
    pick_task(page, prompts.CHAT)
    win.activateWindow()
    page.question.setFocus()
    app.processEvents()
    QTest.keyClicks(page.question, "first line")
    QTest.keyClick(page.question, Qt.Key.Key_Return)      # a multi-line box: Return is a new line
    QTest.keyClicks(page.question, "second")
    assert page.question.toPlainText() == "first line\nsecond" and not sent
    page.refresh_notes()                      # what the 250 ms timer does
    assert page.send_hint.text() == "Ctrl+Enter 发送"
    QTest.keyClick(page.question, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert sent and sent[-1][1] == "first line\nsecond"
    # One busy line (in the answer card), a moving bar, and how to stop.
    assert page.answer_state.text() == "正在回答…" and page.send_hint.text() == "按 Esc 停止"
    assert page.busy_bar.isVisibleTo(page) and page.esc.isEnabled()
    assert not page.btn_copy.isVisibleTo(page)        # nothing to copy yet
    assert not page.answer.isVisibleTo(page)          # no empty box before the first words
    page.ctl.piece.emit("Partial")
    assert page.answer.isVisibleTo(page)
    page.esc.activated.emit()
    assert page.ctl._stop.is_set()
    finish(page, stopped=True)
    assert not page.esc.isEnabled() and not page.busy_bar.isVisibleTo(page)
    assert page.answer_state.text() == "已停止，回答不完整。"
    win.hide()


def test_chat_question_comes_back_when_no_answer_came(win):
    assert win.show_assistant()
    page = win.assistant_page
    fake_model(page)
    pick_task(page, prompts.CHAT)
    page.question.setPlainText("first line\nsecond")
    page.send()
    assert page.question.toPlainText() == ""          # a chat question leaves the box
    finish(page, stopped=True)
    assert page.question.toPlainText() == "first line\nsecond"


def test_ctrl_return_with_nothing_to_send_does_nothing(win, app):
    shown(win, app)
    assert win.show_assistant()
    page = win.assistant_page
    sent = fake_model(page)
    pick_task(page, prompts.ASK)
    page.question.setPlainText("")
    win.activateWindow()
    page.question.setFocus()
    app.processEvents()
    QTest.keyClick(page.question, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not sent and page.question.toPlainText() == ""
    assert page.send_hint.text() == "先写下问题"
    win.hide()


def test_error_turn_reads_as_an_error_and_offers_try_again(win):
    assert win.show_assistant()
    page = win.assistant_page
    sent = fake_model(page)
    pick_task(page, prompts.CHAT)
    page.question.setPlainText("hello")
    page.send()
    finish(page, err="连接断开")
    assert page.answer_state.text() == "连接断开" and page.answer_state.property("tone") == "error"
    assert not page.answer.isVisibleTo(page) and page.btn_retry.isVisibleTo(page)
    assert not page.btn_copy.isVisibleTo(page)
    assert page.question.toPlainText() == "hello"
    page.btn_retry.click()
    assert len(sent) == 2 and sent[-1][1] == "hello"
    finish(page, text="hi there")
    assert page.answer_state.property("tone") is None and not page.btn_retry.isVisibleTo(page)
    assert page.btn_copy.isVisibleTo(page) and page.btn_copy.isEnabled()
    assert page.answer.isVisibleTo(page)


def test_answer_view_is_reachable_and_named(win):
    assert win.show_assistant()
    view = win.assistant_page.answer
    flags = view.textInteractionFlags()
    assert flags & Qt.TextInteractionFlag.TextSelectableByKeyboard
    assert flags & Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    assert view.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert view.accessibleName() == "回答"
    assert view.isReadOnly()


def test_fields_and_chips_have_spoken_names(win):
    assert win.show_assistant()
    page = win.assistant_page
    pick_task(page, prompts.DRAFT)
    page.who.set_stems(["lena-fischer"])
    assert page.language.accessibleName() == "语言"
    assert page.who.input.accessibleName() == "关于谁"
    assert page.tag.accessibleName() == "标签"
    assert page.channel.accessibleName() == page.compact_channel.accessibleName() == "消息类型"
    chip = page.who.chips()[0]
    assert chip.accessibleName() == "去掉 Lena Fischer" and "×" not in chip.accessibleName()


def test_english_labels_show_ampersand_and_title_case(win):
    i18n.set_language("en")
    try:
        from forest.gui.assistant_page import AssistantPage
        page = AssistantPage(win.assistant, win.models, prompter=win.prompter)
        texts = [b.text() for b in page.task.buttons]
        assert texts == ["Free Chat", "People Q&&A", "Message Draft", "Meeting Prep"]
        assert [page.compact_task.itemText(i) for i in range(4)][1] == "People Q&A"
        assert page.btn_model.text() == "Manage Models"
        page.deleteLater()
    finally:
        i18n.set_language("zh")


def test_tag_row_lines_up_and_hides_with_its_hairline(win, app):
    shown(win, app)
    assert win.show_assistant()
    page = win.assistant_page
    pick_task(page, prompts.ASK)
    app.processEvents()
    card = page.ask_card
    labels = [w for w in card.findChildren(type(page.answer_state))
              if w.objectName() == "FieldLabel" and w.isVisibleTo(card)]
    rights = {w.mapTo(card, w.rect().topRight()).x() for w in labels}
    assert len(labels) >= 3 and len(rights) == 1, rights
    assert page.tag_line.isVisibleTo(card)
    pick_task(page, prompts.CHAT)
    assert not page.tag_row.isVisibleTo(card) and not page.tag_line.isVisibleTo(card)


def test_notes_sent_stay_between_question_and_answer(win, app):
    shown(win, app)
    assert win.show_assistant()
    page = win.assistant_page
    fake_model(page)
    pick_task(page, prompts.ASK)
    page.question.setPlainText("Lena")
    page.send()
    finish(page, text="An answer")
    app.processEvents()
    ref = page.scroll.widget()
    assert top(page.ask_card, ref) < top(page.notes_card, ref) < top(page.answer_card, ref)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_language_row_switches_to_popup_when_narrow(win, app, lang):
    i18n.set_language(lang)
    try:
        from forest.gui.assistant_page import AssistantPage
        page = AssistantPage(win.assistant, win.models, prompter=win.prompter)
        pick_task(page, prompts.DRAFT)
        page.resize(1180, 800)
        page.show()
        app.processEvents()
        assert page.channel.isVisibleTo(page) and not page.compact_channel.isVisibleTo(page)
        page.resize(480, 800)                # e.g. the sidebar shown by hand in a 720 px window
        app.processEvents()
        assert page.compact_channel.isVisibleTo(page) and not page.channel.isVisibleTo(page)
        assert not page.scroll.horizontalScrollBar().isVisible()
        assert page.language.width() >= page.language.fontMetrics().horizontalAdvance("English")
        page.compact_channel.activated.emit(prompts.CHANNELS.index("email"))
        assert page.current_channel() == "email"
        page.resize(1180, 800)
        app.processEvents()
        assert page.channel.buttons[prompts.CHANNELS.index("email")].isChecked()
        page.close()
        page.deleteLater()
    finally:
        i18n.set_language("zh")


def test_citations_show_names_but_copy_keeps_the_text(win):
    assert win.show_assistant()
    page = win.assistant_page
    fake_model(page)
    pick_task(page, prompts.ASK)
    page.question.setPlainText("Lena")
    page.refresh_notes()
    page.send()
    stems = [c.person.stem for c in page._used]
    assert "lena-fischer" in stems
    finish(page, text="She works in forestry [lena-fischer.md]. Also [unknown.md].")
    shown_text = page.answer.toPlainText()
    assert "[Lena Fischer]" in shown_text and "lena-fischer.md" not in shown_text
    assert "[unknown.md]" in shown_text                  # not sent: left as written
    assert page._answer.endswith("[lena-fischer.md]. Also [unknown.md].")


# ------------------------------------------------------------- capture
def test_capture_edit_keeps_review_and_says_it_is_stale(win, monkeypatch):
    from forest.llm.capture import Match
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([Match("Alex", [], "new")], ""))
    cards = list(page.cards)
    page.input.insertPlainText("!")
    assert page.cards == cards and not page.review.isHidden()
    assert page.status.text() == "原文已修改。重新整理后建议才会更新。"
    assert page.analyze.isEnabled()


def test_capture_busy_locks_text_and_esc_cancels(win, monkeypatch):
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    page.busy(True)
    stop = page.stop = threading.Event()
    assert page.input.isReadOnly() and page.busy_bar.isVisibleTo(page) and page.esc.isEnabled()
    assert not page.clear_button.isEnabled()          # Cancel or Esc stops a run
    page.esc.activated.emit()
    assert stop.is_set() and page.stop is None
    assert not page.input.isReadOnly() and not page.esc.isEnabled()
    assert page.input.toPlainText() == "Alex likes tea"


def test_capture_long_paste_is_kept_to_be_shortened(win):
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("x" * 2001)
    assert len(page.input.toPlainText()) == 2001
    assert page.counter.property("tone") == "error" and page.status.property("tone") == "error"
    assert not page.analyze.isEnabled()
    page.input.setPlainText("x" * 2000)
    assert page.counter.property("tone") is None and page.analyze.isEnabled()


def test_capture_clear_can_be_undone_and_asks_over_a_review(win, monkeypatch):
    from forest.llm.capture import Match
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("")
    assert not page.clear_button.isEnabled()
    page.input.setPlainText("Alex likes tea")
    assert page.clear_button.isEnabled()
    page.clear_button.click()
    assert page.input.toPlainText() == "" and page.input.document().isUndoAvailable()
    page.input.undo()
    assert page.input.toPlainText() == "Alex likes tea"
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([Match("Alex", [], "new")], ""))
    asked = []
    monkeypatch.setattr(C, "confirm", lambda *a, **k: (asked.append((a, k)), False)[1])
    page.clear_button.click()
    assert asked and asked[0][1].get("destructive") and page.cards
    assert page.input.toPlainText() == "Alex likes tea"


def test_capture_reset_still_wipes_undo(win):
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("private")
    page.reset()
    assert page.input.toPlainText() == "" and not page.input.document().isUndoAvailable()


def test_capture_tab_leaves_the_text_box(win, app):
    shown(win, app)
    assert win.show_capture()
    page = win.capture_page
    page.input.setFocus()
    app.processEvents()
    QTest.keyClick(page.input, Qt.Key.Key_Tab)
    app.processEvents()
    assert "\t" not in page.input.toPlainText() and win.focusWidget() is not page.input


def test_capture_errors_and_model_state_read_clearly(win):
    assert win.show_capture()
    page = win.capture_page
    assert page.model.text().startswith("模型：")
    page.set_status("正在整理…")
    assert page.status.property("tone") is None
    page.set_status("模型连接异常，请检查模型状态后重试。")
    assert page.status.property("tone") == "error"
    page.set_status("")
    assert page.status.property("tone") is None


def test_capture_reference_disclosure_sits_above_its_list(win, app, monkeypatch):
    shown(win, app)
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    app.processEvents()
    assert page.ref_button.isVisibleTo(page) and page.ref_button.text().startswith("▸")
    page.ref_button.click()
    app.processEvents()
    assert page.refs.isVisibleTo(page) and page.ref_button.text().startswith("▾")
    assert top(page.ref_button, page) < top(page.refs, page)
    assert page.refs.accessibleName() == "用于匹配的资料"


def test_people_chips_come_before_the_name_box_in_tab_order(win, app):
    shown(win, app)
    assert win.show_assistant()
    page = win.assistant_page
    pick_task(page, prompts.ASK)                    # a task with the tag row
    page.who.set_stems(["lena-fischer", "alex-morgan"])
    page.who.set_stems(["lena-fischer", "alex-morgan", "chen-yu"])     # rebuilt
    chips = page.who.chips()
    order = sorted(chips, key=lambda c: (c.y(), c.x()))
    assert order[0].nextInFocusChain() is order[1] and order[1].nextInFocusChain() is order[2]
    assert order[2].nextInFocusChain() is page.who.input

    def step(w, forward):
        w = w.nextInFocusChain() if forward else w.previousInFocusChain()
        while not (w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.isVisibleTo(page)):
            w = w.nextInFocusChain() if forward else w.previousInFocusChain()
        return w
    # The whole 关于谁 row sits where it is shown: after the task row,
    # before the tag and the question.
    assert step(page.who.input, True) is page.tag
    assert not page.who.isAncestorOf(step(order[0], False))
    assert step(page.tag, True) is page.question
    order[1].setFocus()
    app.processEvents()
    order[1].click()
    app.processEvents()
    assert page.who.stems() == ["lena-fischer", "chen-yu"] and win.focusWidget() is page.who.input


def test_capture_retry_uses_the_analyzed_text_and_lock_forgets_it(win, monkeypatch):
    from types import SimpleNamespace
    from forest.llm.capture import Match
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([Match("Alex", [], "new", failed=True)], ""))
    page.input.insertPlainText(" and cake")
    assert page.status.text() == "原文已修改。重新整理后建议才会更新。"
    # A per-person retry still analyses the text the review is about.
    texts = []

    class FakeSession:
        def __init__(self, sock, key, ctx, stop, text, *rest):
            texts.append(text)

        def detail(self, m):
            return [], []

    class NowThread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(C, "Session", FakeSession)
    monkeypatch.setattr(C, "threading", SimpleNamespace(Thread=NowThread, Event=threading.Event))
    monkeypatch.setattr(page, "models", SimpleNamespace(
        status=SimpleNamespace(phase="ready"), running_ctx=0,
        server=SimpleNamespace(socket_path="", key=b"")))
    C.CapturePage.run(page, page.cards[0])          # the card's 重新整理此人
    assert texts == ["Alex likes tea"]
    assert page.status.text() == "原文已修改。重新整理后建议才会更新。"   # still says so
    # Typing the analysed text back clears the notice.
    page.input.setPlainText("Alex likes tea")
    assert page.cards and page.status.text() == ""
    page.reset()                                   # lock or another library
    assert page.analyzed_text == "" and not page.cards


@pytest.mark.parametrize("capture", [False, True])
def test_disabled_flat_buttons_look_disabled(app, capture):
    from PySide6.QtWidgets import QPushButton, QWidget, QHBoxLayout
    from forest.gui import theme
    host = QWidget()
    host.setObjectName("CapturePage" if capture else "Host")
    host.setStyleSheet(theme.stylesheet(theme.tokens(False)))
    row = QHBoxLayout(host)
    on, off = QPushButton("Copy"), QPushButton("Copy")
    for b in (on, off):
        b.setProperty("flat", True)
        row.addWidget(b)
    off.setEnabled(False)
    host.show()
    app.processEvents()
    assert on.grab().toImage() != off.grab().toImage()
    host.close()


@pytest.mark.parametrize("width", [660, 540])
def test_large_text_draft_row_fits_narrow_column(win, app, width):
    i18n.set_language("en")
    try:
        from forest.gui.assistant_page import AssistantPage
        page = AssistantPage(win.assistant, win.models, prompter=win.prompter)
        font = page.font()
        font.setPointSizeF(font.pointSizeF() * 1.35)
        page.setFont(font)
        pick_task(page, prompts.DRAFT)
        page.resize(width, 800)
        page.show()
        app.processEvents()
        assert page.compact_channel.isVisibleTo(page)
        assert not page.scroll.horizontalScrollBar().isVisible()
        for w in (page.lang_row, page.btn_send):
            assert w.mapTo(page, w.rect().topRight()).x() <= page.scroll.viewport().width()
        page.close()
        page.deleteLater()
    finally:
        i18n.set_language("zh")


# ------------------------------------------------------------- round 2
def test_answer_links_work_from_the_keyboard_and_tab_moves_on(win, app):
    shown(win, app)
    assert win.show_assistant()
    page = win.assistant_page
    fake_model(page)
    pick_task(page, prompts.CHAT)
    page.question.setPlainText("hello")
    page.send()
    finish(page, text="See [the site](https://example.com) for more.")
    asked = []
    page.answer._confirm = lambda url: (asked.append(url), False)[1]
    win.activateWindow()
    page.answer.setFocus()
    app.processEvents()
    QTest.keyClick(page.answer, Qt.Key.Key_Tab)           # Tab moves to the link
    assert page.answer.hasFocus() and page.answer.textCursor().hasSelection()
    QTest.keyClick(page.answer, Qt.Key.Key_Return)        # opens only after confirming
    assert asked == ["https://example.com"]
    QTest.keyClick(page.answer, Qt.Key.Key_Tab)           # past the last link: on to the buttons
    app.processEvents()
    assert win.focusWidget() is not page.answer
    win.hide()


def test_status_after_an_error_drops_the_error_tone(win):
    assert win.show_assistant()
    page = win.assistant_page
    fake_model(page)
    pick_task(page, prompts.CHAT)
    page.question.setPlainText("hello")
    page.send()
    finish(page, text="Partial", err="连接断开")
    assert page.answer_state.property("tone") == "error" and page.btn_copy.isVisibleTo(page)
    page.btn_copy.click()
    assert page.answer_state.property("tone") is None
    page._mail_opened(False, "xdg-email")
    assert page.answer_state.property("tone") == "error"
    page._mail_opened(True, "")
    assert page.answer_state.property("tone") is None


def test_retry_says_why_it_is_off(win):
    assert win.show_assistant()
    page = win.assistant_page
    fake_model(page)
    pick_task(page, prompts.CHAT)
    page.question.setPlainText("hello")
    page.send()
    finish(page, err="连接断开")
    assert page.btn_retry.isEnabled() and not page.btn_retry.toolTip()
    page.ctl.ready = lambda: False
    page._update_buttons()
    assert not page.btn_retry.isEnabled() and page.btn_retry.toolTip() == "模型就绪后才能发送"


@pytest.mark.parametrize("how", ["cancel", "esc", "model"])
def test_capture_stopping_a_person_retry_keeps_the_review(win, monkeypatch, how):
    from types import SimpleNamespace
    from forest.llm.capture import Match
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([Match("Alex", [], "new", failed=True)], ""))
    cards = list(page.cards)
    page.busy(True)                                # the card's 重新整理此人 is running
    stop = page.stop = threading.Event()
    if how == "cancel":
        page.cancel.click()
    elif how == "esc":
        page.esc.activated.emit()
    else:
        page.model_changed(SimpleNamespace(phase="exited", text="已停止"))
    assert stop.is_set() and page.stop is None
    assert page.cards == cards and page.review.isVisibleTo(page)
    assert not page.input.isReadOnly() and page.analyze.isVisibleTo(page)
    if how == "model":
        assert page.status.property("tone") == "error"
    else:
        assert page.status.text() == ""


def test_capture_cancelling_a_first_analysis_leaves_no_review(win):
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    page.busy(True)
    stop = page.stop = threading.Event()
    page.cancel.click()
    assert stop.is_set() and not page.cards and not page.review.isVisibleTo(page)
    assert page.input.toPlainText() == "Alex likes tea"


def test_capture_long_text_over_a_review_keeps_it_and_says_why(win, monkeypatch):
    from forest.llm.capture import Match
    assert win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([Match("Alex", [], "new")], ""))
    cards = list(page.cards)
    page.input.insertPlainText("x" * 2001)
    assert page.cards == cards and page.review.isVisibleTo(page)
    assert page.status.text() == "超过 2000 字，请缩短后再整理。"
    assert page.status.property("tone") == "error" and not page.analyze.isEnabled()


def test_capture_reference_toggle_is_named_without_its_triangle(win, monkeypatch):
    assert win.show_capture()
    page = win.capture_page
    assert page.ref_button.accessibleName() == "用于匹配的资料"
    i18n.set_language("en")
    try:
        page.input.setPlainText("Alex likes tea")
        monkeypatch.setattr(page, "run", lambda card: None)
        page.start()
        assert page.ref_button.isCheckable() and not page.ref_button.isChecked()
        n = len(win.people)
        first = page.refs.toPlainText().splitlines()[0]
        assert first == f"{n} profile{'s' if n != 1 else ''} used for matching"
    finally:
        i18n.set_language("zh")


def test_mail_tooltip_names_the_product_forest(win):
    i18n.set_language("en")
    try:
        from forest.gui.assistant_page import AssistantPage
        page = AssistantPage(win.assistant, win.models, prompter=win.prompter)
        assert "Forest never sends it" in page.btn_mail.toolTip()
        assert "forest" not in page.btn_mail.toolTip()
        page.deleteLater()
    finally:
        i18n.set_language("zh")


def test_removing_a_field_asks_as_a_destructive_confirm(win, monkeypatch):
    # Return must never confirm a removal: the confirm has to be destructive,
    # which leaves Cancel as the only default.
    from types import SimpleNamespace as NS
    assert win.show_capture()
    page = win.capture_page
    person = NS(name="Alex")
    change = NS(op="remove", key="phone", value="12345")
    monkeypatch.setattr(page, "groups", lambda: [(person, "", [change])])
    saved = []
    monkeypatch.setattr(C.batch, "save", lambda *a: saved.append(a))
    asked = []
    monkeypatch.setattr(C, "confirm", lambda *a, **k: (asked.append(k), False)[1])
    page.save.setEnabled(True)
    page.commit()
    assert asked and asked[0].get("destructive") is True
    assert not saved
