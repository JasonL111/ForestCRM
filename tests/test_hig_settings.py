"""The Settings window and its 本地模型 pane against Apple's HIG (Settings,
Feedback, Progress indicators, Pop-up buttons, Disclosure controls,
Accessibility): behaviour and layout relations, no pixel values.

All data is fictional (tests/fixtures/library and made-up model files)."""

from __future__ import annotations

import json
import os
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QWidget  # noqa: E402

from forest.gui import model_page as mp  # noqa: E402
from forest.gui.llm_control import Status  # noqa: E402
from forest.gui.settings_window import PANES, SettingsWindow  # noqa: E402
from forest.llm.presets import PRESETS  # noqa: E402
from test_gui import app, lib, model_env, wait_for, win  # noqa: E402,F401


@pytest.fixture()
def sw(win, app):
    w = win.settings_window()            # the one window 设置… opens
    yield w
    w.close()
    app.processEvents()


def saved(win) -> dict:
    return json.loads(win.settings_path.read_text())


def chain(start: QWidget, n: int) -> list[QWidget]:
    out, w = [], start
    for _ in range(n):
        w = w.nextInFocusChain()
        out.append(w)
    return out


# ------------------------------------------------------------- the window
def test_one_window_with_a_pane_bar(sw, win, app):
    """A separate window, not a page of the main window and not a dialog;
    no minimize or maximize; the title names the pane on show."""
    assert sw.isWindow() and not isinstance(sw, QtWidgets.QDialog)
    flags = sw.windowFlags()
    assert not flags & Qt.WindowType.WindowMinimizeButtonHint
    assert not flags & Qt.WindowType.WindowMaximizeButtonHint
    assert flags & Qt.WindowType.WindowCloseButtonHint
    assert [b.text() for b in sw.buttons.values()] == ["通用", "提醒", "本地模型"]
    assert [k for k, _t, _s in PANES] == list(sw.buttons)
    for key, b in sw.buttons.items():
        b.click()
        assert sw.pane == key and sw.stack.currentWidget() is sw.panes[key]
        assert sw.windowTitle() == b.text()
        assert [x.isChecked() for x in sw.buttons.values()].count(True) == 1 and b.isChecked()
    # opening it leaves the open person and the main window's page alone
    assert win.open_person("alex-morgan")
    page = win.content.currentWidget()
    sw.open("model")
    assert win.current is not None and win.content.currentWidget() is page


def test_model_questions_come_up_over_the_window(sw, win, app):
    assert win.models.parent_widget() is win
    sw.open("model")
    assert win.models.parent_widget() is sw
    sw.close()
    assert win.models.parent_widget() is win


def test_opens_on_the_pane_used_last(sw, app):
    sw.open("reminders")
    sw.close()
    assert not sw.isVisible()
    sw.open()
    assert sw.pane == "reminders" and sw.windowTitle() == "提醒"


