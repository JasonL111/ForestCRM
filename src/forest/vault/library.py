"""The library directory: scanning, loading, atomic saving, conflict detection.

Reading never writes anything.  Saving re-reads the file first and refuses to
overwrite it if it changed on disk since it was loaded (someone edited it in
another editor).  Writes go to a temporary file in the same directory, are
fsynced, then renamed over the original, and the directory is fsynced.

Exceptions carry the file name only, never file contents.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import avatar, body as bodyops
from .files import read_file
from .trash import PlainTrash, directory
from .frontmatter import Document, DecodeError, FrontmatterError
from .naming import is_valid_stem
from .person import Person

MAX_NOTE_BYTES = 5 * 1024 * 1024
PEOPLE_DIR = "people"
TEMPLATE = "_template.md"
NEW_FILE_MODE = 0o600
TMP_PREFIX = ".forest-"


class LibraryError(Exception):
    pass


class ConflictError(LibraryError):
    """The file on disk is not the version that was loaded."""

    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path.name}: {reason}")
        self.path = path
        self.reason = reason  # "modified" or "deleted"


class ReadOnlyError(LibraryError):
    pass


def writable_note(path: Path) -> bool:
    mode = path.lstat().st_mode
    return bool(stat.S_ISREG(mode) and mode & 0o222 and os.access(path, os.W_OK))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_temp(directory: Path, data: bytes, mode: int) -> str:
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
    except BaseException:
        _unlink_quiet(tmp)
        raise
    return tmp


def _unlink_quiet(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def atomic_replace(path: Path, data: bytes, mode: int) -> None:
    """Replace ``path`` with ``data`` atomically (temp file + fsync + rename)."""
    tmp = _write_temp(path.parent, data, mode)
    try:
        os.replace(tmp, path)
    except BaseException:
        _unlink_quiet(tmp)
        raise
    _fsync_dir(path.parent)


def atomic_create(path: Path, data: bytes, mode: int = NEW_FILE_MODE) -> None:
    """Create ``path`` with ``data``; fails with FileExistsError if it exists."""
    tmp = _write_temp(path.parent, data, mode)
    try:
        os.link(tmp, path)  # atomic and never overwrites
    finally:
        _unlink_quiet(tmp)
    _fsync_dir(path.parent)


@dataclass
class ScanResult:
    people: list[Person] = field(default_factory=list)
    has_temporary_files: bool = False
    errors: list[tuple[Path, str]] = field(default_factory=list)  # (path, kind)


class Library(PlainTrash):
    encrypted = False

    def read_asset(self, relative, limit):
        return read_file(self.root, relative, limit)

    # ----------------------------------------------------------- avatars
    def read_avatar(self, stem: str) -> bytes | None:
        """The stored picture for ``stem``, or None when there is none."""
        try:
            return self.read_asset(avatar.relative(stem, PEOPLE_DIR), avatar.MAX_AVATAR_BYTES)
        except FileNotFoundError:
            return None

    def _check_avatar(self, stem: str, data: bytes | None) -> str:
        name = avatar.file_name(stem)
        if data is not None:
            avatar.check_data(data)
        if not self.is_library() or not self.exists(self.people_dir / f"{stem}.md"):
            raise OSError("no such note")
        return name

    def set_avatar(self, stem: str, data: bytes) -> None:
        """Store ``data`` (a JPEG forest made) as the picture for ``stem``.
        Written next to the target and renamed over it; no link is followed."""
        name = self._check_avatar(stem, data)
        with directory(self.people_dir) as people:
            try:
                os.mkdir(avatar.AVATAR_DIR, 0o700, dir_fd=people)
                os.fsync(people)
            except FileExistsError:
                pass
            with directory(avatar.AVATAR_DIR, people) as pics:
                tmp = f"{TMP_PREFIX}{uuid.uuid4().hex}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             NEW_FILE_MODE, dir_fd=pics)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, name, src_dir_fd=pics, dst_dir_fd=pics)
                except BaseException:
                    try:
                        os.unlink(tmp, dir_fd=pics)
                    except FileNotFoundError:
                        pass
                    raise
                os.fsync(pics)

    def remove_avatar(self, stem: str) -> bool:
        """Delete the picture for ``stem``.  False if there was none."""
        name = avatar.file_name(stem)
        try:
            with directory(self.people_dir) as people, directory(avatar.AVATAR_DIR, people) as pics:
                os.unlink(name, dir_fd=pics)
                os.fsync(pics)
        except FileNotFoundError:
            return False
        return True

    def _avatar_orphaned(self, note: str) -> bool:
        """No note and no trashed note of this name is left to own the picture."""
        return (not self.exists(self.people_dir / note)
                and all(item.name != note for item in self.trashed()))

    def remove_entry(self, item, *, restore):
        super().remove_entry(item, restore=restore)
        if not restore and self._avatar_orphaned(item.name):
            try:
                self.remove_avatar(Path(item.name).stem)
            except (OSError, ValueError):
                pass

    def create_note(self, path, data):
        if path.parent != self.people_dir or not self.is_library() or len(data) > MAX_NOTE_BYTES:
            raise OSError("unsafe note")
        atomic_create(path, data)

    def exists(self, path):
        return path.exists()

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).expanduser().resolve()
        self.people_dir = self.root / PEOPLE_DIR
        self.template_path = self.root / TEMPLATE

    def is_library(self) -> bool:
        return (not os.path.lexists(self.root / "vault.meta")
                and not self.people_dir.is_symlink() and self.people_dir.is_dir())

    @classmethod
    def for_choice(cls, path: str | os.PathLike) -> "Library":
        """The library for a folder picked in a dialog.  Picking the people
        folder itself, instead of the folder that holds it, is an easy slip,
        so a ``people`` folder stands for its parent when the parent is a
        library.  A symlinked ``people`` also stands for its parent, which
        ``is_library`` then refuses, so the refusal names the real reason.
        Anything else is taken as picked."""
        chosen = Path(path).expanduser()
        if cls(chosen).is_library():
            return cls(chosen)
        if chosen.name == PEOPLE_DIR:
            parent = cls(chosen.parent)
            if chosen.is_symlink() and parent.people_dir.is_symlink():
                return parent
            if parent.is_library() and parent.people_dir == cls(chosen).root:
                return parent
        return cls(chosen)

    def person_paths(self) -> list[Path]:
        if not self.is_library():
            return []
        out = []
        for p in sorted(self.people_dir.iterdir()):
            if p.name.startswith(".") or p.suffix != ".md":
                continue
            if not p.is_symlink() and p.is_file():
                out.append(p)
        return out

    def read_note(self, path: Path) -> bytes:
        if path.parent != self.people_dir:
            raise OSError("outside people directory")
        return read_file(self.people_dir, Path(path.name), MAX_NOTE_BYTES)

    def load(self, path: Path) -> Person:
        return self.parse_note(path, self.read_note(path))

    def parse_note(self, path: Path, data: bytes) -> Person:
        doc = Document.from_bytes(data)
        person = Person(path=path, doc=doc, disk_hash=sha256(data))
        if doc.problem:
            person.read_only_reason = doc.problem
        elif not self.encrypted and not writable_note(path):
            person.read_only_reason = "read-only"
        return person

    def scan(self) -> ScanResult:
        result = ScanResult()
        if self.is_library():
            result.has_temporary_files = any(self.people_dir.glob(f"{TMP_PREFIX}*.tmp"))
        for path in self.person_paths():
            try:
                result.people.append(self.load(path))
            except DecodeError:
                result.errors.append((path, "not-utf8"))
            except FrontmatterError:
                result.errors.append((path, "frontmatter"))
            except OSError:
                result.errors.append((path, "unreadable"))
        return result

    # ------------------------------------------------------------ saving
    def changed_on_disk(self, person: Person) -> bool:
        try:
            return sha256(self.read_note(person.path)) != person.disk_hash
        except OSError:
            return True

    def save(self, person: Person) -> bool:
        """Write the person back.  Returns False if there was nothing to write."""
        if person.read_only_reason:
            raise ReadOnlyError(f"{person.path.name}: {person.read_only_reason}")
        data = person.doc.to_bytes()
        try:
            current = self.read_note(person.path)
            st = person.path.lstat()
        except FileNotFoundError:
            raise ConflictError(person.path, "deleted") from None
        except OSError:
            raise ReadOnlyError("unsafe note") from None
        if not stat.S_ISREG(st.st_mode) or len(data) > MAX_NOTE_BYTES:
            raise ReadOnlyError("unsafe note or size")
        if sha256(current) != person.disk_hash:
            raise ConflictError(person.path, "modified")
        if current == data:
            person.dirty = False
            return False
        if not writable_note(person.path):
            raise ReadOnlyError("read-only note")
        atomic_replace(person.path, data, stat.S_IMODE(st.st_mode))
        person.disk_hash = sha256(data)
        person.dirty = False
        return True

    def reload(self, person: Person) -> Person:
        return self.load(person.path)

    # ---------------------------------------------------------- creating
    def create_person(self, stem: str, name: str, fields=()) -> Person:
        """Create ``people/<stem>.md`` from ``_template.md`` with ``name`` filled in,
        then each ``(key, value)`` of ``fields``, in one write."""
        person = self.prepare_person(stem, name, fields)
        self.create_note(person.path, person.doc.to_bytes())
        return person

    def prepare_person(self, stem, name, fields=()):
        if not is_valid_stem(stem):
            raise ValueError("file name must be lowercase letters, digits and hyphens")
        if not self.is_library():
            raise LibraryError("invalid people directory")
        path = self.people_dir / f"{stem}.md"
        if self.exists(path):
            raise FileExistsError(errno.EEXIST, "already exists", path.name)
        try:
            template = self.read_asset(Path(TEMPLATE), MAX_NOTE_BYTES)
        except FileNotFoundError:
            template = b"---\nname:\n---\n"
        doc = Document.from_bytes(template)
        if not doc.has_frontmatter:
            raise LibraryError("template has no frontmatter")
        doc.set("name", name)
        for key, value in fields:
            doc.set(key, value)
        doc.set_body(bodyops.current_section_headings(doc.body))
        data = doc.to_bytes()
        if len(data) > MAX_NOTE_BYTES:
            raise LibraryError("note too large")
        return Person(path=path, doc=doc, disk_hash=sha256(data))
