"""Encrypted export and import (stage 6).  All people are fictional."""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
import stat
import struct
import tarfile
import unicodedata
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from forest import vaultcrypt as vc  # noqa: E402
from forest.vault import Library  # noqa: E402

PASS = "松树 pine-cone 2027"          # 17 characters, mixed Chinese and Latin
FIXTURES = Path(__file__).parent / "fixtures" / "library"


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    """Cheap Argon2id parameters so the suite stays quick.  One test below
    runs the real defaults."""
    monkeypatch.setattr(vc, "KDF_MEMORY_KIB", 8 * 1024)
    monkeypatch.setattr(vc, "KDF_ITERATIONS", 1)
    monkeypatch.setattr(vc, "KDF_LANES", 1)


def exported_files(root: Path) -> dict[str, bytes]:
    out = {"_template.md": (root / "_template.md").read_bytes()}
    for p in sorted((root / "people").iterdir()):
        out[f"people/{p.name}"] = p.read_bytes()
    return out


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def export(lib_dir: Path, tmp_path: Path, passphrase: str = PASS, **kw) -> vc.ExportResult:
    return vc.export_library(lib_dir, tmp_path / "out" / "lib.forest", passphrase, **kw)


@pytest.fixture
def out_dir(tmp_path):
    d = tmp_path / "out"
    d.mkdir()
    return d


def leftovers(directory: Path) -> list[str]:
    return [p.name for p in directory.iterdir() if p.name.startswith(".forest-")]


# ------------------------------------------------------------- round trip
def test_round_trip_restores_template_and_people(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    assert r.people == 4 and r.files == 5 and r.skipped == []
    assert r.path.read_bytes().startswith(vc.MAGIC)
    got = vc.import_library(r.path, tmp_path / "restored", PASS)
    assert got.people == 4 and got.files == 5
    assert tree(got.root) == exported_files(lib_dir)
    assert leftovers(tmp_path) == []


def test_imported_library_opens_and_has_the_same_people(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    root = vc.import_library(r.path, tmp_path / "restored", PASS).root
    before = sorted(p.name for p in Library(lib_dir).scan().people)
    after = Library(root).scan()
    assert after.errors == []
    assert sorted(p.name for p in after.people) == before


def test_imported_files_are_private_and_keep_mtime(lib_dir, tmp_path, out_dir):
    mtime = 1_800_000_000
    os.utime(lib_dir / "people" / "chen-yu.md", (mtime, mtime))
    r = export(lib_dir, tmp_path)
    root = vc.import_library(r.path, tmp_path / "restored", PASS).root
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "people").stat().st_mode) == 0o700
    for p in root.rglob("*.md"):
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert int((root / "people" / "chen-yu.md").stat().st_mtime) == mtime


