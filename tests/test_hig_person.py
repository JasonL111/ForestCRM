"""Person page: HIG layout, keyboard, naming and undo regressions (fictional data)."""
import datetime as dt

from test_gui import TODAY, app, lib, win  # noqa: F401
from PySide6 import QtWidgets
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from forest import i18n
from forest.gui import exchanges as X
from forest.gui.preview import SafeBrowser
from forest.gui.promises import PromisePanel, _Entry
from forest.gui.widgets import DateEdit, TagEdit
from forest.vault import body as B

TABLE = """## 人情往来

| 日期 | 类型 | 内容 | 场合 | 备注 |
|---|---|---|---|---|
| 2027-02-06 | 送礼 | 一盒枫糖 | office hour | 说他女儿会喜欢 |
| 2027-01-14 | 受助 | Recommended a very long textbook title about forest mensuration | first class | |
"""


# ------------------------------------------------------------ widgets
def test_tag_chip_removes_only_from_its_cross_and_backspace(app):
    tags = TagEdit()
    tags.set_values(["osu", "forestry"])
    tags.resize(400, 40)
    tags.show()
    app.processEvents()
    removed = []
    tags.removed.connect(lambda v, i: removed.append((v, i)))
    chip = tags.chips()[0]
    assert chip.accessibleName() == "移除「osu」" and "×" not in chip.accessibleName()
    assert not chip.hitButton(QPoint(4, chip.height() // 2))           # the text
    assert chip.hitButton(QPoint(chip.width() - 4, chip.height() // 2))  # the ×
    QTest.keyClick(tags.input, Qt.Key.Key_Backspace)                  # empty box: last chip
    assert tags.values() == ["osu"] and removed == [("forestry", 1)]
    tags.insert(1, "forestry")                                       # an undo puts it back
    assert tags.values() == ["osu", "forestry"]
    tags.input.setText("x")
    QTest.keyClick(tags.input, Qt.Key.Key_Backspace)                  # text: just a character
    assert tags.values() == ["osu", "forestry"]
    tags.close()


def test_calendar_button_is_a_named_icon(app):
    d = DateEdit()
    assert d.button.text() == "" and d.button.accessibleName() == "选择日期…"
    assert d.button.toolTip() == "选择日期…"


def test_preview_keeps_the_editor_margin(app):
    view = SafeBrowser()
    view.document().setDocumentMargin(20)
    view.show_markdown("# Hello\n\ntext", None)
    assert view.document().documentMargin() == 20


def test_exchange_rows_become_two_lines_when_narrow(app):
    panel = X.ExchangePanel()
    panel.set_entries(B.list_exchanges(TABLE))
    wide = X.row_texts(panel)
    panel.resize(panel.compact_width() + 200, 300)
    panel.show()
    app.processEvents()
    assert not panel.compact and [h.text() for h in panel.heads] == ["日期", "类型", "内容", "场合", "备注"]
    # A wrapping cell never gets narrower than a short word.
    item = panel.row_labels[0][2]
    assert item.minimumWidth() >= item.fontMetrics().horizontalAdvance("M" * 6)
    panel.resize(panel.compact_width() - 60, 300)
    app.processEvents()
    assert panel.compact and panel.heads == [] and X.row_texts(panel) == wide
    date, pill, text, meta = panel.row_labels[0]
    assert text.mapTo(panel, QPoint()).x() > pill.mapTo(panel, QPoint()).x()   # one line: date, type, item
    assert meta.mapTo(panel, QPoint()).y() > text.mapTo(panel, QPoint()).y()   # then the details
    assert meta.text() == "office hour · 说他女儿会喜欢"
    assert len(panel.menu_buttons) == 2
    panel.close()


def test_exchange_types_share_one_neutral_pill(app):
    panel = X.ExchangePanel()
    panel.set_entries(B.list_exchanges(TABLE))
    assert {cells[1].property("tone") for cells in panel.row_labels} == {"neutral"}
    menu = panel.menu_buttons[0]
    assert menu.accessibleName() == "更多操作：一盒枫糖"
    assert [a.text() for a in menu.menu().actions()] == ["编辑…", "删除"]


def test_add_row_puts_the_date_under_the_text_when_narrow(app):
    entry = _Entry("写点什么", "添加", cancel=False)
    entry.resize(900, 60)
    entry.show()
    app.processEvents()
    assert not entry.narrow() and entry.due.y() < entry.text.geometry().bottom()   # same line
    entry.resize(300, 120)
    app.processEvents()
    assert entry.narrow() and entry.due.y() > entry.text.y()
    assert entry.minimumSizeHint().width() < 300
    entry.close()


def test_add_row_escape_keeps_what_was_typed(app):
    panel = PromisePanel()
    panel.show()
    panel.activateWindow()
    panel.entry.text.setFocus()
    app.processEvents()
    assert panel.entry.text.hasFocus()
    panel.entry.text.setText("寄书")
    QTest.keyClick(panel.entry.text, Qt.Key.Key_Escape)
    assert panel.entry.text.text() == "寄书" and panel.entry.text.hasFocus()
    panel.close()


def test_follow_up_buttons_leave_the_page_save_as_the_one_primary(app):
    panel = PromisePanel()
    task = B.list_tasks("## 待跟进事项\n\n- [ ] 寄书（截止 2027-03-10）\n")
    panel.set_tasks(task, TODAY)
    assert not panel.entry.btn.property("primary")
    panel.start_edit(0)
    assert panel.edit_entry.btn.text() == "完成" and not panel.edit_entry.btn.property("primary")
    panel.cancel_edit()
    panel.start_postpone(0)
    assert not panel.edit_entry.btn.property("primary")
    assert panel.rows[0].menu_button.accessibleName() == "更多操作：寄书"


def test_tick_shows_keyboard_focus(app):
    panel = PromisePanel()
    panel.set_tasks(B.list_tasks("## 待跟进事项\n\n- [ ] 寄书\n"), TODAY)
    panel.show()
    tick = panel.rows[0].check
    app.processEvents()
    plain = tick.grab().toImage()
    tick.setFocus()
    app.processEvents()
    assert tick.hasFocus() and tick.grab().toImage() != plain
    panel.close()


# ---------------------------------------------------------- the page
def _styled(win):
    """Measure with the app's fonts and paddings, as in use."""
    from forest.gui import theme
    win.setStyleSheet(theme.stylesheet(theme.tokens(False)))


def _undo_visible(ed):
    return not ed.undo_bar.isHidden()


def test_deleting_a_follow_up_can_be_undone(win):
    assert win.select("alex-morgan")
    ed = win.editor
    assert ed.add_task("寄书", dt.date(2027, 3, 10))
    before = ed.body_edit.toPlainText()
    index = next(i for i, t in enumerate(ed._tasks) if t.title == "寄书")
    assert ed.delete_task(index)
    assert "寄书" not in ed.body_edit.toPlainText()
    assert _undo_visible(ed) and ed.undo_label.text() == "已删除「寄书」"
    assert ed.undo()
    assert ed.body_edit.toPlainText() == before and not _undo_visible(ed)


def test_deleting_an_exchange_can_be_undone_unless_the_notes_moved_on(win):
    assert win.select("alex-morgan")
    ed = win.editor
    before = ed.body_edit.toPlainText()
    assert ed.delete_exchange(0) and "一盒枫糖" not in ed.body_edit.toPlainText()
    assert ed.undo() and ed.body_edit.toPlainText() == before
    assert ed.delete_exchange(0)
    ed.body_edit.setPlainText(ed.body_edit.toPlainText() + "\n新的一行\n")
    assert not ed.undo()                      # the notes changed since: nothing is undone
    assert "一盒枫糖" not in ed.body_edit.toPlainText()


def test_removing_a_tag_can_be_undone(win):
    assert win.select("wang-xiao")
    ed = win.editor
    tags = ed.binding("tags").widget
    values = tags.values()
    tags.remove(values[1])
    assert _undo_visible(ed)
    assert ed.undo() and tags.values() == values


def test_important_dates_read_as_content_with_a_menu_and_undo(win):
    from forest.important_dates import KEY, ImportantDate

    assert win.select("lena-fischer")
    ed = win.editor
    win.current.set(KEY, [ImportantDate("周年纪念", dt.date(2020, 3, 15), "yearly", 7).encode()])
    ed.refresh()
    row = ed._date_rows.findChild(QtWidgets.QWidget, "ImportantDateRow")
    title = row.findChild(QtWidgets.QLabel, "ReminderTitle")
    detail = row.findChild(QtWidgets.QLabel, "ReminderDetail")
    assert title.text() == "周年纪念" and detail.text().startswith("2020-03-15")
    menu = ed.important_date_menus()["更多操作：周年纪念"]
    assert [a.text() for a in menu.menu().actions()] == ["编辑…", "删除"]
    menu.menu().actions()[1].trigger()
    assert not win.current.doc.get(KEY) and _undo_visible(ed)
    assert ed.undo()
    assert ImportantDate.decode(win.current.doc.get(KEY)[0]).title == "周年纪念"


def test_important_date_is_asked_without_the_editor_running_a_dialog(win):
    # The window can answer through its Prompter, as for exchanges; Cancel
    # (None) changes nothing.
    from forest.important_dates import KEY, ImportantDate

    assert win.select("lena-fischer")
    ed = win.editor
    asked = []
    anniversary = ImportantDate("周年纪念", dt.date(2020, 3, 15), "yearly", 7)
    ed.ask_important_date = lambda today, current: asked.append(current) or anniversary
    ed._date_rows.findChild(QtWidgets.QPushButton, "AddImportantDate").click()
    assert asked == [None] and ImportantDate.decode(win.current.doc.get(KEY)[0]) == anniversary
    ed.ask_important_date = lambda today, current: asked.append(current)
    ed.important_date_menus()["更多操作：周年纪念"].menu().actions()[0].trigger()
    assert asked[-1] == anniversary
    assert [ImportantDate.decode(r) for r in win.current.doc.get(KEY)] == [anniversary]


def test_profile_tab_order_follows_the_page(win, app):
    assert win.select("alex-morgan")
    ed = win.editor
    ed.add_task("寄书", dt.date(2027, 3, 10))
    win.resize(1180, 900)
    win.show()
    app.processEvents()
    chain = []
    w = ed.btn_save
    for _ in range(200):
        w = w.nextInFocusChain()
        if ed.column.isAncestorOf(w) and w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.isVisible():
            chain.append(w)
        if w is ed.btn_delete:
            break
    # Top to bottom, as drawn: a control never comes before one in a row
    # above it (controls in one row may sit a few pixels apart).
    ys = [x.mapTo(ed.column, QPoint()).y() for x in chain]
    assert all(b > a - 12 for a, b in zip(ys, ys[1:]))
    tick = ed.promises.rows[0].check
    role = ed.binding("role").widget
    assert chain.index(role) < chain.index(tick) < chain.index(ed.exchanges.menu_buttons[0])
    win.hide()


def test_header_and_age_say_what_they_do(win, app):
    assert win.select("alex-morgan")
    ed = win.editor
    assert ed.btn_contact.text().endswith("…") and ed.btn_exchange.text().endswith("…")
    assert ed.age_label.placeholderText() == "填写完整生日后自动计算"
    assert ed.age_label.focusPolicy() == Qt.FocusPolicy.NoFocus
    titles = [w.text() for w in ed.column.findChildren(QtWidgets.QLabel) if w.objectName() == "CardTitle"]
    assert titles.index("工作") < titles.index("其他") < titles.index("待跟进事项") < titles.index("人情往来")


def test_long_name_moves_the_actions_under_it(win, app):
    assert win.select("alex-morgan")
    ed = win.editor
    _styled(win)
    win.resize(1180, 800)
    win.show()
    app.processEvents()
    assert ed.header_row.direction() == QtWidgets.QBoxLayout.Direction.LeftToRight
    ed.binding("name").widget.setText("Alexandra Catherine Montgomery-Fairweather the Third")
    ed._on_edited()
    ed.resize(ed.width() - 1, ed.height())
    app.processEvents()
    assert ed.header_row.direction() == QtWidgets.QBoxLayout.Direction.TopToBottom
    assert ed.title.minimumSizeHint().width() < 300           # the name never sets the window's width
    win.hide()


def test_person_page_fits_a_720_px_window(win, app):
    assert win.select("alex-morgan")
    ed = win.editor
    ed.record_exchange(dt.date(2027, 1, 14), "受助",
                       "Recommended a very long textbook title about forest mensuration", "first class",
                       "", "200 元")
    _styled(win)
    ed.add_task("Send the field plot photos, sorted by plot number", dt.date(2027, 3, 1))
    win.resize(720, 700)
    win.show()
    app.processEvents()
    app.processEvents()
    x = ed.exchanges
    # Two lines per row exactly when the table can't keep its cells readable;
    # where that falls depends on the font in use (narrow JetBrains Mono fits
    # the table, a wider fallback font does not).
    assert x.compact == (x.width() < x.compact_width())
    assert x.compact or all(c.width() >= c.minimumWidth() for row in x.row_labels for c in row)
    page = ed.pages.widget(0)
    assert page.widget().minimumSizeHint().width() <= page.viewport().width()   # no sideways scrolling
    win.hide()


def test_person_page_fits_a_720_px_window_in_english(win, app):
    i18n.set_language(i18n.EN_)
    try:
        assert win.select("alex-morgan")
        ed = win.editor
        _styled(win)
        ed.refresh()
        ed.binding("name").widget.setText("Alexandra Catherine Montgomery-Fairweather the Third")
        ed._on_edited()
        win.resize(720, 700)
        win.show()
        app.processEvents()
        app.processEvents()
        assert win.width() <= 720                 # nothing on the page holds the window wider
        page = ed.pages.widget(0)
        assert page.widget().minimumSizeHint().width() <= page.viewport().width()
        assert ed.header_row.direction() == QtWidgets.QBoxLayout.Direction.TopToBottom
        win.hide()
    finally:
        i18n.set_language(i18n.ZH)


def test_every_profile_field_is_named_by_its_label(win, app):
    assert win.select("alex-morgan")
    ed = win.editor
    win.show()
    app.processEvents()
    unnamed = [w for w in ed.column.findChildren(QtWidgets.QLineEdit)
               if w.isVisible() and w.focusPolicy() & Qt.FocusPolicy.TabFocus and not w.accessibleName()]
    assert unnamed == []
    labels = [lab for lab in ed.column.findChildren(QtWidgets.QLabel) if lab.objectName() == "FieldLabel"]
    assert labels and all(lab.buddy() is not None for lab in labels)
    win.hide()


def test_keyboard_path_add_delete_and_undo_a_follow_up(win, app):
    assert win.select("alex-morgan")
    ed = win.editor
    win.show()
    win.activateWindow()
    app.processEvents()
    entry = ed.promises.entry
    entry.text.setFocus()
    QTest.keyClicks(entry.text, "Mail the book")
    QTest.keyClick(entry.text, Qt.Key.Key_Return)                     # Return adds it
    app.processEvents()
    index = next(i for i, t in enumerate(ed._tasks) if t.title == "Mail the book")
    before = ed.body_edit.toPlainText()
    row = next(r for r in ed.promises.rows if r.task.title == "Mail the book")
    row.menu_button.setFocus()
    delete = next(a for a in row.menu_button.menu().actions() if a.text() == "删除")
    delete.trigger()
    app.processEvents()
    assert ed.can_undo() and ed.undo_label.text() == "已删除「Mail the book」"
    assert ed.btn_save.nextInFocusChain() is ed.undo_button       # reachable right after Save
    ed.undo_button.setFocus()
    QTest.keyClick(ed.undo_button, Qt.Key.Key_Space)
    app.processEvents()
    assert ed.body_edit.toPlainText() == before and not ed.can_undo()
    assert ed.undo_label.text() == ""                             # no copy of what was deleted
    assert ed.btn_save.hasFocus()                                 # the keyboard keeps a place
    assert ed._tasks[index].title == "Mail the book"
    win.hide()


def test_icon_buttons_draw_a_focus_ring(app):
    from forest.gui import theme
    host = QtWidgets.QWidget()
    host.setStyleSheet(theme.stylesheet(theme.tokens(False)))
    lay = QtWidgets.QHBoxLayout(host)
    date = DateEdit()
    menu = QtWidgets.QToolButton()
    menu.setObjectName("RowMenu")
    menu.setText("⋯")
    lay.addWidget(date)
    lay.addWidget(menu)
    host.show()
    host.activateWindow()
    app.processEvents()
    for button in (date.button, menu):
        plain = button.grab().toImage()
        button.setFocus()
        app.processEvents()
        assert button.hasFocus() and button.grab().toImage() != plain
    host.close()


def test_english_buttons_and_menus_are_title_case_with_ellipses(win, app):
    # Strings table: commands that open a dialog end in "…"; the inline
    # follow-up edit says Done, not a second Save.
    i18n.set_language(i18n.EN_)
    try:
        assert win.select("alex-morgan")
        ed = win.editor
        ed.refresh()
        # (The header is built once; a language change takes a restart.)
        assert i18n.tr(ed.btn_contact.text()) == "Log an Interaction…"
        assert i18n.tr(ed.btn_exchange.text()) == "Log an Exchange…"
        assert ed.btn_add_field.text() == "+ Add Field…"
        assert ed.exchanges.menu_buttons[0].toolTip() == "More Actions"
        assert [a.text() for a in ed.exchanges.menu_buttons[0].menu().actions()] == ["Edit…", "Delete"]
        assert ed.age_label.placeholderText() == "Calculated from a full birthday"
        assert ed.add_task("Mail the book", dt.date(2027, 3, 10))
        index = next(i for i, t in enumerate(ed._tasks) if t.title == "Mail the book")
        ed.promises.start_edit(index)
        assert ed.promises.edit_entry.btn.text() == "Done"
        ed.promises.cancel_edit()
    finally:
        i18n.set_language(i18n.ZH)
        win.editor.refresh()


def test_leaving_the_person_forgets_what_was_deleted(win):
    # Locking or closing the library leaves the person (set_person(None)):
    # the undo bar must not keep the deleted item's text around.
    assert win.select("alex-morgan")
    ed = win.editor
    assert ed.add_task("寄书", dt.date(2027, 3, 10))
    index = next(i for i, t in enumerate(ed._tasks) if t.title == "寄书")
    assert ed.delete_task(index) and ed.can_undo()
    ed.set_person(None)
    assert not ed.can_undo() and ed.undo_label.text() == "" and ed.undo_bar.isHidden()
