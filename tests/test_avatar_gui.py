"""Turning a photo into an avatar, and the avatar in the window.  Headless Qt."""
from __future__ import annotations

import os
import shutil
import struct
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

from forest import settings as settings_mod  # noqa: E402
from forest.gui import avatars, theme  # noqa: E402
from forest.gui.main_window import MainWindow  # noqa: E402
from forest.vault import Library  # noqa: E402
from test_gui import TODAY, FakePrompter  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "library"
SECRET = b"forest-gps-marker-42.3601N"


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def two_tone(w: int, h: int) -> QImage:
    """Left half red, right half blue."""
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor("#ff0000"))
    for x in range(w // 2, w):
        for y in range(h):
            img.setPixelColor(x, y, QColor("#0000ff"))
    return img


def encoded(img: QImage, fmt: str) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert img.save(buf, fmt)
    return bytes(buf.data())


def exif_segment(orientation: int, description: bytes) -> bytes:
    """A little-endian EXIF APP1 with ImageDescription and Orientation."""
    desc = description + b"\0"
    data_at = 8 + 2 + 2 * 12 + 4
    ifd = struct.pack("<H", 2)
    ifd += struct.pack("<HHII", 0x010E, 2, len(desc), data_at)
    ifd += struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0)
    ifd += struct.pack("<I", 0)
    tiff = b"II*\0" + struct.pack("<I", 8) + ifd + desc
    body = b"Exif\0\0" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def comment_segment(text: bytes) -> bytes:
    return b"\xff\xfe" + struct.pack(">H", len(text) + 2) + text


def phone_photo(tmp_path: Path) -> Path:
    """A 40 x 20 JPEG that says "rotate 90°" and carries a GPS-like marker."""
    jpeg = encoded(two_tone(40, 20), "JPG")
    jpeg = jpeg[:2] + exif_segment(6, SECRET) + comment_segment(b"forest-comment-" + SECRET) + jpeg[2:]
    path = tmp_path / "IMG_0001.jpg"
    path.write_bytes(jpeg)
    return path


# ------------------------------------------------------------- pictures
def test_photo_becomes_a_clean_small_jpeg(app, tmp_path):
    path = phone_photo(tmp_path)
    assert SECRET in path.read_bytes()
    src = avatars.load_source(path)
    assert (src.width(), src.height()) == (20, 40)            # EXIF orientation applied
    out = avatars.render(src, avatars.default_square(src))
    data = avatars.encode(out)
    assert data.startswith(b"\xff\xd8\xff")
    assert SECRET not in data and b"Exif" not in data and b"forest-comment" not in data
    assert b"ICC_PROFILE" not in data
    back = QImage.fromData(data)
    assert (back.width(), back.height()) == (avatars.SIZE, avatars.SIZE)
    assert len(data) < 64 * 1024


def test_png_with_text_and_transparency(app, tmp_path):
    img = QImage(30, 30, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    img.setText("Comment", "forest-png-marker")
    path = tmp_path / "a.png"
    path.write_bytes(encoded(img, "PNG"))
    out = avatars.render(avatars.load_source(path), QRectF(0, 0, 30, 30))
    data = avatars.encode(out)
    assert b"forest-png-marker" not in data
    assert QImage.fromData(data).pixelColor(128, 128).name() == "#ffffff"


def test_large_photos_are_shrunk_for_cropping(app, tmp_path):
    path = tmp_path / "big.png"
    path.write_bytes(encoded(QImage(3000, 1000, QImage.Format.Format_RGB32), "PNG"))
    src = avatars.load_source(path)
    assert max(src.width(), src.height()) == avatars.WORK_SIDE


@pytest.mark.parametrize("make, message", [
    (lambda p: p.write_bytes(b"GIF89a" + b"\0" * 40), "只能用"),
    (lambda p: p.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>"), "只能用"),
    (lambda p: p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 40), "读不了"),
    (lambda p: p.write_bytes(b"\xff\xd8\xff\xe0broken"), "读不了"),
    (lambda p: os.mkfifo(p), "不是一个普通文件"),
    (lambda p: p.mkdir(), "不是一个普通文件"),
    (lambda p: None, "打不开"),
])
def test_unusable_files(app, tmp_path, make, message):
    path = tmp_path / "pick"
    make(path)
    with pytest.raises(avatars.AvatarError) as e:
        avatars.load_source(path)
    assert message in str(e.value)


def test_size_limits(app, tmp_path, monkeypatch):
    path = tmp_path / "p.png"
    path.write_bytes(encoded(QImage(100, 100, QImage.Format.Format_RGB32), "PNG"))
    monkeypatch.setattr(avatars, "SOURCE_MAX_PIXELS", 9_999)
    with pytest.raises(avatars.AvatarError, match="4000 万像素"):
        avatars.load_source(path)
    monkeypatch.setattr(avatars, "SOURCE_MAX_PIXELS", 40_000_000)
    monkeypatch.setattr(avatars, "SOURCE_MAX_BYTES", 100)
    with pytest.raises(avatars.AvatarError, match="太大"):
        avatars.load_source(path)


def test_huge_declared_size_is_refused_before_decoding(app):
    # A PNG header that claims 30000 x 30000: rejected from the header alone.
    ihdr = struct.pack(">IIBBBBB", 30000, 30000, 8, 2, 0, 0, 0)
    import zlib
    chunk = b"IHDR" + ihdr
    png = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + chunk
           + struct.pack(">I", zlib.crc32(chunk)))
    assert avatars.decode(png, avatars.SOURCE_MAX_PIXELS) is None


