from pathlib import Path

import pytest

from forest import vaultcrypt as vc, uninstall
from forest.vault import Library, trash, encrypted
from forest.vault.encrypted import PrivateLibrary

PASS = "A unique long test password"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(encrypted, "_derive", lambda p, s: vc._derive_key(p, s, 8192, 1, 1))
    monkeypatch.setattr(vc, "KDF_MEMORY_KIB", 8192)


@pytest.fixture(params=["standard", "private"])
def library(request, tmp_path, lib_dir):
    if request.param == "standard":
        return Library(lib_dir)
    return PrivateLibrary.create(tmp_path / "sealed", PASS, Library(lib_dir))


def test_recover_conflict(library):
    p = library.create_person("sample", "Secret Person")
    data = library.read_note(p.path)
    item = library.trash(p)
    assert not library.exists(p.path)
    assert library.trashed() == [item]
    library.remove_entry(item, restore=True)
    assert library.read_note(p.path) == data
    item = library.trash(p)
    library.create_person("sample", "Another")
    with pytest.raises(FileExistsError):
        library.remove_entry(item, restore=True)
    assert library.load(p.path).name == "Another"
    assert library.trashed() == [item]
    library.remove_entry(item, restore=False)
    assert not library.trashed()


def test_retention(library):
    assert library.retention() == 30
    item = library.trash(library.scan().people[0])
    for days in (0, 90, 30, 7):
        library.set_retention(days)
        trash.expire(library, item.deleted + (days * 86400 - 1 if days else 10**9))
        assert library.trashed() == [item]
    trash.expire(library, item.deleted + 7 * 86400)
    assert not library.trashed()


def test_dirty_refused(library):
    p = library.scan().people[0]
    p.set_body("unsaved")
    with pytest.raises(OSError):
        library.trash(p)
    assert library.exists(p.path)


def test_refuse_link(lib_dir, tmp_path):
    lib = Library(lib_dir)
    (lib_dir / trash.BIN).symlink_to(tmp_path)
    p = lib.scan().people[0]
    with pytest.raises(OSError):
        lib.trash(p)
    assert p.path.exists()


def test_changed_trash_kept(lib_dir):
    lib = Library(lib_dir)
    item = lib.trash(lib.scan().people[0])
    (lib_dir / item.path).write_bytes(b"changed externally")
    with pytest.raises(OSError):
        trash.expire(lib, item.deleted + 31 * 86400)
    assert len(lib.trashed()) == 1


def test_private_round_trip(tmp_path, lib_dir):
    (lib_dir / "people" / "photo.png").write_bytes(b"private image data")
    dest = tmp_path / "private"
    lib = PrivateLibrary.create(dest, PASS, Library(lib_dir))
    assert uninstall._contains_notes(dest)
    assert len(lib.scan().people) == 4
    p = lib.create_person("secret", "Secret Person")
    p.set_body("private body")
    assert lib.save(p)
    before = {p: p.read_bytes() for p in dest.glob("*.enc")}
    lib.change_password(PASS, PASS + "2")
    assert before == {p: p.read_bytes() for p in dest.glob("*.enc")}
    lib.lock()
    assert not lib.is_library()
    with pytest.raises(OSError):
        lib.read_note(p.path)
    with pytest.raises(OSError):
        PrivateLibrary.unlock(dest, PASS)
    lib.resume(PASS + "2")
    assert lib.load(p.path).body == "private body"
    item = lib.trash(p)
    for path in dest.iterdir():
        assert path.suffix in (".enc", ".meta")
        assert all(x not in path.read_bytes() for x in
                   (b"Secret Person", b"secret.md", b"private body", b"private image data"))
    lib = PrivateLibrary.unlock(dest, PASS + "2")
    assert lib.trashed() == [item]
    out = tmp_path / "plain"
    lib.export_plain(out)
    result = vc.export_private(lib, tmp_path / "backup.forest", PASS)
    vc.import_library(result.path, tmp_path / "restored", PASS)
    for root in [out, tmp_path / "restored"]:
        assert not (root / "people/secret.md").exists()
        for f in lib_dir.rglob("*"):
            if f.is_file() and (f.name == "_template.md" or "people" in f.parts):
                assert (root / f.relative_to(lib_dir)).read_bytes() == f.read_bytes()


def test_concurrent_writers_and_authentication(tmp_path):
    lib = PrivateLibrary.create(tmp_path, PASS)
    stale = PrivateLibrary.unlock(tmp_path, PASS)
    p = lib.create_person("sample", "First")
    with pytest.raises(OSError):
        stale.create_person("other", "Second")
    lib = PrivateLibrary.unlock(tmp_path, PASS)
    assert lib.load(p.path).name == "First"
    oid = lib._files["people/sample.md"]
    (tmp_path / (oid + ".enc")).write_bytes(b"broken")
    with pytest.raises(OSError):
        lib.read_note(p.path)
    meta = tmp_path / "vault.meta"
    meta.write_bytes(meta.read_bytes()[:-1])
    with pytest.raises(OSError):
        PrivateLibrary.unlock(tmp_path, PASS)


def test_commit_failure_never_loses_last_version(tmp_path, monkeypatch):
    lib = PrivateLibrary.create(tmp_path, PASS)
    p = lib.create_person("sample", "First")
    p.set_body("new body")
    def fail(*args):
        raise OSError("full")
    monkeypatch.setattr(encrypted, "atomic_replace", fail)
    with pytest.raises(OSError):
        lib.save(p)
    assert PrivateLibrary.unlock(tmp_path, PASS).load(p.path).body != "new body"


def test_atomic_move_failure_preserves_original(lib_dir, monkeypatch):
    lib = Library(lib_dir)
    p = lib.scan().people[0]
    before = p.path.read_bytes()

    def unsupported(*args):
        raise OSError("rename not supported")

    monkeypatch.setattr(trash, "_move", unsupported)
    with pytest.raises(OSError):
        lib.trash(p)
    assert p.path.read_bytes() == before
    assert not lib.trashed()


def test_private_refuses_links_and_nonempty_destination(lib_dir, tmp_path):
    dest = tmp_path / "sealed"
    dest.mkdir()
    sentinel = dest / "keep"
    sentinel.write_bytes(b"keep")
    with pytest.raises(vc.DestinationNotEmpty):
        PrivateLibrary.create(dest, PASS)
    assert sentinel.read_bytes() == b"keep"
    (lib_dir / "people" / "link").symlink_to(sentinel)
    with pytest.raises(OSError):
        PrivateLibrary.create(tmp_path / "another", PASS, Library(lib_dir))


def test_locked_and_stale_export_refused(tmp_path):
    lib = PrivateLibrary.create(tmp_path / "new", PASS)
    other = PrivateLibrary.unlock(lib.root, PASS)
    lib.lock()
    with pytest.raises(OSError):
        lib.export_plain(tmp_path / "out")
    other.create_person("second", "Other window")
    lib.resume(PASS)
    with pytest.raises(OSError):
        lib.active_files()
    with pytest.raises(OSError):
        lib.set_retention(0)


def test_reference_survives(library):
    a, b = library.scan().people[:2]
    b.set_body(f"[[{a.stem}]]")
    library.save(b)
    item = library.trash(a)
    assert library.load(b.path).body == f"[[{a.stem}]]"
    library.remove_entry(item, restore=True)
    assert library.load(a.path).stem == a.stem
