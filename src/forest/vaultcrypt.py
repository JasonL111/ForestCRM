"""Encrypted export and import of a library (design notes section 9, decision 10).

Daily use stays plain Markdown on the LUKS disk.  This module is only for
carrying a copy around, for example on a USB stick.

What goes in: ``_template.md`` and the regular files under ``people/``.
``ai/`` (it holds an old key) and ``tools/`` stay out, and so do hidden
files (editor swap files, forest's own temporary files) and symlinks.

File format::

    offset  content
    0       magic b"RMVAULT1" (8 bytes)
    8       header length N (4 bytes, big endian)
    12      header: UTF-8 JSON with the format version, the KDF name and
            parameters with a 16-byte salt, and the cipher name with a
            12-byte nonce (both base64).  No file names, no counts.
    12+N    AES-256-GCM ciphertext with its 16-byte tag; associated data is
            bytes 0 .. 12+N, so the header cannot be changed either.

The plaintext is a gzip-compressed tar.  The key comes from the passphrase
(Unicode NFC, UTF-8) through Argon2id.  Both come from ``cryptography``;
nothing here is home-made crypto.

Importing never touches an existing library: it unpacks into a hidden
staging directory next to the target and renames it into place only if the
target does not exist or is an empty directory.  Every tar member is checked
before anything is written: only ``_template.md`` and ``people/...``, only
regular files and directories, no absolute paths, no ``..``, no duplicates.

Errors carry no note content.  A wrong passphrase and a damaged or altered
file look the same to AES-GCM, so they are one error.
"""

from __future__ import annotations

import base64
import errno
import gzip
import io
import json
import os
import shutil
import stat
import struct
import tarfile
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from .i18n import tr, use_saved_setting
from .vault.trash import directory, rename_new

MAGIC = b"RMVAULT1"
VERSION = 1
SUFFIX = ".forest"
MIN_PASSPHRASE = 12

# Argon2id as measured in the design notes: about a third of a second on a
# desktop CPU.  memory_cost is in KiB.
KDF_MEMORY_KIB = 256 * 1024
KDF_ITERATIONS = 3
KDF_LANES = 4
SALT_LEN = 16
NONCE_LEN = 12
KEY_LEN = 32
TAG_LEN = 16

# Bounds for parameters read from a file, so a crafted header cannot make the
# import use gigabytes of memory or run for minutes.
MAX_KDF_MEMORY_KIB = KDF_MEMORY_KIB * 2
MAX_KDF_ITERATIONS = KDF_ITERATIONS * 2
MAX_KDF_LANES = KDF_LANES * 2
MAX_HEADER = 4096

# Libraries are a few MB.  These only stop absurd inputs.
MAX_FILE = 512 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_MEMBERS = 100_000

PEOPLE = "people"
TEMPLATE = "_template.md"
TMP_PREFIX = ".forest-"


class VaultError(Exception):
    """Base class.  Messages never contain note content."""


class PassphraseTooShort(VaultError, ValueError):
    pass


class NotAnExport(VaultError):
    """The file does not start with the forest export magic."""


class UnsupportedExport(VaultError):
    """A newer format version or parameters outside the allowed bounds."""


class WrongPassphraseOrDamaged(VaultError):
    """Decryption failed: wrong passphrase, or the file was altered or damaged."""


class UnsafeArchive(VaultError):
    """The decrypted archive holds something an export never contains."""


class DestinationNotEmpty(VaultError):
    pass


class KdfUnavailable(VaultError):
    """This build of cryptography / OpenSSL has no Argon2id."""


@dataclass
class ExportResult:
    path: Path
    people: int
    files: int
    size: int
    skipped: list[str] = field(default_factory=list)  # relative paths left out


@dataclass
class ImportResult:
    root: Path
    people: int
    files: int


# ------------------------------------------------------------------ crypto
def argon2id_available() -> bool:
    try:
        _derive_key("x" * MIN_PASSPHRASE, b"\0" * SALT_LEN, 64, 1, 1)
    except KdfUnavailable:
        return False
    return True


def _passphrase_bytes(passphrase: str) -> bytes:
    if len(passphrase) < MIN_PASSPHRASE:
        raise PassphraseTooShort(f"passphrase must be at least {MIN_PASSPHRASE} characters")
    # The same Chinese passphrase typed with another input method may arrive
    # composed or decomposed; NFC makes them the same key.
    return unicodedata.normalize("NFC", passphrase).encode("utf-8")


