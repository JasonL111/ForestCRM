"""Private libraries: authenticated index, immutable independently sealed objects.

Only vault.meta is replaced on commit. A failed commit may leave unreachable
ciphertext, never an index referencing a partially written new object.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import uuid
from contextlib import suppress
from pathlib import Path

from .. import vaultcrypt as vc
from . import avatar
from .files import read_file
from .library import (Library, ConflictError, ReadOnlyError, MAX_NOTE_BYTES,
                      atomic_create, atomic_replace, sha256)
from .trash import BIN, DAYS, Entry, directory, new_entry

META = Path("vault.meta")
MAGIC = b"ForestPrivate01"
INDEX_LIMIT = 32 * 1024 * 1024
HEADER = len(MAGIC) + 16 + 12 + 32 + 16


def _seal(key, data, context):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, MAGIC + context)


def _open(key, blob, context):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        return AESGCM(key).decrypt(blob[:12], blob[12:], MAGIC + context)
    except (ValueError, InvalidTag):
        raise OSError("authentication failed") from None


def _derive(password, salt):
    # Format 01 parameters are fixed, never selected by input files.
    return vc._derive_key(password, salt, 262144, 3, 4)


def _wrap(password, key):
    salt = os.urandom(16)
    return MAGIC + salt + _seal(_derive(password, salt), key, b"key")


def _unwrap(header, password):
    if not header.startswith(MAGIC) or len(header) != HEADER:
        raise OSError("invalid library")
    salt = header[len(MAGIC):len(MAGIC)+16]
    return _open(_derive(password, salt), header[-60:], b"key")


def _validate(name):
    path = Path(name)
    if path.as_posix() != name or "\0" in name or "\\" in name or ".." in path.parts:
        raise OSError("invalid path")
    if name == vc.TEMPLATE:
        return
    if len(path.parts) == 3 and path.parts[0] == BIN:
        Entry(*path.parts[1:])
        return
    if len(path.parts) < 2 or path.parts[0] != vc.PEOPLE or any(
            part.startswith(".") for part in path.parts):
        raise OSError("unexpected path")


class PrivateLibrary(Library):
    encrypted = True

    @classmethod
    def create(cls, dest, password, source=None):
        dest = vc.check_destination(dest)
        dest.mkdir(mode=0o700, exist_ok=True)
        lib = cls(dest)
        lib._key = os.urandom(32)
        header = _wrap(password, lib._key)
        files = {}
        if source:
            if source.encrypted or not source.is_library() or dest.is_relative_to(source.root):
                raise OSError("invalid source or destination")
            chosen, skipped = vc.collect(source.root)
            if skipped or len(chosen) > vc.MAX_MEMBERS:
                raise OSError("hidden files or links in source")
            for name, _ in chosen:
                _validate(name)
                data = source.read_asset(Path(name), vc.MAX_FILE)
                files[name] = lib._put(data)
                if lib._read(files[name], vc.MAX_FILE) != data:
                    raise OSError("copy verification failed")
        lib._commit(files, 30, header, initial=True)
        return cls.unlock(dest, password)

    @classmethod
    def unlock(cls, root, password):
        lib = cls(root)
        blob = read_file(lib.root, META, INDEX_LIMIT)
        lib._load_index(blob, password)
        return lib

    def _load_index(self, blob, password):
        header = blob[:HEADER]
        key = _unwrap(header, password)
        plain = _open(key, blob[HEADER:], b"index" + header)
        try:
            files, days = json.loads(plain)
            if not isinstance(files, dict) or days not in DAYS:
                raise ValueError
            for name, oid in files.items():
                _validate(name)
                if not re.fullmatch("[a-f0-9]{32}", oid):
                    raise ValueError
        except (ValueError, TypeError, RecursionError):
            raise OSError("invalid index") from None
        self._files, self._days = files, days
        self._key, self._header = key, header
        self._snapshot = blob

    def lock(self):
        self._key = None
        self._files = {}

    def resume(self, password):
        # A removable drive can disappear while locked. Keep edits accessible
        # with the session password, still check the disk revision on commit.
        self._load_index(self._snapshot, password)

    def change_password(self, current, new):
        if _unwrap(self._header, current) != self._key:
            raise OSError("authentication failed")
        self._commit(self._files, self._days, _wrap(new, self._key))

    def _commit(self, files, days, header, initial=False):
        if self._key is None:
            raise OSError("locked")
        plain = json.dumps([files, days], separators=(",", ":")).encode()
        blob = header + _seal(self._key, plain, b"index" + header)
        if len(blob) > INDEX_LIMIT:
            raise OSError("index too large")
        with directory(self.root) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if initial:
                atomic_create(self.root / META, blob)
            else:
                if read_file(self.root, META, INDEX_LIMIT) != self._snapshot:
                    raise OSError("library changed; reopen")
                atomic_replace(self.root / META, blob, 0o600)
            self._snapshot, self._header = blob, header
            self._files, self._days = files, days

    def _update(self, files):
        obsolete = set(self._files.values()) - set(files.values())
        self._commit(files, self._days, self._header)
        for oid in obsolete:
            with suppress(OSError):
                (self.root / (oid + ".enc")).unlink()

    def _put(self, data):
        if self._key is None:
            raise OSError("locked")
        oid = uuid.uuid4().hex
        atomic_create(self.root / (oid + ".enc"), _seal(self._key, data, oid.encode()))
        return oid

    def _read(self, oid, limit):
        data = read_file(self.root, Path(oid + ".enc"), limit + 28)
        return _open(self._key, data, oid.encode())

    def is_library(self):
        return self._key is not None

    def person_paths(self):
        return sorted(self.root / n for n in self._files
                      if Path(n).parent == Path(vc.PEOPLE) and Path(n).suffix == ".md")

    def exists(self, path):
        return path.relative_to(self.root).as_posix() in self._files

    def read_asset(self, relative, limit):
        name = relative.as_posix()
        if name not in self._files or name.startswith(BIN + "/"):
            raise FileNotFoundError
        return self._read(self._files[name], limit)

    def read_note(self, path):
        if path.parent != self.people_dir:
            raise OSError("outside library")
        return self.read_asset(path.relative_to(self.root), MAX_NOTE_BYTES)

    def create_note(self, path, data):
        name = path.relative_to(self.root).as_posix()
        _validate(name)
        if path.parent != self.people_dir or len(data) > MAX_NOTE_BYTES:
            raise OSError("unsafe note")
        if self.exists(path):
            raise FileExistsError
        self._update({**self._files, name: self._put(data)})

    def commit_notes(self, writes):
        files = self._files.copy()
        for path, (original, data) in writes.items():
            name = path.relative_to(self.root).as_posix()
            _validate(name)
            if path.parent != self.people_dir or len(data) > MAX_NOTE_BYTES:
                raise OSError
            if (self.changed_on_disk(original) if original else self.exists(path)):
                raise OSError
            files[name] = self._put(data)
        self._update(files)

    def save(self, person):
        data = person.doc.to_bytes()
        if person.read_only_reason or len(data) > MAX_NOTE_BYTES:
            raise ReadOnlyError("unsafe note")
        if self.changed_on_disk(person):
            raise ConflictError(person.path, "modified")
        changed = sha256(data) != person.disk_hash
        if changed:
            name = person.path.relative_to(self.root).as_posix()
            self._update({**self._files, name: self._put(data)})
            person.disk_hash = sha256(data)
        person.dirty = False
        return changed

    def retention(self):
        return self._days

    def set_retention(self, days):
        if days not in DAYS:
            raise ValueError
        self._commit(self._files, days, self._header)

    def trash(self, person):
        item = new_entry(self, person)
        files = self._files.copy()
        files[item.path.as_posix()] = files.pop(f"people/{item.name}")
        self._update(files)
        return item

    def trashed(self):
        return [Entry(*Path(n).parts[1:]) for n in self._files if n.startswith(BIN + "/")]

    def remove_entry(self, item, *, restore):
        files = self._files.copy()
        oid = files.pop(item.path.as_posix(), None)
        if not oid:
            raise FileNotFoundError
        if restore:
            name = f"people/{item.name}"
            if name in files:
                raise FileExistsError
            self._read(oid, MAX_NOTE_BYTES)
            files[name] = oid
        else:
            note = f"{vc.PEOPLE}/{item.name}"
            others = any(Path(n).name == item.name for n in files if n.startswith(BIN + "/"))
            if note not in files and not others:
                with suppress(ValueError):
                    files.pop(avatar.relative(Path(item.name).stem, vc.PEOPLE).as_posix(), None)
        self._update(files)

    def set_avatar(self, stem, data):
        self._check_avatar(stem, data)
        rel = avatar.relative(stem, vc.PEOPLE).as_posix()
        _validate(rel)
        self._update({**self._files, rel: self._put(data)})

    def remove_avatar(self, stem):
        rel = avatar.relative(stem, vc.PEOPLE).as_posix()
        if rel not in self._files:
            return False
        files = self._files.copy()
        del files[rel]
        self._update(files)
        return True

    def active_files(self):
        if not self.is_library() or read_file(self.root, META, INDEX_LIMIT) != self._snapshot:
            raise OSError("locked or stale library")
        return [(n, Path(n)) for n in self._files if not n.startswith(BIN + "/")]

    def export_plain(self, dest):
        dest = vc.check_destination(dest)
        if dest.is_relative_to(self.root):
            raise OSError("choose a separate destination")
        dest.mkdir(mode=0o700, exist_ok=True)
        files = self.active_files()
        (dest / vc.PEOPLE).mkdir(mode=0o700)
        for _, rel in files:
            target = dest / rel
            target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            atomic_create(target, self.read_asset(rel, vc.MAX_FILE))
