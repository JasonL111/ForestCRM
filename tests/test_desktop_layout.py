"""Desktop layout and keyboard regressions, using fictional data."""
from test_gui import app, lib, win  # noqa: F401
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from forest.gui.widgets import TagEdit


def test_avatar_keyboard_menu(win, app):
    activations = []
    win.editor.avatar_clicked.disconnect(win._avatar_menu)
    win.editor.avatar_clicked.connect(lambda: activations.append(True))
    win.open_person("alex-morgan")
    win.show()
    app.processEvents()
    avatar = win.editor.avatar
    avatar.setFocus()
    QTest.keyClick(avatar, Qt.Key.Key_Space)
    assert activations == [True]
    win.hide()


def test_narrow_task_picker_preserves_question(win, app):
    win.show_assistant()
    win.show()
    page = win.assistant_page
    # Below 860 px the sidebar hides by itself, so a 640 px window gives the
    # page its full width and the segmented picker still fits.
    win.resize(640, 640)
    app.processEvents()
    assert win.sidebar.isHidden() and page.task_row.isVisible()
    assert page.task.width() >= page.task.sizeHint().width()          # not squeezed
    # With the sidebar shown again (显示 › 显示边栏) the page is narrow and
    # the picker switches to the pop-up.
    win.act_sidebar.trigger()
    app.processEvents()
    assert not win.sidebar.isHidden()
    assert page.compact_task.isVisible() and not page.task_row.isVisible()
    page.compact_task.activated.emit(1)
    page.question.setPlainText("Keep this text")
    win.resize(1400, 800)
    app.processEvents()
    assert page.task.buttons[1].isChecked()
    assert page.task_row.isVisible()
    assert page.question.toPlainText() == "Keep this text"
    win.hide()


def test_chips_wrap_without_hiding_input(app):
    field = TagEdit()
    field.set_values(["one", "two", "three", "four"])
    field.resize(field.sizeHint().width() // 2, field.sizeHint().height() * 5)
    field.show()
    app.processEvents()
    assert field.input.y() > field.chips()[0].y()
    assert field.rect().contains(field.input.geometry())
    field.close()


def test_model_switch_keyboard_focus_and_state(win, app):
    win.show_model()                             # the Settings window, in front
    win.model_page.advanced.setChecked(True)     # 省显存 is under 高级选项
    toggle = win.model_page.kv
    toggle.setFocus()
    app.processEvents()
    assert toggle.hasFocus() and toggle.accessibleName()
    before = toggle.isChecked()
    focused = toggle.grab().toImage()
    toggle.clearFocus()
    assert toggle.grab().toImage() != focused
    toggle.setFocus()
    QTest.keyClick(toggle, Qt.Key.Key_Space)
    assert toggle.isChecked() != before
    win.settings_window().close()