def test_esc_and_ctrl_w_close(sw, app):
    for key, mod in ((Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
                     (Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier)):
        sw.open("general")
        assert wait_for(app, sw.isVisible, 2)
        sw.general.language.setFocus()
        QTest.keyClick(sw.general.language, key, mod)
        assert wait_for(app, lambda: not sw.isVisible(), 2), key


def test_tab_from_the_pane_bar_into_the_pane(sw, app):
    sw.open("general")
    buttons = list(sw.buttons.values())
    assert chain(buttons[0], 2) == buttons[1:]
    sw.open("reminders")
    assert sw.reminders.due.hasFocus() or sw.focusWidget() is sw.reminders.due


def test_window_takes_the_size_of_its_pane(sw, app):
    sw.open("general")
    small = sw.height()
    sw.open("model")
    assert sw.height() > small


# ------------------------------------------------------- changes at once
def test_general_changes_apply_at_once(sw, win, app):
    """No OK or Cancel: a choice is used and saved when it is made."""
    sw.open("general")
    assert not [b for b in sw.findChildren(QtWidgets.QPushButton) if b.text() in ("好", "取消", "保存")]
    g = sw.general
    assert g.findChildren(QtWidgets.QComboBox) == [g.language]     # one Chinese font: no picker
    i = g.language.findData("en")
    g.language.setCurrentIndex(i)
    g.language.activated.emit(i)
    assert win.settings.ui_language == "en" and saved(win)["ui_language"] == "en"
    assert win.prompter.asked[-1][0] == "language_restart"
    assert g.language.accessibleName() == "界面语言"
    assert sw.reminders.due.accessibleName() == "提前列出"
    # each language is named in itself
    assert [g.language.itemText(k) for k in range(1, 3)] == ["中文", "English"]


def test_app_menu_row_only_in_an_appimage(win, app, tmp_path):
    win.appimage = None
    w = SettingsWindow(win)
    assert w.general.menu_card.isHidden()
    w.deleteLater()
    win.appimage = tmp_path / "Forest.AppImage"
    w = SettingsWindow(win)
    assert not w.general.menu_card.isHidden()
    w.deleteLater()


def test_reminder_days_apply_without_a_dialog(sw, win, app):
    sw.open("reminders")
    due = sw.reminders.due
    assert due.value() == win.settings.due_days and due.minimum() >= 1
    due.setFocus()
    QTest.keyClick(due, Qt.Key.Key_Up)
    assert wait_for(app, lambda: win.settings.due_days == 8, 3)
    assert saved(win)["due_days"] == 8
    due.setValue(30)
    sw.close()                       # a pending change is not lost on close
    assert win.settings.due_days == 30
    assert win.prompter.asked == []


# ------------------------------------------------------------ model pane
def test_model_pane_has_no_title_of_its_own(sw, app):
    page = sw.model
    sw.open("model")
    assert not hasattr(page, "title") and not hasattr(page, "eyebrow")
    assert page.subtitle.isVisibleTo(page)


def test_advanced_options_closed_until_asked(sw, app):
    page = sw.model
    sw.open("model")
    assert not page.options_box.isVisibleTo(page) and not page.advanced.isChecked()
    page.advanced.click()
    assert page.options_box.isVisibleTo(page)
    assert page.advanced.arrowType() == Qt.ArrowType.DownArrow


def test_start_says_why_it_cannot_run_before_the_click(win, app):
    page = win.model_page
    assert not win.models.current_model().present
    assert not page.btn_start.isEnabled()
    assert PRESETS[0].label in page.hint.text() and page.hint_row.isVisibleTo(page)
    # nothing that is not ready can be asked: the test card is hidden
    assert not page.test_card.isVisibleTo(page)


def test_status_words_carry_the_state(win, app):
    page, ctl = win.model_page, win.models
    ctl._set(Status("verifying", "正在核对模型文件…", progress=42))
    assert page.state.text().endswith("42%") and not page.pill.isVisibleTo(page)
    assert page.verify_bar.isVisibleTo(page) and page.verify_bar.maximum() == 100
    ctl._set(Status("loading", "正在加载模型…"))
    # still moving while loading (indeterminate)
    assert page.verify_bar.isVisibleTo(page) and page.verify_bar.maximum() == 0
    ctl._set(Status("ready", "就绪"))
    assert page.test_card.isVisibleTo(page) and not page.verify_bar.isVisibleTo(page)
    page.test_a.setText("旧的回答")
    ctl._set(Status("exited", "模型意外停止了"))
    assert page.pill.isVisibleTo(page) and page.pill.text() == "出错"
    assert page.test_a.text() == "" and not page.test_card.isVisibleTo(page)
    ctl._set(Status("idle", "未启动"))


def test_files_put_in_the_folder_show_up(win, app):
    ctl, page = win.models, win.model_page
    ctl.store.dir.mkdir(parents=True, exist_ok=True)
    ctl.check_folder()
    assert "mine.gguf" not in page.rows
    (ctl.store.dir / "mine.gguf").write_bytes(b"x")
    # the folder is watched; looking again on show covers places it can't be
    assert wait_for(app, lambda: "mine.gguf" in page.rows, 3) or (ctl.check_folder() and "mine.gguf" in page.rows)
    assert "尚未信任" in page.rows["mine.gguf"].detail.text()
    assert not ctl.check_folder()       # nothing new: no rebuild


def test_show_folder_opens_only_the_local_folder(win, app, monkeypatch):
    opened = []
    monkeypatch.setattr(mp.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    assert win.model_page.show_folder()
    assert opened and opened[0].isLocalFile() and opened[0].toLocalFile() == str(win.models.store.dir)


def test_stopping_a_download_asks_first(win, app, monkeypatch):
    ctl, page = win.models, win.model_page
    name = PRESETS[0].filename
    ev = threading.Event()
    ctl._downloads[name] = ev
    ctl.models_changed.emit()
    row = page.rows[name]
    assert row.action.text() == "取消" and row.bar.accessibleName() == "下载进度"
    page._on_download_progress(name, 10, 1000)
    answers = iter([False, True])
    asked = []
    monkeypatch.setattr(mp, "confirm_stop_download", lambda parent, label, done: asked.append(label) or next(answers))
    row.action.click()
    assert asked and not ev.is_set()        # 继续下载
    page.rows[name].action.click()
    assert ev.is_set()                      # 停止下载
    ctl._downloads.pop(name)


def test_stop_download_dialog_keeps_downloading_by_default(win, app):
    dlg = mp.stop_download_dialog(win, "Gemma", 2 * 1024 ** 3)
    keep, stop = dlg.button_for["continue"], dlg.button_for["stop"]
    assert keep.isDefault() and not stop.isDefault() and stop.property("danger")
    assert "Gemma" in dlg.windowTitle() + "".join(w.text() for w in dlg.findChildren(QtWidgets.QLabel))
    QTest.keyClick(dlg, Qt.Key.Key_Escape)
    assert dlg.choice == "cancel"           # Esc does not stop the download
    dlg.deleteLater()


def test_download_row_says_progress_once_and_names_its_bar(win, app):
    ctl, page = win.models, win.model_page
    name = PRESETS[0].filename
    ctl._downloads[name] = threading.Event()
    ctl.models_changed.emit()
    row = page.rows[name]
    page._on_download_progress(name, 512 * 1024 ** 2, 1024 ** 3)
    # base detail + one download status, not "Downloading · downloading"
    assert row.detail.text().count("正在下载") == 1 and row.detail.text().startswith(row.base_detail)
    assert row.bar.value() == 500 and "/" in row.bar.accessibleDescription()
    page._on_download_progress(name, 10, 0)  # size unknown everywhere: busy bar
    assert row.done == 10
    ctl._downloads.pop(name)
    ctl.models_changed.emit()


def test_errors_while_away_come_up_over_a_shown_window(win, app, monkeypatch):
    ctl, page = win.models, win.model_page
    shown = []
    monkeypatch.setattr(ctl.prompter, "info", lambda parent, title, text: shown.append((parent, title)))
    name = PRESETS[1].filename
    ctl._downloads[name] = threading.Event()
    assert page._away()                     # the Settings window is closed
    ctl.download_finished.emit(name, "下载失败（URLError）")
    assert shown and shown[0][0] is ctl.parent_widget() and "没能下载" in shown[0][1]
    ctl.errors.pop(name, None)
    ctl.models_changed.emit()


def test_download_error_stays_in_its_row(win, app):
    ctl, page = win.models, win.model_page
    name = PRESETS[1].filename
    ctl._downloads[name] = threading.Event()
    ctl.download_finished.emit(name, "下载失败（URLError）")
    row = page.rows[name]
    assert "下载失败" in row.error.text() and not row.error.isHidden()
    assert row.error.property("tone") == "error"
    assert row.action.text() == "重试"
    assert "下载失败" in row.radio.accessibleDescription()
    # a cancel is not an error
    ctl._downloads[name] = threading.Event()
    ctl.download_finished.emit(name, "已取消")
    assert page.rows[name].error.isHidden() and page.rows[name].action.text() == "下载"


def test_rows_are_named_and_tab_follows_the_page(win, app):
    page = win.model_page
    rows = list(page.rows.values())
    for row in rows:
        assert row.radio.accessibleName() and row.radio.accessibleName() in row.title.text()
    assert page.server_path.accessibleName() and page.verify_bar.accessibleName()
    assert page.ctx.accessibleName() == "上下文长度" and page.kv.accessibleName()
    # down the page: the model rows, then the folder, then 高级选项
    first = rows[0].radio
    order = chain(page.btn_test, 40)
    assert order.index(first) < order.index(page.btn_folder) < order.index(page.advanced)
    assert order.index(page.advanced) < order.index(page.backend.buttons[0]) < order.index(page.ctx)


def test_program_path_is_kept_and_checked(win, app, tmp_path):
    page = win.model_page
    page.server_path.setVisible(True)
    page.server_path.setText("/opt/llama/bin/server")
    page.server_path.editingFinished.emit()
    assert page.server_path.text() == "/opt/llama/bin/server"
    assert page.server_path.property("invalid") is True and "完整路径" in page.path_error.text()
    missing = tmp_path / "nowhere" / "llama-server"
    page.server_path.setText(str(missing))
    page.server_path.editingFinished.emit()
    assert "不存在或不能运行" in page.path_error.text()
    exe = tmp_path / "llama-server"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    page.server_path.setText(str(exe))
    page.server_path.editingFinished.emit()
    assert win.settings.server_path == str(exe) and page.path_error.isHidden()
    assert page.server_path.property("invalid") is False


def test_trust_mismatch_is_said_in_the_row(win, app, model_env):
    ctl, add = model_env
    add("new.gguf", b"abc", trust=False)
    page = win.model_page
    win.prompter.queue("trust_model", "0" * 64)
    page.rows["new.gguf"].action.click()
    assert wait_for(app, lambda: "SHA-256" in page.rows["new.gguf"].error.text())
    assert ctl.store.get("new.gguf").expected is None


def test_strings_have_english(app):
    from forest import i18n
    from forest.i18n.en import EN
    for key in ("通用", "提醒", "本地模型", "界面语言", "高级选项", "上下文长度", "显示文件夹",
                "试问一句", "重新启动模型", "停止下载 {label}？", "继续下载", "停止下载", "出错",
                "模型意外停止了", "尚未信任", "下载进度", "{reason}。可以再试一次。", "重试"):
        assert key in EN, key
    with i18n.language_as(i18n.EN_):
        assert i18n.tr("高级选项") == "Advanced Options"


# ------------------------------------------------- round 1: findings 1, 4, 5
def test_settings_command_opens_the_one_window(win, app):
    """库 › 设置… (Ctrl+,), 今天's 提醒设置… and 助手's 本地模型 all open the
    same window, on their pane; the main window keeps its page and person."""
    assert win.open_person("alex-morgan")
    page, person = win.content.currentWidget(), win.current
    w = win.settings_window()
    assert win.settings_window() is w and w.parent() is win
    win.action_reminder_settings()
    assert w.isVisible() and w.pane == "reminders"
    win.show_model()
    assert w.pane == "model" and w.stack.currentWidget() is win.model_page
    w.close()
    win.act_settings.trigger()                       # the pane shown last
    assert w.isVisible() and w.pane == "model"
    assert win.content.currentWidget() is page and win.current is person
    assert win.model_page not in [win.content.widget(i) for i in range(win.content.count())]
    w.close()


def test_disabled_flat_buttons_look_disabled(win, app):
    """试问一句 is off until the model is ready, and must look it (HIG: an
    unavailable control appears dimmed)."""
    from forest.gui import theme
    page = win.model_page
    page.setStyleSheet(theme.stylesheet(theme.tokens(False)))
    b = page.btn_test
    b.setEnabled(True)
    on = b.grab().toImage()
    b.setEnabled(False)
    assert b.grab().toImage() != on
    page.setStyleSheet("")


def test_start_blocker_names_the_next_step(win, app, model_env):
    ctl, add = model_env
    page = win.model_page
    add("new.gguf", trust=False)
    page.rows["new.gguf"].radio.click()
    assert not page.btn_start.isEnabled() and "信任" in page.hint.text()
    assert page.btn_start.toolTip() == page.hint.text()
    add("mine.gguf")
    page.rows["mine.gguf"].radio.click()
    assert page.btn_start.isEnabled() and page.hint.text() == ""
    # while it runs, the model can't be switched, and the rows say why
    ctl._set(Status("loading", "正在加载模型…"))
    assert all(not r.radio.isEnabled() and r.radio.toolTip() for r in page.rows.values())
    ctl._set(Status("idle", "未启动"))
    assert all(r.radio.isEnabled() and not r.radio.toolTip() for r in page.rows.values())


def test_tab_stops_at_every_pane_button(sw, app):
    """Full Keyboard Access: Tab reaches each pane button, Space opens its
    pane, and the next Tab goes into the pane (the scroll area is no stop)."""
    sw.open("general")
    buttons = list(sw.buttons.values())
    buttons[0].setFocus()
    seen = []
    for _ in range(len(buttons)):
        seen.append(sw.focusWidget())
        QTest.keyClick(sw.focusWidget(), Qt.Key.Key_Tab)
    assert seen == buttons
    sw.buttons["model"].setFocus()
    QTest.keyClick(sw.buttons["model"], Qt.Key.Key_Space)
    assert sw.pane == "model" and [b.isChecked() for b in buttons] == [False, False, True]
    sw.buttons["model"].click()                       # a second click keeps it chosen
    assert sw.buttons["model"].isChecked()
    QTest.keyClick(sw.buttons["model"], Qt.Key.Key_Tab)
    assert sw.model.isAncestorOf(sw.focusWidget()) and sw.focusWidget() is not sw.model.scroll


# ------------------------------------------------ round 3: findings 11, 12
def test_reminders_pane_names_today_and_focuses_its_field(sw, app):
    """提醒: the words name the 今天 page that exists, and the keyboard lands
    on the one field (HIG Writing: one term per thing; focus on the field)."""
    from forest.i18n.en import EN
    sw.open("reminders")
    texts = [w.text() for w in sw.reminders.findChildren(QtWidgets.QLabel)]
    assert "只影响「今天」里列出哪些人，不改任何文件。" in texts
    assert not any("「提醒」" in t for t in texts)
    assert sw.focusWidget() is sw.reminders.due or sw.reminders.due.isAncestorOf(sw.focusWidget())
    assert EN["只影响「今天」里列出哪些人，不改任何文件。"] == "Only changes who appears in Today; no files are changed."


def test_advanced_options_use_the_shared_disclosure(sw, app):
    """One disclosure control for the app (dialogs.Disclosure), closed by
    default, reached by Tab after the models folder (HIG Disclosure controls)."""
    from forest.gui.dialogs import Disclosure
    page = sw.model
    sw.open("model")
    assert type(page.advanced) is Disclosure and not hasattr(mp, "_Disclosure")
    assert page.advanced.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert page.btn_folder.nextInFocusChain() is page.advanced
    page.advanced.setFocus()
    QTest.keyClick(page.advanced, Qt.Key.Key_Space)
    assert page.options_box.isVisibleTo(page)
    QTest.keyClick(page.advanced, Qt.Key.Key_Space)
    assert not page.options_box.isVisibleTo(page)


def test_plain_words_and_the_brand_in_english(app):
    """The pane speaks plainly, says the privacy facts, writes Forest with a
    capital F, and its pop-up items, segments and alert titles are in Title Case."""
    from forest import i18n
    from forest.gui import llm_control, model_page, settings_window
    from forest.i18n.en import EN
    src = "".join(open(m.__file__, encoding="utf-8").read()
                  for m in (llm_control, model_page, settings_window))
    assert 'tr("用 forest' not in src and "\\nforest 只在" not in src
    with i18n.language_as(i18n.EN_):
        sub = i18n.tr("模型只在这台电脑上运行，关在不联网的沙箱里。")
        assert "only on this computer" in sub and "no network" in sub and "llama-server" not in sub
        for key in ("按模型默认", "跟随系统", "指定路径", "没能添加到应用菜单", "高级选项",
                    "没能下载 {label}", "没能信任这个模型"):
            words = i18n.tr(key).replace("{label}", "X").split()
            assert all(w[0].isupper() for w in words if w not in ("to",)), (key, words)
        assert i18n.tr("下次启动 Forest 时换成新的界面语言。").count("Forest") == 1
    for k, v in EN.items():
        if "运行模型" in k:
            assert "forest" not in k and "forest" not in str(v), k
