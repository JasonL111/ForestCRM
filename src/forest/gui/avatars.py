"""A person's own picture: reading it safely, making it from a photo, cropping.

A picked photo is never copied into the library.  forest decodes it with
bounds (file size, pixel count, only JPEG, PNG or WebP, the decoder chosen
from the file's first bytes), lets the user pick a square, draws that square
into a new 256 x 256 image and stores that as a JPEG.  The stored file holds
pixels only: no EXIF (GPS, camera, time), no comments, no colour profile, and
nothing from the original file's other bytes.

Stored pictures are read back with the same bounds and drawn clipped to a
circle; when there is none, or it cannot be read, the drawn letter avatar
stays.
"""
from __future__ import annotations

import os
import stat

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSlider, QWidget

from ..i18n import tr
from ..vault import avatar as store

SIZE = 256                       # stored picture, square
QUALITY = 88                     # JPEG quality; about 15-30 KB at 256 px
WORK_SIDE = 2048                 # the crop dialog works on a copy no larger than this
SOURCE_MAX_BYTES = 40 * 1024 * 1024
SOURCE_MAX_PIXELS = 40_000_000   # 40 MP decodes to 160 MB; Qt's own cap is 256 MB
SOURCE_MAX_SIDE = 20_000
STORED_MAX_PIXELS = 1024 * 1024  # forest writes 256 x 256; anything bigger is not ours


class AvatarError(Exception):
    """Why a picked file cannot become an avatar, in words for the user."""


def sniff(data: bytes) -> bytes | None:
    """The image format from the first bytes, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return b"png"
    if data.startswith(b"\xff\xd8\xff"):
        return b"jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return b"webp"
    return None


def readable_formats() -> list[bytes]:
    """Formats forest accepts that this Qt can decode (WebP needs a plugin)."""
    have = {bytes(f).lower() for f in QImageReader.supportedImageFormats()}
    return [f for f in (b"jpeg", b"png", b"webp") if f in have]


def decode(data: bytes, max_pixels: int, *, auto_transform: bool = False) -> QImage | None:
    """Decode ``data`` with the decoder its first bytes name, or None.

    Never lets Qt guess the format, and refuses images whose declared size
    is empty or over ``max_pixels`` before decoding any pixels."""
    fmt = sniff(data)
    if fmt is None or fmt not in readable_formats():
        return None
    buf = QBuffer()
    buf.setData(QByteArray(data))
    if not buf.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    reader = QImageReader(buf, fmt)
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(auto_transform)
    size = reader.size()
    if (size.isEmpty() or size.width() > SOURCE_MAX_SIDE or size.height() > SOURCE_MAX_SIDE
            or size.width() * size.height() > max_pixels):
        return None
    image = reader.read()
    buf.close()
    return None if image.isNull() else image


def read_source(path: str | os.PathLike) -> bytes:
    """The bytes of a picked file: a regular file of at most SOURCE_MAX_BYTES.
    The user chose the file, so a link to a picture is fine; a pipe or a
    device is not (O_NONBLOCK keeps a FIFO from hanging the window)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise AvatarError(tr("打不开这个文件，请检查权限。")) from None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise AvatarError(tr("这不是一个普通文件。"))
    with os.fdopen(fd, "rb") as f:
        if st.st_size > SOURCE_MAX_BYTES:
            raise AvatarError(tr("图片文件太大了（最多 40 MB）。"))
        data = f.read(SOURCE_MAX_BYTES + 1)
    if len(data) > SOURCE_MAX_BYTES:
        raise AvatarError(tr("图片文件太大了（最多 40 MB）。"))
    return data


