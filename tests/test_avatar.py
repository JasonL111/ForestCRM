"""Avatars in the library: where they live, links, trash, encryption, export.

No Qt here: the pictures are stand-in bytes that start like a JPEG.  How a
real photo becomes a clean picture is tested in test_avatar_gui.py.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from forest import vaultcrypt as vc
from forest.vault import Library, avatar, encrypted
from forest.vault.encrypted import PrivateLibrary

PASS = "A unique long test password"
PIC = b"\xff\xd8\xff\xe0" + b"forest-test-picture-" * 50 + b"\xff\xd9"
PIC2 = b"\xff\xd8\xff\xe0" + b"another-picture-" * 40 + b"\xff\xd9"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(encrypted, "_derive", lambda p, s: vc._derive_key(p, s, 8192, 1, 1))
    monkeypatch.setattr(vc, "KDF_MEMORY_KIB", 8192)
    monkeypatch.setattr(vc, "KDF_ITERATIONS", 1)
    monkeypatch.setattr(vc, "KDF_LANES", 1)


@pytest.fixture(params=["standard", "private"])
def library(request, tmp_path, lib_dir):
    if request.param == "standard":
        return Library(lib_dir)
    return PrivateLibrary.create(tmp_path / "sealed", PASS, Library(lib_dir))


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# ----------------------------------------------------------- both kinds
def test_set_read_replace_remove(library):
    assert library.read_avatar("chen-yu") is None
    note = library.read_note(library.people_dir / "chen-yu.md")
    library.set_avatar("chen-yu", PIC)
    assert library.read_avatar("chen-yu") == PIC
    library.set_avatar("chen-yu", PIC2)
    assert library.read_avatar("chen-yu") == PIC2
    assert library.read_note(library.people_dir / "chen-yu.md") == note   # the note is never touched
    assert library.remove_avatar("chen-yu") is True
    assert library.read_avatar("chen-yu") is None
    assert library.remove_avatar("chen-yu") is False


def test_pictures_are_not_people(library):
    before = sorted(p.stem for p in library.scan().people)
    library.set_avatar("chen-yu", PIC)
    after = library.scan()
    assert sorted(p.stem for p in after.people) == before
    assert not after.errors


def test_only_for_an_existing_note_and_only_forest_jpegs(library):
    with pytest.raises(OSError):
        library.set_avatar("nobody-here", PIC)
    with pytest.raises(ValueError):
        library.set_avatar("chen-yu", b"\x89PNG\r\n\x1a\n" + b"x" * 100)
    with pytest.raises(ValueError):
        library.set_avatar("chen-yu", avatar.JPEG_MAGIC + b"x" * avatar.MAX_AVATAR_BYTES)
    assert library.read_avatar("chen-yu") is None


@pytest.mark.parametrize("stem", ["", ".hidden", "../chen-yu", "a/b", "a\\b", "x\0y", "a" * 300])
def test_unsafe_names_are_refused(library, stem):
    with pytest.raises(ValueError):
        library.set_avatar(stem, PIC)
    with pytest.raises(ValueError):
        library.read_avatar(stem)
    with pytest.raises(ValueError):
        library.remove_avatar(stem)


def test_trash_keeps_the_picture_until_the_note_is_gone_for_good(library):
    p = library.load(library.people_dir / "chen-yu.md")
    library.set_avatar("chen-yu", PIC)
    item = library.trash(p)
    assert library.read_avatar("chen-yu") == PIC          # waiting in the trash with its note
    library.remove_entry(item, restore=True)
    assert library.read_avatar("chen-yu") == PIC
    item = library.trash(library.load(p.path))
    library.remove_entry(item, restore=False)
    assert library.read_avatar("chen-yu") is None          # deleted for good: no orphan left


def test_permanent_delete_keeps_a_newer_persons_picture(library):
    p = library.load(library.people_dir / "chen-yu.md")
    item = library.trash(p)
    library.create_person("chen-yu", "Someone New")
    library.set_avatar("chen-yu", PIC2)
    library.remove_entry(item, restore=False)
    assert library.read_avatar("chen-yu") == PIC2


def test_permanent_delete_keeps_the_picture_of_another_trashed_copy(library):
    p = library.load(library.people_dir / "chen-yu.md")
    library.set_avatar("chen-yu", PIC)
    first = library.trash(p)
    library.create_person("chen-yu", "Second")
    second = library.trash(library.load(p.path))
    library.remove_entry(first, restore=False)
    assert library.read_avatar("chen-yu") == PIC
    library.remove_entry(second, restore=False)
    assert library.read_avatar("chen-yu") is None


# ------------------------------------------------------------ standard
def test_file_layout_and_mode(lib_dir):
    lib = Library(lib_dir)
    lib.set_avatar("chen-yu", PIC)
    pics = lib_dir / "people" / "avatars"
    assert sorted(os.listdir(pics)) == ["chen-yu.jpg"]
    assert stat.S_IMODE((pics / "chen-yu.jpg").stat().st_mode) == 0o600
    assert stat.S_IMODE(pics.stat().st_mode) == 0o700


def test_links_are_never_followed(lib_dir, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "chen-yu.jpg").write_bytes(PIC)
    pics = lib_dir / "people" / "avatars"
    pics.symlink_to(outside)
    lib = Library(lib_dir)
    with pytest.raises(OSError):
        lib.read_avatar("chen-yu")
    with pytest.raises(OSError):
        lib.set_avatar("chen-yu", PIC2)
    with pytest.raises(OSError):
        lib.remove_avatar("chen-yu")
    assert (outside / "chen-yu.jpg").read_bytes() == PIC
    pics.unlink()

    pics.mkdir()
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(PIC)
    (pics / "chen-yu.jpg").symlink_to(secret)
    with pytest.raises(OSError):
        lib.read_avatar("chen-yu")                        # a linked picture is not read
    lib.set_avatar("chen-yu", PIC2)                       # replaces the link itself
    assert not (pics / "chen-yu.jpg").is_symlink()
    assert secret.read_bytes() == PIC
    assert lib.read_avatar("chen-yu") == PIC2


def test_oversized_or_special_files_are_not_read(lib_dir):
    pics = lib_dir / "people" / "avatars"
    pics.mkdir()
    (pics / "chen-yu.jpg").write_bytes(avatar.JPEG_MAGIC + b"x" * avatar.MAX_AVATAR_BYTES)
    os.mkfifo(pics / "lena-fischer.jpg")
    lib = Library(lib_dir)
    with pytest.raises(OSError):
        lib.read_avatar("chen-yu")
    with pytest.raises(OSError):
        lib.read_avatar("lena-fischer")


def test_failed_write_leaves_no_temporary_file(lib_dir, monkeypatch):
    lib = Library(lib_dir)
    lib.set_avatar("chen-yu", PIC)

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        lib.set_avatar("chen-yu", PIC2)
    assert sorted(os.listdir(lib_dir / "people" / "avatars")) == ["chen-yu.jpg"]
    assert lib.read_avatar("chen-yu") == PIC


def test_export_and_import_carry_pictures(lib_dir, tmp_path):
    Library(lib_dir).set_avatar("chen-yu", PIC)
    out = tmp_path / "copy.forest"
    result = vc.export_library(lib_dir, out, PASS)
    assert "people/avatars/chen-yu.jpg" in vc.inspect(out, PASS)
    assert PIC not in out.read_bytes()
    assert result.people == 4                                # a picture is not a person
    vc.import_library(out, tmp_path / "back", PASS)
    assert Library(tmp_path / "back").read_avatar("chen-yu") == PIC


# ------------------------------------------------------------- private
def test_private_library_keeps_pictures_encrypted(lib_dir, tmp_path):
    Library(lib_dir).set_avatar("chen-yu", PIC)
    lib = PrivateLibrary.create(tmp_path / "sealed", PASS, Library(lib_dir))
    assert lib.read_avatar("chen-yu") == PIC                 # converted along with the notes
    lib.set_avatar("wang-xiao", PIC2)
    on_disk = b"".join(snapshot(tmp_path / "sealed").values())
    assert b"forest-test-picture" not in on_disk and b"another-picture" not in on_disk
    assert not (tmp_path / "sealed" / "people").exists()     # no plain folders at all

    again = PrivateLibrary.unlock(tmp_path / "sealed", PASS)
    assert again.read_avatar("wang-xiao") == PIC2
    files_before = set(os.listdir(tmp_path / "sealed"))
    again.remove_avatar("wang-xiao")
    assert len(set(os.listdir(tmp_path / "sealed")) - files_before) == 0
    assert len(files_before - set(os.listdir(tmp_path / "sealed"))) == 1   # its object is gone
    again.lock()
    assert again.read_avatar("chen-yu") is None
    with pytest.raises(OSError):
        again.set_avatar("chen-yu", PIC2)


def test_private_exports_carry_pictures(lib_dir, tmp_path):
    lib = PrivateLibrary.create(tmp_path / "sealed", PASS, Library(lib_dir))
    lib.set_avatar("chen-yu", PIC)
    out = tmp_path / "copy.forest"
    vc.export_private(lib, out, PASS)
    assert "people/avatars/chen-yu.jpg" in vc.inspect(out, PASS)
    lib.export_plain(tmp_path / "plain")
    assert Library(tmp_path / "plain").read_avatar("chen-yu") == PIC
