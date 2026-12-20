"""One Capture save. Plain notes use a durable rollback journal in people/.
Recovery after a restart requires consent because library contents are untrusted.
"""

import base64
import fcntl
import json
import os
import stat
import uuid
from pathlib import Path

from .files import read_file
from .library import MAX_NOTE_BYTES, atomic_create, atomic_replace, sha256, _fsync_dir, writable_note
from .trash import directory

JOURNAL = ".forest-capture.rollback"
LIMIT = 128 * 1024 * 1024


def pending(lib):
    return not lib.encrypted and os.path.lexists(lib.people_dir / JOURNAL)


def _discard(lib):
    (lib.people_dir / JOURNAL).unlink()
    _fsync_dir(lib.people_dir)


def recover(lib):
    if not lib.is_library() or lib.encrypted:
        raise OSError
    with directory(lib.people_dir) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _rollback(lib, json.loads(read_file(lib.people_dir, Path(JOURNAL), LIMIT)))


def _rollback(lib, rows):
    actions = []
    for name, before, after in rows:
        if Path(name).name != name or not name.endswith(".md") or name.startswith("."):
            raise ValueError
        path = lib.people_dir / name
        old = None if before is None else base64.b64decode(before, validate=True)
        if old is not None and len(old) > MAX_NOTE_BYTES:
            raise ValueError
        try:
            data = lib.read_note(path)
        except FileNotFoundError:
            data = None
        if data == old:
            continue
        if data is None or sha256(data) != after:
            raise OSError
        actions.append((path, old, after))
    for path, old, after in actions:
        if sha256(lib.read_note(path)) != after or not writable_note(path):
            raise OSError
        if old is None:
            path.unlink()
            _fsync_dir(lib.people_dir)
        else:
            atomic_replace(path, old, stat.S_IMODE(path.lstat().st_mode))
    _discard(lib)


def save(lib, groups):
    """Each group contains a snapshot, optional new name and reviewed changes."""
    if not groups or not lib.is_library() or pending(lib):
        raise ValueError
    writes = {}
    for original, name, changes in groups:
        if original:
            if (
                original.dirty
                or original.read_only_reason
                or lib.changed_on_disk(original)
            ):
                raise ValueError
            p = lib.reload(original)
            if p.disk_hash != original.disk_hash or p.read_only_reason:
                raise ValueError
        else:
            if not name.strip() or not name.isprintable():
                raise ValueError
            p = lib.prepare_person("person-" + uuid.uuid4().hex, name)
        if p.path in writes or (original and not changes):
            raise ValueError
        keys = set()
        for change in changes:
            if (
                change.key
                and change.key in keys
                and change.key not in ("phone", "email", "tags", "aliases")
            ):
                raise ValueError
            keys.add(change.key)
            change.apply(p)
        data = p.doc.to_bytes()
        if len(data) > MAX_NOTE_BYTES:
            raise ValueError
        writes[p.path] = (original, data)
    # A duplicate or full import may leave an entire group unchanged.
    writes = {path: (original, data) for path, (original, data) in writes.items()
              if original is None or sha256(data) != original.disk_hash}
    if not writes:
        return
    if lib.encrypted:
        lib.commit_notes(writes)
        return
    with directory(lib.people_dir) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = []
        for path, (original, data) in writes.items():
            before = None
            if original:
                old = lib.read_note(path)
                if sha256(old) != original.disk_hash or not writable_note(path):
                    raise OSError
                before = base64.b64encode(old).decode()
            elif lib.exists(path):
                raise FileExistsError
            rows.append((path.name, before, sha256(data)))
        journal = json.dumps(rows).encode()
        if len(journal) > LIMIT:
            raise ValueError
        atomic_create(lib.people_dir / JOURNAL, journal, 0o600)
        try:
            for path, (original, data) in writes.items():
                if original:
                    if lib.changed_on_disk(original) or not writable_note(path):
                        raise OSError
                    atomic_replace(path, data, stat.S_IMODE(path.lstat().st_mode))
                else:
                    atomic_create(path, data)
        except Exception:
            _rollback(lib, rows)
            raise
        _discard(lib)
