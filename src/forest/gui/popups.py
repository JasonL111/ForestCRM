"""Rounded popups: menus, combo box lists and tooltips.

The style sheet gives these popups rounded corners, but a popup is its own
window and Qt fills the whole rectangle first, so the rounding showed up
inside a square box.  Making the popup window see-through outside what the
style sheet paints leaves just the rounded shape.

This has to happen before the popup's window is first created, so it is
done when Qt polishes the widget: a menu and a tooltip are polished just
before they are created, and a combo box is polished long before its list
window is.

A see-through window needs a compositor.  Wayland always has one and so do
KDE, GNOME and Xfce on X11; on an X11 desktop without one the corners would
turn black, so there the popups stay as they were.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QComboBox, QFrame, QMenu, QWidget

_compositing: bool | None = None


def _x11_compositing() -> bool:
    """Whether an X11 compositing manager is running (it owns the
    _NET_WM_CM_S<screen> selection).  Assumes yes when it can't tell, since
    almost every X11 desktop composites today."""
    name = ctypes.util.find_library("X11")
    if not name or not os.environ.get("DISPLAY"):
        return True
    try:
        x = ctypes.CDLL(name)
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x.XInternAtom.restype = ctypes.c_ulong
        x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x.XGetSelectionOwner.restype = ctypes.c_ulong
        x.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        dpy = x.XOpenDisplay(None)
        if not dpy:
            return True
        try:
            atom = x.XInternAtom(dpy, f"_NET_WM_CM_S{x.XDefaultScreen(dpy)}".encode(), 0)
            return bool(x.XGetSelectionOwner(dpy, atom))
        finally:
            x.XCloseDisplay(dpy)
    except (OSError, AttributeError):
        return True


def see_through_supported() -> bool:
    global _compositing
    if _compositing is None:
        platform = QGuiApplication.platformName()
        _compositing = _x11_compositing() if platform == "xcb" else True
    return _compositing


def make_rounded(popup: QWidget) -> None:
    """Let a popup window show only what the style sheet paints.  Must run
    before its window exists; does nothing after that, or twice."""
    if (popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            or popup.testAttribute(Qt.WidgetAttribute.WA_WState_Created)):
        return
    popup.setWindowFlags(popup.windowFlags() | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
    popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)


class _SkipPaint(QObject):
    """Keeps a widget from painting itself; its children still paint."""

    def eventFilter(self, obj, event) -> bool:
        return event.type() == QEvent.Type.Paint


def round_combo_popup(combo: QComboBox) -> None:
    """The list of a combo box sits in a container window that paints a
    square panel of its own around it.  The container paints nothing now and
    has no frame or margins, so the list's rounded border is the edge."""
    container = combo.view().window()
    if container is combo.window() or container.property("forestRounded"):
        return
    container.setProperty("forestRounded", True)
    container.installEventFilter(_SkipPaint(container))
    if isinstance(container, QFrame):
        container.setFrameShape(QFrame.Shape.NoFrame)
        container.setLineWidth(0)
    container.setContentsMargins(0, 0, 0, 0)
    if container.layout() is not None:
        container.layout().setContentsMargins(0, 0, 0, 0)
    make_rounded(container)


class RoundedPopups(QObject):
    """Application-wide: rounds each menu, combo box list and tooltip as
    Qt polishes it."""

    def eventFilter(self, obj, event) -> bool:
        if event.type() != QEvent.Type.Polish or not see_through_supported():
            return False
        if isinstance(obj, QMenu) or obj.inherits("QTipLabel"):
            make_rounded(obj)
        elif isinstance(obj, QComboBox):
            round_combo_popup(obj)
        return False


def install(app) -> RoundedPopups:
    f = RoundedPopups(app)
    app.installEventFilter(f)
    return f
