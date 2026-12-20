"""Decode local photos with limits and export only the cropped pixels."""
import os
import stat

from gi.repository import Gdk, GdkPixbuf, Gtk

from ..i18n import tr


def decode(data, *, stored=False):
    if data.startswith(b"\xff\xd8\xff"):
        kind = "jpeg"
    elif not stored and data.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    else:
        raise ValueError("Unsupported photo")
    loader = GdkPixbuf.PixbufLoader.new_with_type(kind)
    rejected = False

    def size(loader, w, h):
        nonlocal rejected
        rejected = (min(w, h) < 1 or max(w, h) > 20000
                    or w * h > (1024**2 if stored else 40_000_000))
        if rejected:
            loader.set_size(1, 1)
        elif max(w, h) > 2048:
            loader.set_size(max(1, w * 2048 // max(w, h)), max(1, h * 2048 // max(w, h)))

    loader.connect("size-prepared", size)
    try:
        loader.write(data)
    finally:
        loader.close()
    if rejected or loader.get_pixbuf() is None:
        raise ValueError("Invalid photo")
    return loader.get_pixbuf().apply_embedded_orientation()


def read_photo(path):
    if not path:
        raise ValueError("Local files only")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        limit = 40 * 1024**2
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Invalid file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Oversize file")
    return decode(data)


def crop(photo, zoom, x, y):
    w, h = photo.get_width(), photo.get_height()
    side = max(1, int(min(w, h) / zoom))
    square = photo.new_subpixbuf(round(x * (w - side)), round(y * (h - side)), side, side)
    result = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 256, 256)
    result.fill(0xffffffff)
    square.composite(result, 0, 0, 256, 256, 0, 0, 256 / side, 256 / side,
                     GdkPixbuf.InterpType.BILINEAR, 255)
    return result


def jpeg(square):
    ok, data = square.save_to_bufferv("jpeg", ["quality"], ["88"])
    if not ok:
        raise ValueError("JPEG export failed")
    return data


def crop_controls(box, photo):
    preview = Gtk.Picture(width_request=144, height_request=144, halign=Gtk.Align.CENTER)
    preview.update_property([Gtk.AccessibleProperty.LABEL], [tr("头像预览")])
    box.append(preview)
    scales = []

    def selected():
        return crop(photo, *(scale.get_value() for scale in scales))

    def refresh(*_):
        preview.set_paintable(Gdk.Texture.new_for_pixbuf(selected()))

    for title, low, high, initial in ((tr("缩放"), 1, 5, 1), (tr("水平位置"), 0, 1, .5),
                                      (tr("垂直位置"), 0, 1, .5)):
        box.append(Gtk.Label(label=title, xalign=0))
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, .01)
        scale.set_value(initial)
        scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        scale.connect("value-changed", refresh)
        scales.append(scale)
        box.append(scale)
    refresh()
    return selected
