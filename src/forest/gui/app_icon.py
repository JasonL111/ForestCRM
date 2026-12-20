"""forest's own icon for its windows (title bar, task switcher, Alt+Tab).

The desktop shows the icon of the menu entry that matches the window, but the
AppImage usually has no menu entry on the host, so the window would get the
compositor's generic one.  forest therefore sets its icon on the application
itself: Qt passes it to X11 (_NET_WM_ICON) and to Wayland compositors that
take a window icon (xdg-toplevel-icon).

The icon comes from data/forest.svg next to the sources (a checkout or the
AppImage), else from the icon theme under the desktop file's name (Flatpak
installs it as io.github.jasonl111.Forest).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, qVersion
from PySide6.QtGui import QGuiApplication, QIcon, QIconEngine, QImage, QPixmap

ROOT = Path(__file__).resolve().parents[3]       # src/forest/gui/app_icon.py -> checkout / bundle
SIZES = (16, 22, 24, 32, 48, 64, 128, 256)


def icon_file(root: Path = ROOT) -> Path | None:
    p = root / "data" / "forest.svg"
    return p if p.is_file() else None


def app_icon(theme_name: str = "forest", root: Path = ROOT) -> QIcon:
    """The icon as bitmaps at the usual sizes: Qt hands a window system
    (Wayland's xdg-toplevel-icon, X11's _NET_WM_ICON) the sizes an icon
    lists, and an SVG icon lists none.  The theme's icon as it is when there
    is no file, and an empty QIcon when neither has one."""
    path = icon_file(root)
    if path is None:
        return QIcon.fromTheme(theme_name) if QIcon.hasThemeIcon(theme_name) else QIcon()
    svg = QIcon(str(path))
    icon = QIcon()
    for s in SIZES:
        # The compositor consumes these bitmaps directly. Downsample a
        # higher-resolution render for clean alpha coverage on the tiny
        # title-bar circle, without softening the large launcher icon.
        render_size = s * 4 if s <= 32 else s
        pm = svg.pixmap(QSize(render_size, render_size), 1.0)
        if pm.isNull() or pm.size() != QSize(render_size, render_size):
            return svg                         # no SVG plugin: let Qt do what it can
        if render_size != s:
            pm = pm.scaled(s, s, Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        pm.setDevicePixelRatio(1.0)
        icon.addPixmap(pm)
    return icon


def needs_wayland_icon_workaround(platform: str, qt_version: str) -> bool:
    # The AppImage pins 6.12.1; reassess the native sender when updating it.
    return platform.startswith("wayland") and qt_version == "6.12.1"


class _WaylandWindowIconEngine(QIconEngine):
    """Compensate for Qt 6.12.1's straight-alpha Wayland icon buffer.

    Qt paints QIcon::pixmap() into Format_ARGB32, but the Wayland SHM
    receiver reads premultiplied ARGB8888. Carry the intended wire bytes
    in that format label and keep Qt's same-format copy byte-for-byte.
    Direct QIcon::paint() still draws the normal icon for Qt decorations.
    """

    def __init__(self, source: QIcon):
        super().__init__()
        self.source = QIcon(source)

    def clone(self):
        return _WaylandWindowIconEngine(self.source)

    def availableSizes(self, mode, state):
        return self.source.availableSizes(mode, state)

    def actualSize(self, size, mode, state):
        return self.source.actualSize(size, mode, state)

    def paint(self, painter, rect, mode, state):
        self.source.paint(painter, rect, Qt.AlignmentFlag.AlignCenter, mode, state)

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        original = self.source.pixmap(size, scale, mode, state)
        if original.isNull():
            return original
        pixels = original.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        pixels.reinterpretAsFormat(QImage.Format.Format_ARGB32)
        prepared = QPixmap.fromImage(pixels, Qt.ImageConversionFlag.NoFormatConversion)
        prepared.setDevicePixelRatio(original.devicePixelRatio())
        return prepared


def window_icon(theme_name: str, *, appimage: bool) -> QIcon:
    icon = app_icon(theme_name)
    if (appimage and not icon.isNull()
            and needs_wayland_icon_workaround(QGuiApplication.platformName(), qVersion())):
        return QIcon(_WaylandWindowIconEngine(icon))
    return icon