def test_crop_view_moves_and_zooms_inside_the_photo(app):
    view = avatars.CropView(two_tone(400, 200))
    assert view.square() == QRectF(100, 0, 200, 200)          # largest centred square
    view.move_by(10_000, 0)                                    # dragged far right: shows the left edge
    assert view.square().left() == 0
    view.set_zoom(4)
    assert view.square().width() == 50
    view.set_zoom(100)
    assert view.zoom == avatars.CropView.MAX_ZOOM
    view.set_zoom(0.1)
    assert view.zoom == 1.0
    view.move_by(-10_000, -10_000)
    sq = view.square()
    assert sq.right() == 400 and sq.top() == 0
    out = avatars.render(view.image, QRectF(0, 0, 100, 100))
    assert out.pixelColor(128, 128).red() > 200               # the red half


def test_store_falls_back_for_bad_pictures(app, lib_dir):
    lib = Library(lib_dir)
    store = avatars.AvatarStore()
    store.reset(lib)
    assert store.image("chen-yu") is None
    pics = lib_dir / "people" / "avatars"
    pics.mkdir()
    (pics / "chen-yu.jpg").write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg")
    (pics / "lena-fischer.jpg").symlink_to(lib_dir / "_template.md")
    big = encoded(QImage(1500, 1500, QImage.Format.Format_RGB32), "JPG")
    (pics / "wang-xiao.jpg").write_bytes(big)
    store.reset(lib)
    assert store.image("chen-yu") is None
    assert store.image("lena-fischer") is None
    assert store.image("wang-xiao") is None                   # not something forest wrote
    assert store.image("../chen-yu") is None


# --------------------------------------------------------------- window
@pytest.fixture()
def win(app, tmp_path, monkeypatch):
    root = tmp_path / "library"
    shutil.copytree(FIXTURES, root)
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    prompter = FakePrompter()
    prompter.choose_image = lambda parent, start: (prompter.asked.append(("choose_image", start))
                                                   or prompter._next("image"))
    prompter.crop_avatar = lambda parent, image: (prompter.asked.append(("crop",))
                                                  or prompter._next("crop", avatars.render(
                                                      image, avatars.default_square(image))))
    prompter.remove_avatar = lambda parent, name: (prompter.asked.append(("remove_avatar", name))
                                                   or prompter._next("remove_avatar", False))
    w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "cfg" / "settings.json",
                   prompter=prompter, today=lambda: TODAY)
    assert w.open_library(root)
    w.root = root
    yield w
    w.editor.set_person(None)
    w.current = None
    w.close()
    w.deleteLater()