def load_source(path: str | os.PathLike) -> QImage:
    """Decode a picked photo, upright (EXIF orientation applied), and shrink
    it to at most WORK_SIDE so the original's pixels don't stay in memory."""
    data = read_source(path)
    fmt = sniff(data)
    names = {b"jpeg": "JPEG", b"png": "PNG", b"webp": "WebP"}
    if fmt is None or fmt not in readable_formats():
        accepted = tr("、").join(names[f] for f in readable_formats())
        raise AvatarError(tr("只能用 {formats} 图片。", formats=accepted))
    image = decode(data, SOURCE_MAX_PIXELS, auto_transform=True)
    del data
    if image is None:
        raise AvatarError(tr("读不了这张图片：文件可能已损坏，或者尺寸太大（最多 4000 万像素）。"))
    if max(image.width(), image.height()) > WORK_SIDE:
        image = image.scaled(WORK_SIDE, WORK_SIDE, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    return image


def default_square(image: QImage) -> QRectF:
    """The largest centred square."""
    side = min(image.width(), image.height())
    return QRectF((image.width() - side) / 2, (image.height() - side) / 2, side, side)


def render(image: QImage, square: QRectF) -> QImage:
    """``square`` of ``image`` drawn into a new SIZE x SIZE opaque image.
    Transparent parts become white."""
    out = QImage(SIZE, SIZE, QImage.Format.Format_RGB32)
    out.fill(QColor("#ffffff"))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.drawImage(QRectF(0, 0, SIZE, SIZE), image, square)
    p.end()
    return out


def encode(image: QImage) -> bytes:
    """JPEG bytes of a SIZE x SIZE image, with no metadata of any kind."""
    if image.size() != QSize(SIZE, SIZE):
        raise ValueError("avatar must be square")
    # A fresh image: no text keys (written as JPEG comments) and no colour
    # space (written as an ICC profile), whatever ``image`` carried.
    clean = QImage(SIZE, SIZE, QImage.Format.Format_RGB32)
    clean.fill(QColor("#ffffff"))
    p = QPainter(clean)
    p.drawImage(0, 0, image)
    p.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not clean.save(buf, "JPG", QUALITY):
        raise ValueError("JPEG encoding failed")
    data = bytes(buf.data())
    store.check_data(data)
    return data


class AvatarStore:
    """Decoded pictures of the open library, read on first use."""

    def __init__(self):
        self._lib = None
        self._cache: dict[str, QImage | None] = {}

    def reset(self, library=None) -> None:
        self._lib = library
        self._cache.clear()

    def forget(self, stem: str) -> None:
        self._cache.pop(stem, None)

    def image(self, stem: str) -> QImage | None:
        if not stem or self._lib is None:
            return None
        if stem not in self._cache:
            img = None
            try:
                data = self._lib.read_avatar(stem)
            except (OSError, ValueError):
                data = None
            if data:
                img = decode(data, STORED_MAX_PIXELS)
            self._cache[stem] = img
        return self._cache[stem]

    def has(self, stem: str) -> bool:
        return self.image(stem) is not None


# ------------------------------------------------------------------ crop
class CropView(QWidget):
    """The photo behind a round window.  Drag or the arrow keys move it (Shift
    for bigger steps); the wheel, + and - or the slider zoom.  It takes
    keyboard focus and draws the focus ring around the circle (HIG
    Accessibility: everything works from the keyboard alone)."""

    changed = Signal()
    VIEW = 260          # diameter of the round window, in pixels
    MAX_ZOOM = 8.0
    STEP = 4            # arrow key, in screen pixels
    BIG_STEP = 20       # Shift + arrow
    ZOOM_STEP = 1.15    # one wheel notch, or + / -

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.image = image
        self.base = float(min(image.width(), image.height()))
        self.zoom = 1.0
        self.centre = QPointF(image.width() / 2, image.height() / 2)
        self._drag: QPointF | None = None
        self.setFixedSize(self.VIEW + 40, self.VIEW + 40)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(tr("拖动或用方向键调整位置，滚轮或＋/－缩放"))
        self.setAccessibleName(tr("头像范围"))
        self.setAccessibleDescription(tr("方向键移动照片，按住 Shift 移动更多；＋和－缩放。"))

    def side(self) -> float:
        return self.base / self.zoom

    def square(self) -> QRectF:
        s = self.side()
        return QRectF(self.centre.x() - s / 2, self.centre.y() - s / 2, s, s)

    def _clamp(self) -> None:
        h = self.side() / 2
        x = min(max(self.centre.x(), h), self.image.width() - h)
        y = min(max(self.centre.y(), h), self.image.height() - h)
        self.centre = QPointF(x, y)

    def set_zoom(self, zoom: float) -> None:
        self.zoom = min(max(zoom, 1.0), self.MAX_ZOOM)
        self._clamp()
        self.update()
        self.changed.emit()

    def move_by(self, dx: float, dy: float) -> None:
        """Move the picture by (dx, dy) screen pixels."""
        k = self.side() / self.VIEW
        self.centre = QPointF(self.centre.x() - dx * k, self.centre.y() - dy * k)
        self._clamp()
        self.update()
        self.changed.emit()

    def _window(self) -> QRectF:
        m = (self.width() - self.VIEW) / 2
        return QRectF(m, (self.height() - self.VIEW) / 2, self.VIEW, self.VIEW)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        win = self._window()
        k = self.VIEW / self.side()
        sq = self.square()
        target = QRectF(win.left() - sq.left() * k, win.top() - sq.top() * k,
                        self.image.width() * k, self.image.height() * k)
        p.fillRect(self.rect(), QColor(0, 0, 0, 40))
        p.drawImage(target, self.image)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        hole = QPainterPath()
        hole.addEllipse(win)
        p.fillPath(shade.subtracted(hole), QColor(0, 0, 0, 140))
        p.setPen(QPen(QColor(255, 255, 255, 220), 2))
        p.drawEllipse(win)
        if self.hasFocus():
            from . import theme
            p.setPen(QPen(QColor(theme.current().focus_ring), 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(win.adjusted(-4, -4, 4, 4))
        p.end()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        step = self.BIG_STEP if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else self.STEP
        moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
                 Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
        if key in moves:
            self.move_by(*moves[key])
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.set_zoom(self.zoom * self.ZOOM_STEP)
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.set_zoom(self.zoom / self.ZOOM_STEP)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            pos = event.position()
            self.move_by(pos.x() - self._drag.x(), pos.y() - self._drag.y())
            self._drag = pos

    def mouseReleaseEvent(self, _event) -> None:
        self._drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def wheelEvent(self, event) -> None:
        steps = event.angleDelta().y() / 120
        if steps:
            self.set_zoom(self.zoom * (self.ZOOM_STEP ** steps))


def zoom_slider(view: CropView) -> QSlider:
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(100, int(CropView.MAX_ZOOM * 100))
    s.setValue(100)
    s.setToolTip(tr("缩放"))
    s.setAccessibleName(tr("缩放"))
    s.valueChanged.connect(lambda v: view.set_zoom(v / 100))

    def follow():
        s.blockSignals(True)
        s.setValue(round(view.zoom * 100))
        s.blockSignals(False)
    view.changed.connect(follow)
    return s
