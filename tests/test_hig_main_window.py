"""Main window against Apple HIG: notices, menu bar, sidebar, search and the
welcome page.  Fictional data only (tests/fixtures/library)."""
from test_gui import app, lib, win  # noqa: F401
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from forest.gui import dialogs
from forest.gui.main_window import MainWindow


def _shown(win, app, width=1200):
    win.resize(width, 800)
    win.show()
    win.activateWindow()
    app.processEvents()


def _menu(win, title):
    return next(a.menu() for a in win.menuBar().actions() if a.text() == title)


# ---- 1. notices sit at the top of the content pane, not under the sidebar
def test_notices_are_in_the_content_pane_and_wrap(win, app):
    _shown(win, app)
    win.notify("发现未清理的保存临时文件，可能含有未保存的笔记。" * 4, warning=True)
    app.processEvents()
    assert not win.sidebar.isAncestorOf(win.notice)
    assert win.centralWidget().widget(1).isAncestorOf(win.notice)
    assert win.notice.isVisible() and win.notice.label.wordWrap()
    # Above the page, and the whole text fits inside the window.
    top = win.notice.mapTo(win, win.notice.rect().topLeft()).y()
    assert top < win.content.mapTo(win, win.content.rect().topLeft()).y()
    assert win.notice.label.height() >= win.notice.label.heightForWidth(win.notice.label.width())
    win.hide()


def test_a_warning_stays_until_closed_and_status_goes(win, app):
    _shown(win, app)
    win.notify("回收站清理未完成，请检查权限或重新打开库。", 10, warning=True)
    QTest.qWait(60)
    assert win.notice.text().startswith("回收站") and win.notice.property("tone") == "warning"
    assert win.notice.close_button.accessibleName()
    win.notice.close_button.click()
    assert win.notice.isHidden() and not win.ext_wrap.isVisible()
    win.notify("已保存", 10)
    assert win.notice.property("tone") == "info"
    QTest.qWait(60)
    assert win.notice.isHidden()
    win.hide()


def test_scan_errors_are_a_notice_with_a_way_to_the_list(win, lib, app):
    (lib / "people" / "broken.md").write_bytes(b"\xff\xfe not utf-8")
    win.rescan()
    assert win.notice.property("tone") == "warning" and win.notice.action.isVisibleTo(win.notice)
    win.notice.action.click()
    assert win.prompter.asked[-1][0] == "info" and "broken.md" in win.prompter.info_text


def test_a_notice_from_the_last_library_goes_with_it(win, lib, app, tmp_path):
    import shutil
    win.notify("已将「Alex Morgan」移到回收站。", 10000)
    other = tmp_path / "other"
    shutil.copytree(lib, other)
    assert win.open_library(other)
    assert win.notice.text() == ""


# ---- 3. the menu bar lists every command, in the standard menus
def test_standard_menus_in_order(win):
    titles = [a.text() for a in win.menuBar().actions()]
    for wanted in ("库", "编辑", "显示", "联系人", "窗口", "帮助"):
        assert wanted in titles
    order = [titles.index(t) for t in ("库", "编辑", "显示", "联系人", "窗口", "帮助")]
    assert order == sorted(order)
    assert titles[-1] == "帮助"


def test_window_only_commands_are_in_menus_with_their_keys(win):
    library = _menu(win, "库")
    assert win.act_new in library.actions() and win.act_new.shortcut().toString() == "Ctrl+N"
    view = _menu(win, "显示")
    for a in (win.act_reminders, win.act_capture, win.act_assistant, win.act_sidebar):
        assert a in view.actions() and not a.shortcut().isEmpty()
    assert "Ctrl+R" in [k.toString() for k in win.act_reminders.shortcuts()]
    edit = _menu(win, "编辑")
    assert win.act_find in edit.actions() and win.act_undo in edit.actions()
    assert win.act_about in _menu(win, "帮助").actions()
    assert win.act_minimize in _menu(win, "窗口").actions()