def test_export_file_is_private(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    assert stat.S_IMODE(r.path.stat().st_mode) == 0o600
    assert leftovers(out_dir) == []


def test_real_default_parameters(lib_dir, tmp_path, out_dir, monkeypatch):
    monkeypatch.undo()                        # back to 256 MiB, 3 passes, 4 lanes
    assert vc.KDF_MEMORY_KIB == 256 * 1024
    r = export(lib_dir, tmp_path, verify=False)
    blob = r.path.read_bytes()
    (n,) = struct.unpack(">I", blob[8:12])
    kdf = json.loads(blob[12:12 + n])["kdf"]
    assert (kdf["name"], kdf["memory_kib"], kdf["iterations"], kdf["lanes"]) == \
        ("argon2id", 262144, 3, 4)
    assert len(vc.inspect(r.path, PASS)) == 5


def test_argon2id_is_available():
    assert vc.argon2id_available()


# ------------------------------------------------------------- what is in it
def test_ai_and_tools_are_left_out(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    names = vc.inspect(r.path, PASS)
    assert sorted(names) == sorted(exported_files(lib_dir))
    assert not any(n.startswith(("ai/", "tools/")) for n in names)
    plain = gzip.decompress(vc.decrypt(r.path.read_bytes(), PASS))
    assert (lib_dir / "ai" / "llama.key").read_bytes().strip() not in plain
    assert b"tools/" not in plain and b"llama.key" not in plain


def test_hidden_files_and_symlinks_are_skipped_and_reported(lib_dir, tmp_path, out_dir):
    people = lib_dir / "people"
    (people / ".alex-morgan.md.swp").write_bytes(b"swap")
    (people / ".forest-abc.tmp").write_bytes(b"half written")
    (people / "link.md").symlink_to(people / "chen-yu.md")
    (people / "archive").mkdir()
    (people / "archive" / "old-friend.md").write_text("---\nname: Old Friend\n---\n", encoding="utf-8")
    r = export(lib_dir, tmp_path)
    names = vc.inspect(r.path, PASS)
    assert "people/archive/old-friend.md" in names
    assert not any("swp" in n or "forest-abc" in n or n.endswith("link.md") for n in names)
    assert sorted(r.skipped) == ["people/.alex-morgan.md.swp", "people/link.md"]


def test_header_holds_no_names_and_every_export_differs(lib_dir, tmp_path, out_dir):
    a = export(lib_dir, tmp_path).path.read_bytes()
    b = vc.export_library(lib_dir, out_dir / "again", PASS).path.read_bytes()
    assert a != b                              # fresh salt and nonce each time
    (n,) = struct.unpack(">I", a[8:12])
    header = json.loads(a[12:12 + n])
    assert sorted(header) == ["cipher", "kdf", "version"]
    for needle in (b"alex", b"morgan", b"people", "王晓".encode()):
        assert needle not in a


def test_export_requires_a_library(tmp_path, out_dir):
    with pytest.raises(vc.VaultError):
        vc.export_library(tmp_path, out_dir / "x.forest", PASS)


# ------------------------------------------------------------- passphrase
def test_short_passphrase_is_refused_before_anything_is_written(lib_dir, tmp_path, out_dir):
    with pytest.raises(vc.PassphraseTooShort):
        export(lib_dir, tmp_path, passphrase="elevenchars")
    assert list(out_dir.iterdir()) == []
    with pytest.raises(vc.PassphraseTooShort):
        vc.encrypt(b"x", "short")


def test_twelve_chinese_characters_are_enough(lib_dir, tmp_path, out_dir):
    pw = "山间清泉松下明月竹影梅香"
    assert len(pw) == 12
    r = export(lib_dir, tmp_path, passphrase=pw)
    assert len(vc.inspect(r.path, pw)) == 5


def test_composed_and_decomposed_passphrases_are_the_same_key():
    nfc = "Café pour Léna 2027"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd
    assert vc.decrypt(vc.encrypt(b"hello", nfc), nfd) == b"hello"


def test_wrong_passphrase_is_rejected_and_writes_nothing(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    with pytest.raises(vc.WrongPassphraseOrDamaged):
        vc.import_library(r.path, tmp_path / "restored", PASS + "x")
    assert not (tmp_path / "restored").exists()
    assert leftovers(tmp_path) == []


# --------------------------------------------------------------- tampering
@pytest.mark.parametrize("where", ["ciphertext", "tag", "salt", "nonce", "kdf-param", "truncate"])
def test_tampered_file_is_rejected(lib_dir, tmp_path, out_dir, where):
    r = export(lib_dir, tmp_path)
    blob = bytearray(r.path.read_bytes())
    (n,) = struct.unpack(">I", blob[8:12])
    header = json.loads(blob[12:12 + n])
    if where == "ciphertext":
        blob[12 + n + 5] ^= 0x01
    elif where == "tag":
        blob[-1] ^= 0x80
    elif where in ("salt", "nonce", "kdf-param"):
        if where == "salt":
            raw = bytearray(base64.b64decode(header["kdf"]["salt"]))
            raw[0] ^= 1
            header["kdf"]["salt"] = base64.b64encode(raw).decode()
        elif where == "nonce":
            raw = bytearray(base64.b64decode(header["cipher"]["nonce"]))
            raw[0] ^= 1
            header["cipher"]["nonce"] = base64.b64encode(raw).decode()
        else:
            header["kdf"]["iterations"] += 1
        hb = json.dumps(header, separators=(",", ":"), sort_keys=True).encode()
        blob = bytearray(vc.MAGIC + struct.pack(">I", len(hb)) + hb + bytes(blob[12 + n:]))
    else:
        blob = blob[:-100]
    r.path.write_bytes(bytes(blob))
    with pytest.raises(vc.WrongPassphraseOrDamaged):
        vc.import_library(r.path, tmp_path / "restored", PASS)
    assert not (tmp_path / "restored").exists()
    assert leftovers(tmp_path) == []


def test_other_files_are_not_exports(tmp_path):
    f = tmp_path / "notes.forest"
    f.write_bytes(b"---\nname: Alex Morgan\n---\n")
    with pytest.raises(vc.NotAnExport):
        vc.import_library(f, tmp_path / "restored", PASS)
    with pytest.raises(vc.NotAnExport):
        vc.decrypt(b"", PASS)


def test_header_cannot_demand_huge_memory(tmp_path):
    header = {"version": 1, "cipher": {"name": "aes-256-gcm", "nonce": base64.b64encode(b"n" * 12).decode()},
              "kdf": {"name": "argon2id", "memory_kib": 64 * 1024 * 1024, "iterations": 3, "lanes": 4,
                      "salt": base64.b64encode(b"s" * 16).decode()}}
    hb = json.dumps(header).encode()
    blob = vc.MAGIC + struct.pack(">I", len(hb)) + hb + b"\0" * 64
    with pytest.raises(vc.UnsupportedExport):
        vc.decrypt(blob, PASS)
    header["version"] = 2
    hb = json.dumps(header).encode()
    with pytest.raises(vc.UnsupportedExport):
        vc.decrypt(vc.MAGIC + struct.pack(">I", len(hb)) + hb + b"\0" * 64, PASS)


# ------------------------------------------------------ hostile archives
def craft(entries) -> bytes:
    """A tar.gz with arbitrary entries: (name, kind, data)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, kind, data in entries:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = data
                tar.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = data
                tar.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tar.addfile(info)
    return gzip.compress(raw.getvalue())


GOOD = ("people/chen-yu.md", "file", b"---\nname: Chen Yu\n---\n")


@pytest.mark.parametrize("bad", [
    ("../escape.md", "file", b"x"),
    ("/etc/forest-evil", "file", b"x"),
    ("people/../../escape.md", "file", b"x"),
    ("ai/llama.key", "file", b"secret"),
    ("tools/run.sh", "file", b"#!/bin/sh"),
    ("people/link.md", "symlink", "/home"),
    ("people/hard.md", "hardlink", "people/chen-yu.md"),
    ("people/pipe", "fifo", None),
    ("people/chen-yu.md", "file", b"second copy"),
])
def test_unexpected_archive_entries_are_refused(tmp_path, bad):
    f = tmp_path / "crafted.forest"
    f.write_bytes(vc.encrypt(craft([GOOD, bad]), PASS))
    with pytest.raises(vc.UnsafeArchive):
        vc.import_library(f, tmp_path / "restored", PASS)
    assert not (tmp_path / "restored").exists()
    assert not (tmp_path / "escape.md").exists()
    assert leftovers(tmp_path) == []


def test_plaintext_that_is_not_an_archive_is_refused(tmp_path):
    f = tmp_path / "crafted.forest"
    f.write_bytes(vc.encrypt(b"not gzip at all", PASS))
    with pytest.raises(vc.UnsafeArchive):
        vc.import_library(f, tmp_path / "restored", PASS)


# ------------------------------------------------------- never overwrite
def test_import_refuses_a_folder_that_is_not_empty(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    before = tree(lib_dir)
    with pytest.raises(vc.DestinationNotEmpty):
        vc.import_library(r.path, lib_dir, PASS)
    assert tree(lib_dir) == before
    assert leftovers(tmp_path) == []


def test_import_refuses_a_file_and_a_missing_parent(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    (tmp_path / "a-file").write_text("keep me")
    with pytest.raises(vc.DestinationNotEmpty):
        vc.import_library(r.path, tmp_path / "a-file", PASS)
    assert (tmp_path / "a-file").read_text() == "keep me"
    with pytest.raises(vc.VaultError):
        vc.import_library(r.path, tmp_path / "no" / "such" / "place", PASS)


def test_import_into_an_empty_folder_is_fine(lib_dir, tmp_path, out_dir):
    r = export(lib_dir, tmp_path)
    (tmp_path / "empty").mkdir()
    got = vc.import_library(r.path, tmp_path / "empty", PASS)
    assert tree(got.root) == exported_files(lib_dir)


def test_import_never_replaces_a_folder_filled_meanwhile(lib_dir, tmp_path, out_dir, monkeypatch):
    """The check passes, then something lands in the folder before the rename."""
    r = export(lib_dir, tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    real_rename = os.rename

    def sneaky(src, dst):
        (dest / "arrived.md").write_text("mine")
        return real_rename(src, dst)

    monkeypatch.setattr(vc.os, "rename", sneaky)
    with pytest.raises(vc.DestinationNotEmpty):
        vc.import_library(r.path, dest, PASS)
    assert [p.name for p in dest.iterdir()] == ["arrived.md"]
    assert leftovers(tmp_path) == []


def test_export_does_not_overwrite_unless_asked(lib_dir, tmp_path, out_dir):
    target = out_dir / "lib.forest"
    target.write_bytes(b"older export")
    with pytest.raises(FileExistsError):
        export(lib_dir, tmp_path)
    assert target.read_bytes() == b"older export"
    assert leftovers(out_dir) == []
    export(lib_dir, tmp_path, overwrite=True)
    assert target.read_bytes().startswith(vc.MAGIC)


def test_export_adds_the_suffix_and_refuses_people_dir(lib_dir, tmp_path, out_dir):
    r = vc.export_library(lib_dir, out_dir / "backup", PASS)
    assert r.path.name == "backup.forest"
    with pytest.raises(vc.VaultError):
        vc.export_library(lib_dir, lib_dir / "people" / "x.forest", PASS)
    assert not (lib_dir / "people" / "x.forest").exists()


def test_exporting_does_not_change_the_library(lib_dir, tmp_path, out_dir):
    before = tree(lib_dir)
    export(lib_dir, tmp_path)
    assert tree(lib_dir) == before


# ---------------------------------------------------------------------- CLI
def answers(monkeypatch, *values):
    q = list(values)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": q.pop(0))


def test_cli_export_check_import(lib_dir, tmp_path, out_dir, monkeypatch, capsys):
    out = out_dir / "cli.forest"
    answers(monkeypatch, PASS, PASS)
    assert vc.main(["export", str(lib_dir), str(out)]) == 0
    assert "4 人" in capsys.readouterr().out
    answers(monkeypatch, PASS)
    assert vc.main(["check", str(out)]) == 0
    assert "密码正确" in capsys.readouterr().out
    answers(monkeypatch, "wrong passphrase!")
    assert vc.main(["import", str(out), str(tmp_path / "restored")]) == 1
    assert not (tmp_path / "restored").exists()
    answers(monkeypatch, PASS)
    assert vc.main(["import", str(out), str(tmp_path / "restored")]) == 0
    assert tree(tmp_path / "restored") == exported_files(lib_dir)


def test_cli_refuses_short_or_mismatched_passphrase(lib_dir, tmp_path, out_dir, monkeypatch):
    answers(monkeypatch, "too short")
    assert vc.main(["export", str(lib_dir), str(out_dir / "a.forest")]) == 2
    answers(monkeypatch, PASS, PASS + "!")
    assert vc.main(["export", str(lib_dir), str(out_dir / "a.forest")]) == 2
    assert list(out_dir.iterdir()) == []


def test_any_single_byte_change_is_rejected(lib_dir, tmp_path, out_dir):
    """Flip one byte at many offsets, header included: never a silent success."""
    blob = export(lib_dir, tmp_path).path.read_bytes()
    for offset in range(8, len(blob), max(1, len(blob) // 40)):
        bad = bytearray(blob)
        bad[offset] ^= 0x01
        with pytest.raises((vc.WrongPassphraseOrDamaged, vc.UnsupportedExport)):
            vc.decrypt(bytes(bad), PASS)


def test_import_rejects_unrepresentable_timestamp(lib_dir, tmp_path, out_dir, monkeypatch):
    archive = export(lib_dir, tmp_path)
    def overflow(*args, **kwargs):
        raise OverflowError()
    monkeypatch.setattr(vc.os, "utime", overflow)
    with pytest.raises(vc.UnsafeArchive):
        vc.import_library(archive.path, tmp_path / "restored", PASS)
    assert not (tmp_path / "restored").exists()
    assert not leftovers(tmp_path)


def test_email_phone_and_extra_fields_survive_export(lib_dir, tmp_path, out_dir):
    path = lib_dir / "people" / "chen-yu.md"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "role: 经理\n", "role: 经理\nemail: [chen.yu@example.cn, cy@example.org]\n"
        "phone: +86 138-0013-8000\nhometown: 漳州\n"), encoding="utf-8")
    r = export(lib_dir, tmp_path)
    got = vc.import_library(r.path, tmp_path / "restored", PASS)
    assert tree(got.root) == exported_files(lib_dir)
    p = next(p for p in Library(got.root).scan().people if p.stem == "chen-yu")
    assert p.emails == ["chen.yu@example.cn", "cy@example.org"]
    assert p.phones == ["+86 138-0013-8000"] and p.field("hometown") == "漳州"


def test_failed_readback_never_publishes(lib_dir, tmp_path, out_dir, monkeypatch):
    target = out_dir / "lib.forest"

    def fail(path, password):
        assert Path(path).parent == out_dir and not target.exists()
        raise vc.UnsafeArchive("verification failed")

    monkeypatch.setattr(vc, "inspect", fail)
    with pytest.raises(vc.UnsafeArchive):
        export(lib_dir, tmp_path)
    assert not target.exists() and not leftovers(out_dir)


def test_new_export_does_not_replace_concurrent_file(lib_dir, tmp_path, out_dir, monkeypatch):
    target = out_dir / "lib.forest"
    inspect = vc.inspect

    def concurrent(path, password):
        result = inspect(path, password)
        target.write_bytes(b"other")
        return result

    monkeypatch.setattr(vc, "inspect", concurrent)
    with pytest.raises(FileExistsError):
        export(lib_dir, tmp_path)
    assert target.read_bytes() == b"other" and not leftovers(out_dir)