def _derive_key(passphrase: str, salt: bytes, memory_kib: int, iterations: int, lanes: int) -> bytes:
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    except ImportError as e:
        raise KdfUnavailable("cryptography is missing or has no Argon2id") from e
    secret = _passphrase_bytes(passphrase)
    try:
        kdf = Argon2id(salt=salt, length=KEY_LEN, iterations=iterations, lanes=lanes,
                       memory_cost=memory_kib)
        return kdf.derive(secret)
    except UnsupportedAlgorithm as e:
        raise KdfUnavailable("OpenSSL has no Argon2id") from e


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: object, length: int) -> bytes:
    if not isinstance(text, str):
        raise WrongPassphraseOrDamaged("header is damaged")
    try:
        data = base64.b64decode(text.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        raise WrongPassphraseOrDamaged("header is damaged") from None
    if len(data) != length:
        raise WrongPassphraseOrDamaged("header is damaged")
    return data


def encrypt(plaintext: bytes, passphrase: str, *, memory_kib: int | None = None,
            iterations: int | None = None, lanes: int | None = None) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    memory_kib = memory_kib or KDF_MEMORY_KIB
    iterations = iterations or KDF_ITERATIONS
    lanes = lanes or KDF_LANES
    _passphrase_bytes(passphrase)          # refuse short passphrases before the slow KDF
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    header = {
        "version": VERSION,
        "kdf": {"name": "argon2id", "memory_kib": memory_kib, "iterations": iterations,
                "lanes": lanes, "salt": _b64(salt)},
        "cipher": {"name": "aes-256-gcm", "nonce": _b64(nonce)},
    }
    hbytes = json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    prefix = MAGIC + struct.pack(">I", len(hbytes)) + hbytes
    key = _derive_key(passphrase, salt, memory_kib, iterations, lanes)
    return prefix + AESGCM(key).encrypt(nonce, plaintext, prefix)


def _parse_header(blob: bytes) -> tuple[dict, bytes, bytes]:
    """Returns (header, associated data, ciphertext)."""
    if len(blob) < len(MAGIC) + 4 or not blob.startswith(MAGIC):
        raise NotAnExport("not a forest export")
    (n,) = struct.unpack(">I", blob[8:12])
    if n == 0 or n > MAX_HEADER or len(blob) < 12 + n + TAG_LEN:
        raise WrongPassphraseOrDamaged("file is truncated or damaged")
    try:
        header = json.loads(blob[12:12 + n].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WrongPassphraseOrDamaged("header is damaged") from None
    if not isinstance(header, dict):
        raise WrongPassphraseOrDamaged("header is damaged")
    return header, blob[:12 + n], blob[12 + n:]


def _check_int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise UnsupportedExport("KDF parameters out of range")
    return value


def decrypt(blob: bytes, passphrase: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    header, aad, ciphertext = _parse_header(blob)
    if header.get("version") != VERSION:
        raise UnsupportedExport("unknown format version")
    kdf, cipher = header.get("kdf"), header.get("cipher")
    if not isinstance(kdf, dict) or kdf.get("name") != "argon2id":
        raise UnsupportedExport("unknown KDF")
    if not isinstance(cipher, dict) or cipher.get("name") != "aes-256-gcm":
        raise UnsupportedExport("unknown cipher")
    memory = _check_int(kdf.get("memory_kib"), 8 * 1024, MAX_KDF_MEMORY_KIB)
    iterations = _check_int(kdf.get("iterations"), 1, MAX_KDF_ITERATIONS)
    lanes = _check_int(kdf.get("lanes"), 1, MAX_KDF_LANES)
    salt = _unb64(kdf.get("salt"), SALT_LEN)
    nonce = _unb64(cipher.get("nonce"), NONCE_LEN)
    key = _derive_key(passphrase, salt, memory, iterations, lanes)
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag:
        raise WrongPassphraseOrDamaged("wrong passphrase, or the file was altered") from None


# ------------------------------------------------------------------- pack
def collect(root: str | os.PathLike) -> tuple[list[tuple[str, Path]], list[str]]:
    """Files to export as (archive name, path), and the relative paths skipped."""
    root = Path(root)
    chosen: list[tuple[str, Path]] = []
    skipped: list[str] = []
    tpl = root / TEMPLATE
    if tpl.is_symlink():
        skipped.append(TEMPLATE)
    elif tpl.is_file():
        chosen.append((TEMPLATE, tpl))
    people = root / PEOPLE
    if people.is_symlink() or not people.is_dir():
        raise VaultError("not a library: no people/ directory")
    def fail(error):
        raise error

    for dirpath, dirnames, filenames in os.walk(people, followlinks=False, onerror=fail):
        here = Path(dirpath)
        rel_dir = here.relative_to(root).as_posix()
        keep = []
        for d in sorted(dirnames):
            full = here / d
            if d.startswith(".") or full.is_symlink():
                skipped.append(f"{rel_dir}/{d}/")
            else:
                keep.append(d)
        dirnames[:] = keep
        for name in sorted(filenames):
            full = here / name
            rel = f"{rel_dir}/{name}"
            if name.startswith("."):
                if not name.startswith(TMP_PREFIX):
                    skipped.append(rel)
                continue
            st = full.lstat()
            if stat.S_ISREG(st.st_mode):
                _allowed(rel)
                chosen.append((rel, full))
            else:
                skipped.append(rel)
    return chosen, skipped


def pack(files: list[tuple[str, Path]], *, reader=None) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        dirs_done = set()
        for name, path in files:
            parent = _allowed(name).parent
            for d in reversed([parent, *parent.parents]):
                if str(d) in (".", "") or str(d) in dirs_done:
                    continue
                dirs_done.add(str(d))
                info = tarfile.TarInfo(str(d))
                info.type = tarfile.DIRTYPE
                info.mode = 0o700
                tar.addfile(info)
            data = path.read_bytes() if reader is None else reader(path, MAX_FILE)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            info.mtime = int(path.stat().st_mtime) if reader is None else 0
            tar.addfile(info, io.BytesIO(data))
    # mtime=0 keeps the export time out of the gzip header.
    return gzip.compress(raw.getvalue(), 6, mtime=0)


def _write_new(path: Path, data: bytes, overwrite: bool, verify_password: str | None) -> None:
    """Write ``path`` through a temporary file in the same directory.

    No hard links and no chmod, so it also works on the FAT/exFAT file
    systems most USB sticks use.  The temporary file is created 0600.
    """
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if verify_password is not None:
            inspect(tmp, verify_password)
        if overwrite:
            os.replace(tmp, path)
        else:
            with directory(path.parent) as fd:
                rename_new(fd, Path(tmp).name, fd, path.name)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    try:
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def export_path(out: str | os.PathLike) -> Path:
    """``out`` with the ``.forest`` suffix added when it is missing."""
    out = Path(out).expanduser()
    return out if out.suffix == SUFFIX else out.with_name(out.name + SUFFIX)


def export_library(root: str | os.PathLike, out: str | os.PathLike, passphrase: str, *,
                   overwrite: bool = False, verify: bool = True, **kdf) -> ExportResult:
    """Pack and encrypt the library at ``root`` into the file ``out``.

    Refuses to replace an existing file unless ``overwrite``.  With
    ``verify`` the written file is read back and decrypted once.
    """
    _passphrase_bytes(passphrase)
    out = export_path(out)
    root = Path(root).expanduser().resolve()
    out_abs = out.resolve()
    if out_abs.is_relative_to(root / PEOPLE):
        raise VaultError("the export cannot be saved inside people/")
    files, skipped = collect(root)
    return _finish_export(out, passphrase, files, skipped, overwrite, verify, None, kdf)


def export_private(lib, out, passphrase, *, overwrite=False):
    out = export_path(out)
    if out.resolve().is_relative_to(lib.root):
        raise VaultError("choose a separate destination")
    return _finish_export(out, passphrase, lib.active_files(), [], overwrite, True, lib.read_asset, {})


def _person_note(name: str) -> bool:
    path = PurePosixPath(name)
    return path.parent == PurePosixPath(PEOPLE) and not path.name.startswith(".") and path.suffix == ".md"


def _finish_export(out, passphrase, files, skipped, overwrite, verify, reader, kdf):
    blob = encrypt(pack(files, reader=reader), passphrase, **kdf)
    if len(blob) > MAX_FILE:
        raise VaultError("export too large to import")
    _write_new(out, blob, overwrite, passphrase if verify else None)
    people = sum(1 for name, _ in files if _person_note(name))
    return ExportResult(path=out, people=people, files=len(files), size=len(blob), skipped=skipped)


# ----------------------------------------------------------------- unpack
def _allowed(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if p.is_absolute() or not p.parts or any(part in ("", ".", "..") for part in p.parts):
        raise UnsafeArchive("bad path in archive")
    if "\\" in name or "\0" in name:
        raise UnsafeArchive("bad path in archive")
    if not (p.parts == (TEMPLATE,) or p.parts[0] == PEOPLE):
        raise UnsafeArchive("unexpected entry in archive")
    return p


def _members(plain: bytes) -> tuple[tarfile.TarFile, list[tarfile.TarInfo]]:
    limit = MAX_UNPACKED + 10 * 1024 * 1024       # room for tar headers
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(plain), mode="rb") as g:
            raw = g.read(limit + 1)
    except (OSError, EOFError):
        raise UnsafeArchive("archive is not gzip") from None
    if len(raw) > limit:
        raise UnsafeArchive("archive is too large")
    try:
        tar = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
        members = tar.getmembers()
    except (tarfile.TarError, ValueError, OverflowError):
        raise UnsafeArchive("archive is not a tar") from None
    return tar, members


def _check_members(plain: bytes) -> tuple[tarfile.TarFile, list[tarfile.TarInfo]]:
    tar, members = _members(plain)
    if len(members) > MAX_MEMBERS:
        raise UnsafeArchive("too many entries")
    seen: set[str] = set()
    total = 0
    for m in members:
        p = _allowed(m.name)
        key = str(p)
        if key in seen:
            raise UnsafeArchive("duplicate entry in archive")
        seen.add(key)
        if m.isdir():
            if p.parts == (TEMPLATE,):
                raise UnsafeArchive("unexpected entry in archive")
        elif m.isreg():
            total += m.size
        else:
            raise UnsafeArchive("links and special files are not allowed")
        try:
            tarfile.data_filter(m, "/nonexistent-forest-root")
        except tarfile.FilterError:
            raise UnsafeArchive("archive entry rejected") from None
    if total > MAX_UNPACKED:
        raise UnsafeArchive("archive is too large")
    return tar, members


def inspect(path: str | os.PathLike, passphrase: str) -> list[str]:
    """Decrypt in memory and return the archive's file names; writes nothing."""
    blob = _read_export(Path(path).expanduser())
    _, members = _check_members(decrypt(blob, passphrase))
    return [m.name for m in members if m.isreg()]


def _read_export(path: Path) -> bytes:
    with open(path, "rb") as f:
        head = f.read(len(MAGIC))
        if head != MAGIC:
            raise NotAnExport("not a forest export")
        size = os.fstat(f.fileno()).st_size
        if size > MAX_FILE:
            raise UnsupportedExport("file is too large")
        return head + f.read()


def check_destination(dest: str | os.PathLike) -> Path:
    """The folder to import into: must not exist, or be an empty directory,
    and its parent must exist.  Returns the absolute path."""
    dest = Path(dest).expanduser()
    dest = dest.parent.resolve() / dest.name
    if not dest.parent.is_dir():
        raise VaultError("the parent folder does not exist")
    if os.path.lexists(dest):
        if dest.is_symlink() or not dest.is_dir() or any(dest.iterdir()):
            raise DestinationNotEmpty(f"{dest.name}: not empty")
    return dest


def import_library(src: str | os.PathLike, dest: str | os.PathLike, passphrase: str) -> ImportResult:
    """Decrypt ``src`` and unpack it as a new library at ``dest``."""
    dest = check_destination(dest)
    blob = _read_export(Path(src).expanduser())
    tar, members = _check_members(decrypt(blob, passphrase))
    staging = Path(tempfile.mkdtemp(prefix=TMP_PREFIX + "import-", dir=dest.parent))
    try:
        os.chmod(staging, 0o700)
        (staging / PEOPLE).mkdir(mode=0o700, exist_ok=True)
        files = people = 0
        for m in members:
            target = staging.joinpath(*PurePosixPath(m.name).parts)
            if m.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            src_f = tar.extractfile(m)
            data = src_f.read() if src_f else b""
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if m.mtime:
                try:
                    os.utime(target, (m.mtime, m.mtime))
                except (ValueError, OverflowError, OSError):
                    raise UnsafeArchive("invalid file timestamp") from None
            files += 1
            if _person_note(m.name):
                people += 1
        try:
            # rename(2) replaces an empty directory and fails on a non-empty
            # one, so a folder that filled up since the check is never touched.
            os.rename(staging, dest)
        except OSError as e:
            if e.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR, errno.EISDIR):
                raise DestinationNotEmpty(f"{dest.name}: not empty") from None
            raise
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return ImportResult(root=dest, people=people, files=files)


# -------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    """python3 -m forest.vaultcrypt export LIB OUT | import FILE DEST | check FILE

    The password is always read from the terminal without echo, never
    from the command line or the environment.
    """
    import argparse
    import getpass
    import sys

    use_saved_setting()
    ap = argparse.ArgumentParser(prog="python3 -m forest.vaultcrypt",
                                 description=tr("Forest 加密导出和导入"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help=tr("把库加密导出成一个文件"))
    e.add_argument("library")
    e.add_argument("out")
    i = sub.add_parser("import", help=tr("把加密文件解到一个新的空目录"))
    i.add_argument("file")
    i.add_argument("dest")
    c = sub.add_parser("check", help=tr("只在内存里解密，列出文件数，不写任何东西"))
    c.add_argument("file")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "export":
            p1 = getpass.getpass(tr("密码（至少 12 个字符）："))
            if len(p1) < MIN_PASSPHRASE:
                print(tr("密码太短，至少 12 个字符。"), file=sys.stderr)
                return 2
            if len(set(p1)) == 1:
                print(tr("密码只有一种字符，容易被猜到。建议使用多个无关的词。"), file=sys.stderr)
            if getpass.getpass(tr("再输一次：")) != p1:
                print(tr("两次输入的密码不一样。"), file=sys.stderr)
                return 2
            r = export_library(args.library, args.out, p1)
            print(tr("已导出：{people} 人，共 {files} 个文件，{size} 字节 → {path}", people=r.people, files=r.files, size=r.size, path=r.path))
            if r.skipped:
                print(tr("没有导出的隐藏文件或链接：{n} 个", n=len(r.skipped)))
            print(tr("已读回核对：能用这个密码解开。"))
        elif args.cmd == "import":
            dest = check_destination(args.dest)
            r = import_library(args.file, dest, getpass.getpass(tr("密码：")))
            print(tr("已导入：{people} 人，共 {files} 个文件 → {root}", people=r.people, files=r.files, root=r.root))
        else:
            names = inspect(args.file, getpass.getpass(tr("密码：")))
            people = sum(1 for n in names if _person_note(n))
            print(tr("密码正确，文件完好：{people} 人，共 {files} 个文件。", people=people, files=len(names)))
    except PassphraseTooShort:
        print(tr("密码太短，至少 12 个字符。"), file=sys.stderr)
        return 2
    except WrongPassphraseOrDamaged:
        print(tr("解不开：密码不对，或者文件被改动过、损坏了。"), file=sys.stderr)
        return 1
    except NotAnExport:
        print(tr("这不是 Forest 的加密导出文件。"), file=sys.stderr)
        return 1
    except DestinationNotEmpty:
        print(tr("目标目录已存在且不是空的。导入只会解到一个新的空目录，不会覆盖已有的库。"),
              file=sys.stderr)
        return 1
    except FileExistsError:
        print(tr("目标文件已存在，没有覆盖。请换一个文件名。"), file=sys.stderr)
        return 1
    except KdfUnavailable:
        print(tr("这台机器上的 cryptography 没有 Argon2id，无法加密或解密。"), file=sys.stderr)
        return 1
    except UnsupportedExport:
        print(tr("这个文件的格式版本或参数不受支持。"), file=sys.stderr)
        return 1
    except UnsafeArchive:
        print(tr("文件里有不该出现的内容，已拒绝导入，没有写任何文件。"), file=sys.stderr)
        return 1
    except VaultError as err:
        print(tr("失败：{error}", error=err), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