def test_no_two_menu_commands_share_a_key(win):
    from PySide6.QtGui import QAction
    seen = {}
    for a in win.findChildren(QAction):
        for k in a.shortcuts():
            assert seen.setdefault(k.toString(), a) is a, k.toString()


def test_about_names_the_version(win):
    from forest import __version__
    win.act_about.trigger()
    assert win.prompter.asked[-1] == ("info", "关于 Forest")
    assert __version__ in win.prompter.info_text


# ---- 4. the sidebar can be hidden, and hides itself in a narrow window
def test_view_menu_hides_and_shows_the_sidebar(win, app):
    _shown(win, app)
    win.list.setFocus()
    win.act_sidebar.trigger()
    app.processEvents()
    assert win.sidebar.isHidden()
    focus = QApplication.focusWidget()
    assert focus is None or not win.sidebar.isAncestorOf(focus)      # focus is not lost in it
    win._update_view_actions()
    assert win.act_sidebar.text() == "显示边栏"
    win.act_sidebar.trigger()
    assert not win.sidebar.isHidden()
    win._update_view_actions()
    assert win.act_sidebar.text() == "隐藏边栏"
    win.hide()


def test_sidebar_hides_in_a_narrow_window_and_comes_back(win, app):
    _shown(win, app)
    win.resize(720, 700)
    app.processEvents()
    assert win.sidebar.isHidden()
    page = win.content.currentWidget()
    assert page.width() >= 700 - 20                     # the page gets the room
    win.resize(1200, 800)
    app.processEvents()
    assert not win.sidebar.isHidden()
    # Shown by hand in a narrow window, it stays.
    win.resize(720, 700)
    app.processEvents()
    win.toggle_sidebar()
    win.resize(730, 700)
    app.processEvents()
    assert not win.sidebar.isHidden()
    # Hidden by hand, a wide window does not bring it back.
    win.resize(1200, 800)
    app.processEvents()
    win.toggle_sidebar()
    win.resize(1300, 800)
    app.processEvents()
    assert win.sidebar.isHidden()
    win.hide()


