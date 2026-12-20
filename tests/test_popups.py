"""Popups (menus, combo box lists, tooltips) are rounded windows, not a
rounded shape inside a square box."""

from __future__ import annotations

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QMenu, QToolTip, QWidget  # noqa: E402

from forest.gui import popups, theme  # noqa: E402

SEE_THROUGH = Qt.WidgetAttribute.WA_TranslucentBackground


@pytest.fixture()
def app(monkeypatch):
    a = QApplication.instance() or QApplication([])
    monkeypatch.setattr(popups, "_compositing", True)
    f = popups.install(a)
    yield a
    a.removeEventFilter(f)


@pytest.fixture(params=[False, True], ids=["light", "dark"])
def sheet(request):
    return theme.stylesheet(theme.tokens(request.param))


def alpha(widget: QWidget, x: int, y: int) -> int:
    img = widget.grab().toImage()
    return img.pixelColor(x, y).alpha()


def test_tag_filter_list_has_no_square_box(app, sheet):
    combo = QComboBox()
    combo.setObjectName("TagFilter")
    combo.setStyleSheet(sheet)
    combo.addItems(["全部标签", "china", "close", "friends", "osu"])
    combo.show()
    app.processEvents()
    container = combo.view().window()
    assert container is not combo.window()
    assert container.testAttribute(SEE_THROUGH)
    container.resize(200, 160)
    combo.view().setGeometry(container.rect())
    assert alpha(container, 0, 0) == 0                     # corner: nothing behind the rounding
    assert alpha(container, 0, 80) == 255                  # the list's border
    assert alpha(container, 100, 80) == 255                # the list itself
    combo.showPopup()
    app.processEvents()
    assert container.testAttribute(SEE_THROUGH) and container.frameShape() == container.Shape.NoFrame
    combo.hidePopup()
    combo.deleteLater()


def test_every_combo_box_is_rounded(app, sheet):
    plain = QComboBox()                                   # e.g. the trash retention choice
    plain.setStyleSheet(sheet)
    plain.addItems(["保留 7 天", "保留 30 天"])
    plain.show()
    app.processEvents()
    assert plain.view().window().testAttribute(SEE_THROUGH)
    plain.deleteLater()


def test_menus_and_submenus_are_rounded(app, sheet):
    menu = QMenu()
    menu.setStyleSheet(sheet)
    for text in ("打开库…", "新建库…", "退出"):
        menu.addAction(text)
    sub = menu.addMenu("最近的库")
    sub.addAction("/tmp/a")
    menu.popup(QPoint(100, 100))
    app.processEvents()
    assert menu.testAttribute(SEE_THROUGH)
    assert menu.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert alpha(menu, 0, 0) == 0
    assert alpha(menu, menu.width() // 2, menu.height() // 2) == 255
    menu.hide()
    sub.popup(QPoint(120, 120))
    app.processEvents()
    assert sub.testAttribute(SEE_THROUGH)
    sub.hide()
    menu.deleteLater()


def test_tooltips_are_rounded(app):
    owner = QWidget()
    owner.show()
    QToolTip.showText(owner.mapToGlobal(QPoint(5, 5)), "匹配姓名、别名、文件名和正文", owner)
    app.processEvents()
    tips = [w for w in QApplication.topLevelWidgets() if w.inherits("QTipLabel")]
    assert tips and all(t.testAttribute(SEE_THROUGH) for t in tips)
    QToolTip.hideText()
    owner.deleteLater()


def test_no_compositor_keeps_popups_opaque(app, monkeypatch):
    """On X11 without a compositor a see-through corner would be black."""
    monkeypatch.setattr(popups, "_compositing", False)
    combo = QComboBox()
    combo.addItems(["a", "b"])
    combo.show()
    app.processEvents()
    assert not combo.view().window().testAttribute(SEE_THROUGH)
    menu = QMenu()
    menu.addAction("x")
    menu.ensurePolished()
    assert not menu.testAttribute(SEE_THROUGH)
    combo.deleteLater()
    menu.deleteLater()


def test_a_created_window_is_left_alone(app):
    """Changing flags of a window that already exists would hide and
    recreate it; only popups that aren't created yet are changed."""
    menu = QMenu()
    menu.winId()
    popups.make_rounded(menu)
    assert not menu.testAttribute(SEE_THROUGH)
    menu.deleteLater()
