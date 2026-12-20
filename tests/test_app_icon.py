"""forest's own window icon (title bar, task switcher, taskbar)."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from forest.gui import app_icon  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_icon_is_bitmaps_at_every_size(app):
    """Qt hands Wayland and X11 the sizes an icon lists; an SVG icon lists none."""
    icon = app_icon.app_icon()
    assert not icon.isNull()
    assert [s.width() for s in icon.availableSizes()] == list(app_icon.SIZES)
    for s in app_icon.SIZES:
        img = icon.pixmap(s, s).toImage()
        assert img.pixelColor(s // 2, s // 2).alpha() == 255         # drawn, not blank


def test_small_titlebar_icon_has_a_soft_transparent_edge(app):
    icon = app_icon.app_icon()
    for size in (16, 22, 24, 32):
        img = icon.pixmap(size, size).toImage()
        assert img.pixelColor(0, 0).alpha() == 0
        assert img.pixelColor(size // 2, 0).alpha() < 100
        assert img.pixelColor(size // 2, 2).alpha() == 255
        assert any(
            0 < img.pixelColor(x, y).alpha() < 255
            for y in range(size) for x in range(size)
        )


def test_no_file_and_no_theme_icon_is_empty(app, tmp_path):
    assert app_icon.app_icon("forest-no-such-icon", tmp_path).isNull()


def test_icon_file_is_only_a_drawing():
    """The icon is the bundled app icon: plain shapes, nothing linked or scripted."""
    root = ET.parse(REPO / "data" / "forest.svg").getroot()
    tags = {e.tag.rsplit("}", 1)[-1] for e in root.iter()}
    assert tags <= {"svg", "title", "defs", "g", "path", "circle", "rect", "ellipse",
                    "linearGradient", "radialGradient", "stop"}
    for e in root.iter():
        assert not any("href" in k or k.startswith("on") for k in e.attrib)


@pytest.mark.parametrize(("platform", "version", "needs_fix"), [
    ("wayland", "6.12.1", True),
    ("wayland-egl", "6.12.1", True),
    ("xcb", "6.12.1", False),
    ("offscreen", "6.12.1", False),
    ("wayland", "6.12.2", False),
])
def test_wayland_icon_workaround_gate(platform, version, needs_fix):
    assert app_icon.needs_wayland_icon_workaround(platform, version) is needs_fix


def _native_buffer(pixmap):
    from PySide6.QtGui import QImage, QPainter
    wire = QImage(pixmap.size(), QImage.Format.Format_ARGB32)
    wire.fill(0)
    with QPainter(wire) as painter:
        painter.drawPixmap(wire.rect(), pixmap, pixmap.rect())
    return wire


def test_wayland_window_icon_pixel_transport(app):
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QIcon, QImage
    original = app_icon.app_icon()
    transported = QIcon(app_icon._WaylandWindowIconEngine(original))
    assert transported.availableSizes() == original.availableSizes()
    for size in original.availableSizes():
        ordinary = original.pixmap(size, 1.0)
        expected = ordinary.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        # Reproduce the old tint on a real antialiased edge before verifying
        # the exact same pinned Qt QPainter/ARGB32 copy used by the sender.
        if size == QSize(16, 16):
            old_wire = _native_buffer(ordinary)
            assert old_wire.constBits().tobytes() != expected.constBits().tobytes()
        shipped = _native_buffer(transported.pixmap(size, 1.0))
        assert shipped.constBits().tobytes() == expected.constBits().tobytes()


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_wrapped_icon_direct_paint_matches_normal_qt_icon(app, scale):
    from PySide6.QtGui import QIcon, QImage, QPainter
    original = app_icon.app_icon()
    transported = QIcon(app_icon._WaylandWindowIconEngine(original))

    def paint(icon):
        output = QImage(round(20 * scale), round(20 * scale), QImage.Format.Format_ARGB32_Premultiplied)
        output.setDevicePixelRatio(scale)
        output.fill(0)
        with QPainter(output) as painter:
            icon.paint(painter, 0, 0, 20, 20)
        return output.constBits().tobytes()

    assert paint(transported) == paint(original)