# ---- 5. search: Ctrl+F, Esc, Down/Return, placeholder, empty state
def test_search_keyboard_paths(win, app):
    _shown(win, app)
    win.toggle_sidebar()                                 # hidden: Ctrl+F brings it back
    QTest.keySequence(win, "Ctrl+F")
    app.processEvents()
    assert not win.sidebar.isHidden() and QApplication.focusWidget() is win.search
    QTest.keyClicks(win.search, "lena")
    assert win.visible_stems() == ["lena-fischer"]
    QTest.keyClick(win.search, Qt.Key.Key_Escape)
    assert win.search.text() == "" and QApplication.focusWidget() is win.search
    QTest.keyClick(win.search, Qt.Key.Key_Escape)
    assert QApplication.focusWidget() is win.list
    win.search.setFocus()
    QTest.keyClicks(win.search, "lena")
    QTest.keyClick(win.search, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is win.list and win.current.stem == "lena-fischer"
    QTest.keyClick(win.list, Qt.Key.Key_Return)
    focus = QApplication.focusWidget()
    assert focus is not None and win.editor.isAncestorOf(focus)
    win.hide()


def test_search_says_what_it_searches_and_when_nothing_matches(win, app):
    _shown(win, app)
    assert win.search.placeholderText() == "搜索联系人"
    assert win.search.accessibleName() and win.search.isClearButtonEnabled()
    assert win.search.actions()                          # the magnifier
    win.search.setText("zzzz")
    app.processEvents()
    assert win.list.count() == 0
    assert win.no_match.isVisible() and "zzzz" in win.no_match.text()
    win.search.clear()
    assert win.no_match.isHidden()
    win.hide()


# ---- not a library: the question goes through the prompter
def test_missing_recent_library_offers_next_steps(win, tmp_path):
    gone = str(tmp_path / "usb" / "lib")
    win.settings.recent_libraries.append(gone)
    win.prompter.queue("choice", "forget")
    assert not win.open_recent(gone)
    assert win.prompter.asked[-1] == ("choice", "找不到「lib」", ["forget", "cancel", "other"])
    assert gone not in win.settings.recent_libraries


def test_an_empty_folder_can_become_a_library(win, tmp_path):
    (tmp_path / "fresh").mkdir()
    win.prompter.queue("choice", "create")
    assert win.open_library(tmp_path / "fresh")
    assert win.library.root == (tmp_path / "fresh").resolve()


def test_the_real_prompter_asks_named_choices():
    # MainWindow asks through prompter.choice(parent, title, text, choices).
    assert callable(getattr(dialogs.Prompter, "choice", None))


# ---- welcome page
def test_welcome_rows_fit_their_two_lines(app, tmp_path, monkeypatch):
    from forest import settings as settings_mod
    from test_gui import FakePrompter
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    s = settings_mod.Settings()
    s.recent_libraries = [str(tmp_path / "a" / "first"), str(tmp_path / "b" / "second")]
    w = MainWindow(s, settings_path=tmp_path / "cfg" / "settings.json", prompter=FakePrompter())
    _shown(w, app)
    rows = [w.empty_recent_lay.itemAt(i).widget() for i in range(w.empty_recent_lay.count())]
    assert len(rows) == 2
    for row in rows:
        name, where = row.layout().itemAt(0).widget(), row.layout().itemAt(1).widget()
        assert row.rect().contains(name.geometry()) and row.rect().contains(where.geometry())
        assert where.geometry().top() >= name.geometry().bottom()
    assert rows[1].geometry().top() >= rows[0].geometry().bottom()
    w.hide()


# ---- the window can be 720 px wide in English, sidebar shown
def test_english_window_fits_720_with_the_sidebar(app, lib, tmp_path, monkeypatch):
    from forest import i18n, settings as settings_mod
    from test_gui import FakePrompter, TODAY
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    i18n.set_language("en")
    try:
        w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "cfg" / "settings.json",
                       prompter=FakePrompter(), today=lambda: TODAY)
        assert w.open_library(lib)
        _shown(w, app)
        w.resize(720, 700)
        app.processEvents()
        w.toggle_sidebar()                               # shown by hand in a narrow window
        for show in (w.show_reminders, w.show_capture, lambda: w.open_person("lena-fischer")):
            show()
            w.resize(720, 700)
            app.processEvents()
            page = w.content.currentWidget()
            assert w.width() == 720 and not w.sidebar.isHidden()
            assert page.width() >= page.minimumSizeHint().width()
        w.close()
    finally:
        i18n.set_language("zh")


def test_only_the_page_on_screen_sets_the_minimum_width(win, app):
    _shown(win, app)
    win.show_reminders()
    page = win.content.currentWidget()
    other = win.editor
    assert other is not page
    other.setMinimumWidth(2000)                          # a hidden page, however wide
    try:
        assert win.content.minimumSizeHint().width() < 2000
        assert win.minimumSizeHint().width() < 2000
    finally:
        other.setMinimumWidth(0)
    win.hide()


# ---- 6. selection: an accent highlight with focus, grey without
def _active(win, app):
    from test_gui import wait_for
    _shown(win, app)
    assert wait_for(app, win.isActiveWindow, timeout=5.0)


def _focus(app, widget):
    from test_gui import wait_for
    widget.setFocus()
    assert wait_for(app, widget.hasFocus, timeout=5.0)


def _row_colour(win, app, stem):
    from forest.gui import theme
    win.select(stem)
    app.processEvents()
    item = win.list.currentItem()
    rect = win.list.visualItemRect(item)
    img = win.list.viewport().grab().toImage()
    return img.pixelColor(rect.right() - 8, rect.center().y()).name(), theme.current()


def test_selected_contact_is_accent_with_focus_and_grey_without(win, app):
    _active(win, app)
    _focus(app, win.list)
    colour, t = _row_colour(win, app, "lena-fischer")
    assert colour == t.accent.lower()
    _focus(app, win.search)
    colour, t = _row_colour(win, app, "lena-fischer")
    assert colour == t.list_unfocused.lower()
    win.hide()