def test_set_and_remove_from_the_person_page(win, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMenu
    from forest.gui import main_window

    def avatar_action(label, expected):
        shown = []

        class TestAvatarMenu(QMenu):
            def exec(self, _position):
                actions = {action.text(): action for action in self.actions()}
                shown.extend(actions)
                if label in actions:
                    actions[label].trigger()

        monkeypatch.setattr(main_window, "QMenu", TestAvatarMenu)
        QTest.mouseClick(win.editor.avatar, Qt.MouseButton.LeftButton)
        assert shown == expected

    win.show()
    assert win.select("chen-yu")
    note = (win.root / "people" / "chen-yu.md").read_bytes()
    letter = win.editor.avatar.pixmap().toImage()
    win.prompter.queue("image", str(phone_photo(tmp_path)))
    avatar_action("选择图片…", ["选择图片…"])
    stored = win.root / "people" / "avatars" / "chen-yu.jpg"
    assert stored.is_file() and SECRET not in stored.read_bytes()
    assert (win.root / "people" / "chen-yu.md").read_bytes() == note
    assert win.avatars.has("chen-yu")
    assert win.editor.avatar.pixmap().toImage() != letter

    win.prompter.queue("remove_avatar", False)
    avatar_action("移除头像…", ["选择图片…", "移除头像…"])
    assert stored.exists()
    win.prompter.queue("remove_avatar", True)
    avatar_action("移除头像…", ["选择图片…", "移除头像…"])
    assert not stored.exists() and not win.avatars.has("chen-yu")
    assert win.editor.avatar.pixmap().toImage() == letter


def test_unsaved_edits_survive_a_new_picture(win, tmp_path):
    assert win.select("chen-yu")
    win.editor.binding("org").widget.setText("Changed Org")
    win.editor.binding("org").widget.textEdited.emit("Changed Org")
    note = (win.root / "people" / "chen-yu.md").read_bytes()
    win.prompter.queue("image", str(phone_photo(tmp_path)))
    assert win.action_choose_avatar()
    assert win.editor.has_changes()
    assert win.editor.binding("org").widget.text() == "Changed Org"
    assert (win.root / "people" / "chen-yu.md").read_bytes() == note
    assert "unsaved" not in win.prompter.kinds()


def test_cancel_and_bad_pictures_change_nothing(win, tmp_path):
    assert win.select("chen-yu")
    before = sorted(p.name for p in (win.root / "people").iterdir())
    assert not win.action_choose_avatar()                      # picker cancelled
    bad = tmp_path / "notes.txt"
    bad.write_text("hello")
    win.prompter.queue("image", str(bad))
    assert not win.action_choose_avatar()
    assert "info" in win.prompter.kinds()
    win.prompter.queue("image", str(phone_photo(tmp_path)))
    win.prompter.queue("crop", None)                           # crop dialog cancelled
    assert not win.action_choose_avatar()
    assert sorted(p.name for p in (win.root / "people").iterdir()) == before


def test_read_only_people_get_no_picture(win, tmp_path):
    # A symlinked note is skipped by the scan, so mark a loaded note read-only.
    assert win.select("chen-yu")
    win.current.read_only_reason = "symlink"
    win.editor.refresh_avatar()
    assert not win.editor.avatar.toolTip()
    win.prompter.queue("image", str(phone_photo(tmp_path)))
    assert not win.action_choose_avatar()
    assert "choose_image" not in win.prompter.kinds()
    assert not (win.root / "people" / "avatars").exists()


def test_pictures_show_in_the_list_and_reminders(win, tmp_path):
    lib = Library(win.root)
    data = avatars.encode(avatars.render(two_tone(64, 64), QRectF(0, 0, 64, 64)))
    lib.set_avatar("lena-fischer", data)
    win.rescan()
    assert win.avatars.has("lena-fischer") and not win.avatars.has("chen-yu")
    rows = {r.stem: r for r in win.reminders_page.rows}
    assert {"lena-fischer", "chen-yu"} <= set(rows)
    for stem, row in rows.items():
        ref = QtWidgets.QLabel()
        ref.setPixmap(theme.avatar_pixmap(row.person_name, stem, 32, 2.0))
        letter = ref.pixmap().toImage()
        assert (row.avatar.pixmap().toImage() == letter) == (stem != "lena-fischer")


def test_crop_dialog_returns_the_chosen_square(app):
    from forest.gui.dialogs import CropDialog
    dlg = CropDialog(None, two_tone(200, 100))
    dlg.view.set_zoom(2)
    dlg.view.move_by(10_000, 0)
    out = dlg.result_image()
    assert (out.width(), out.height()) == (avatars.SIZE, avatars.SIZE)
    assert out.pixelColor(128, 128).red() > 200
    assert dlg.slider.value() == 200
    dlg.deleteLater()
