"""Recoverable note deletion. Never infer attachment ownership from a link."""
from __future__ import annotations

import ctypes
import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .files import read_file

DAYS = (7, 30, 90, 0)
BIN = ".forest-trash"
TOKEN = re.compile(r"[0-9]{10,11}-[a-f0-9]{32}-[a-f0-9]{64}")


@dataclass(frozen=True)
class Entry:
    token: str
    name: str

    def __post_init__(self):
        if (not TOKEN.fullmatch(self.token) or Path(self.name).name != self.name
                or self.name.startswith(".") or not self.name.endswith(".md")):
            raise OSError("invalid trash entry")

    @property
    def deleted(self):
        return int(self.token.split("-")[0])

    @property
    def path(self):
        return Path(BIN, self.token, self.name)


def new_entry(lib, person):
    if sha256(person.doc.to_bytes()).hexdigest() != person.disk_hash or lib.changed_on_disk(person):
        raise OSError("save or reload first")
    return Entry(f"{int(time.time())}-{uuid.uuid4().hex}-{person.disk_hash}", person.path.name)


def expired(lib, now=None):
    days = lib.retention()
    if not days:
        return []
    cutoff = (time.time() if now is None else now) - days * 86400
    return [item for item in lib.trashed() if item.deleted <= cutoff]


def expire(lib, now=None, *, reviewed=None):
    for item in expired(lib, now):
        if reviewed is None or item in reviewed:
            lib.remove_entry(item, restore=False)


@contextmanager
def directory(path, parent=None):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def rename_new(src, name, dest, target):
    """Linux RENAME_NOREPLACE. Fail closed on unsupported filesystems."""
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError("atomic move unavailable")
    if rename(src, os.fsencode(name), dest, os.fsencode(target), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _move(src, dest, entry):
    rename_new(src, entry.name, dest, entry.name)
    os.fsync(dest)
    os.fsync(src)


class PlainTrash:
    def retention(self):
        try:
            raw = read_file(self.root, Path(BIN, "days"), 8)
        except FileNotFoundError:
            return 30
        for n in DAYS:
            if raw == str(n).encode():
                return n
        raise OSError("invalid retention")

    def _bin(self):
        path = self.root / BIN
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink():
            raise OSError("unsafe trash")
        with directory(self.root) as root:
            os.fsync(root)
        return path

    def set_retention(self, days):
        if days not in DAYS:
            raise ValueError("invalid retention")
        from .library import atomic_replace
        atomic_replace(self._bin() / "days", str(days).encode(), 0o600)

    def trash(self, person):
        item = new_entry(self, person)
        with directory(self._bin()) as base, directory(self.people_dir) as people:
            os.mkdir(item.token, 0o700, dir_fd=base)
            os.fsync(base)
            with directory(item.token, base) as target:
                _move(people, target, item)
        return item

    def trashed(self):
        items = []
        try:
            with directory(self.root / BIN) as base:
                for token in os.listdir(base):
                    if TOKEN.fullmatch(token):
                        with directory(token, base) as fd:
                            names = os.listdir(fd)
                            if len(names) == 1:
                                items.append(Entry(token, names[0]))
        except FileNotFoundError:
            pass
        return items

    def remove_entry(self, item, *, restore):
        with directory(self.root / BIN) as base, directory(item.token, base) as src:
            from .library import MAX_NOTE_BYTES
            data = read_file(self.root, item.path, MAX_NOTE_BYTES)
            if sha256(data).hexdigest() != item.token.split("-")[-1]:
                raise OSError("trash content changed")
            if restore:
                with directory(self.people_dir) as people:
                    _move(src, people, item)
            else:
                os.unlink(item.name, dir_fd=src)
                os.fsync(src)
            os.rmdir(item.token, dir_fd=base)
            os.fsync(base)