def test_current_page_row_is_grey_without_focus_and_accent_with_it(win, app):
    win.show_reminders()
    _active(win, app)
    row = win.nav_reminders
    _focus(app, win.search)
    assert row.isChecked() and not row.property("strong")
    _focus(app, row)
    assert row.property("strong") and row.text_label.property("strong")
    win.hide()


# ---- 7. what a screen reader hears
def test_sidebar_controls_have_names_and_the_badge_is_spoken(win):
    assert win.search.accessibleName() and win.list.accessibleName()
    assert win.tag_filter.accessibleName() != win.tag_filter.currentText()
    win.nav_reminders.set_count(3)
    assert "3" in win.nav_reminders.accessibleName()
    win.nav_reminders.set_count(0)
    assert win.nav_reminders.accessibleName() == win.nav_reminders.text_label.text()


# ---- 9. moving to the Trash needs no alert and can be undone
def test_move_to_trash_asks_nothing_and_undo_brings_it_back(win, lib, app):
    assert win.select("lena-fischer")
    before = len(win.prompter.asked)
    assert win.move_to_trash()
    assert len(win.prompter.asked) == before            # no alert
    assert "lena-fischer" not in win.people and win.notice.action.isVisibleTo(win.notice)
    win.notice.action.click()
    assert "lena-fischer" in win.people and win.current.stem == "lena-fischer"


# ---- 12. the tag filter is a pop-up button, not a heading
def test_tag_filter_reads_as_a_control_and_says_when_it_filters(win, app):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    _shown(win, app)
    tf = win.tag_filter
    assert tf.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert tf.width() < win.list.width()                 # as wide as its text, caret beside it
    win.search.setFocus()
    app.processEvents()
    wheel = QWheelEvent(QPointF(5, 5), QPointF(tf.mapToGlobal(QPoint(5, 5))), QPoint(0, 0), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(tf, wheel)
    assert tf.currentIndex() == 0                        # scrolling past it changes nothing
    tf.setCurrentIndex(tf.findText("faculty"))
    assert win.visible_stems() == ["alex-morgan"]
    assert "faculty" in win.count_label.text() and "1 / 4" in win.count_label.text()
    tf.setCurrentIndex(0)
    assert "faculty" not in win.count_label.text()
    win.hide()


# ---- 13. a cut-short row shows the full name, not the file name
def test_row_tooltip_is_the_name_and_detail(win):
    from forest.gui.people import STEM_ROLE
    item = next(win.list.item(i) for i in range(win.list.count())
                if win.list.item(i).data(STEM_ROLE) == "lena-fischer")
    tip = item.toolTip()
    p = win.people["lena-fischer"]
    assert p.name in tip and "GIS analyst" in tip and ".md" not in tip


# ---- 14. F6 moves between the sidebar and the content
def test_f6_moves_between_sidebar_and_content(win, app):
    _active(win, app)
    assert win.select("lena-fischer")
    win.list.setFocus()
    app.processEvents()
    for key in ("F6", "Shift+F6"):
        QTest.keySequence(win, key)
        app.processEvents()
        focus = QApplication.focusWidget()
        assert focus is not None and win.content.isAncestorOf(focus) and not win.sidebar.isAncestorOf(focus)
        QTest.keySequence(win, key)
        app.processEvents()
        assert QApplication.focusWidget() is win.list
    win.toggle_sidebar()                                 # one area left: focus stays in the content
    QTest.keySequence(win, "F6")
    app.processEvents()
    assert win.content.isAncestorOf(QApplication.focusWidget())
    win.toggle_sidebar()
    assert "F6" in [k.toString() for k in win.act_next_pane.shortcuts()]
    win.hide()


# ---- hooks from Today and the dialogs area
def test_today_find_person_goes_to_search(win, app):
    _active(win, app)
    assert win.show_reminders()
    win.reminders_page.find_person_requested.emit()
    app.processEvents()
    assert win.focusWidget() is win.search              # the window's focus, active or not
    win.hide()
