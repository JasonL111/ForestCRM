"""Toolkit-neutral library session for the opt-in GNOME preview.

The UI owns permission grants, password prompts and clearing rendered
content on lock. This adapter never stores a password, uses the existing
library backend for all note writes and never recovers a batch implicitly.
"""
from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from ..search.filter import search_text
from ..vault import Library, Person, batch, trash
from ..vault.encrypted import META, PrivateLibrary


class PasswordRequired(ValueError):
    """This explicitly selected library needs a password."""


class LibraryUnavailable(OSError):
    """The chosen folder cannot safely be opened as a Forest library."""


@dataclass(frozen=True)
class Contact:
    key: str
    name: str
    subtitle: str


class LibraryAdapter:
    def __init__(self) -> None:
        self._library: Library | None = None
        self._locked = False
        self._paths: dict[str, Path] = {}
        self._selected: Person | None = None
        self._search: dict[str, str] = {}
        self.scan_errors: list[tuple[Path, str]] = []

    @property
    def root(self) -> Path | None:
        return self._library.root if self._library is not None else None

    @property
    def is_open(self) -> bool:
        return self._library is not None and not self._locked

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def is_private(self) -> bool:
        return self._library is not None and self._library.encrypted

    def open(self, path: str | os.PathLike, *, password: str | None = None) -> None:
        candidate = Library.for_choice(path)
        if os.path.lexists(candidate.root / META):
            if password is None:
                raise PasswordRequired()
            candidate = PrivateLibrary.unlock(candidate.root, password)
        self._activate(candidate)

    def _activate(self, candidate: Library) -> None:
        try:
            if not candidate.is_library():
                raise LibraryUnavailable("Not a Forest library")
            if batch.pending(candidate):
                raise LibraryUnavailable("Interrupted capture must be recovered in Forest")
            self.close()
        except BaseException:
            if candidate.encrypted:
                candidate.lock()
            raise
        self._library = candidate

    def _clear(self) -> None:
        self._paths.clear()
        self._search.clear()
        self.scan_errors.clear()
        self._selected = None

    def close(self) -> None:
        self.lock()
        self._library = None
        self._locked = False

    def lock(self) -> None:
        self._clear()
        if self._library is not None and not self._locked:
            self._locked = True
            if self._library.encrypted:
                self._library.lock()

    def unlock(self, password: str | None = None) -> None:
        if self._library is None or not self._locked:
            return
        if self._library.encrypted:
            if password is None:
                raise PasswordRequired()
            self._library.resume(password)
        self._locked = False

    def _active(self) -> Library:
        if self._library is None or self._locked:
            raise LibraryUnavailable("No unlocked library")
        return self._library

    def contacts(self) -> list[Contact]:
        return self._index(self._active().scan())

    def _index(self, scan) -> list[Contact]:
        people = scan.people
        self.scan_errors = scan.errors
        self._search = {p.stem: search_text(p) for p in people}
        self._paths = {person.stem: person.path for person in people}
        return [Contact(p.stem, p.name, " · ".join(filter(None, (p.field("role"), p.field("org")))))
                for p in sorted(people, key=lambda person: person.name.casefold())]

    def matches(self, key, words):
        return all(word in self._search.get(key, "") for word in words)

    @property
    def read_only(self):
        return bool(self._selected and self._selected.read_only_reason)

    def profile(self, key, day):
        from .profile import build_profile

        self._active()
        if self._selected is None or self._selected.stem != key:
            raise LibraryUnavailable("Open this contact before reading their profile")
        return build_profile(self._selected, day)

    def _profile_person(self, key):
        self._active()
        person = self._selected
        if person is None or person.stem != key or self._paths.get(key) != person.path:
            raise LibraryUnavailable("Reload the contact")
        return person

    def profile_draft(self, key):
        from .profile_draft import ProfileDraft

        person = self._profile_person(key)
        if not person.read_only_reason and person.doc.has_frontmatter:
            return ProfileDraft(person)

    def save_profile(self, key, draft):
        current = self._profile_person(key)
        if current.disk_hash != draft.revision or current.path != draft.path:
            raise LibraryUnavailable("Stale profile")
        # A rejected write must never leak into the next note save.
        candidate = deepcopy(current)
        draft.apply(candidate)
        self._active().save(candidate)
        self._selected = candidate
        self._search[key] = search_text(candidate)

    def avatar(self, key):
        self._profile_person(key)
        return self._active().read_avatar(key)

    def replace_avatar(self, key, previous, data):
        if self.avatar(key) != previous:
            raise LibraryUnavailable("Avatar changed")
        if data is None:
            self._active().remove_avatar(key)
        else:
            self._active().set_avatar(key, data)

    def today(self, day, due_days):
        return self.today_with_contacts(day, due_days)[0]

    def today_with_contacts(self, day, due_days):
        from ..today import build

        scan = self._active().scan()
        return build(scan.people, day, due_days), self._index(scan)

    def load(self, key: str) -> str:
        library = self._active()
        person = library.load(self._paths[key])
        self._selected = person
        return person.body

    def save(self, key: str, text: str) -> None:
        library = self._active()
        person = self._selected
        if person is None or person.stem != key or self._paths.get(key) != person.path:
            raise LibraryUnavailable("Reload this note before saving")
        # Retain the loaded revision: reloading here would hide external edits.
        candidate = deepcopy(person)
        candidate.set_body(text)
        library.save(candidate)
        self._selected = candidate
        self._search[key] = search_text(candidate)

    def open_private(self, path: Path, password: str) -> None:
        """A password prompt commits us to private storage, even if META disappears."""
        self._activate(PrivateLibrary.unlock(path, password))

    def create(self, path: Path, *, password: str | None = None, copy=False) -> None:
        from ..vaultcrypt import check_destination

        destination = check_destination(path)
        if password is not None:
            source = self._active() if copy else None
            candidate = PrivateLibrary.create(destination, password, source)
        elif not copy:
            (destination / "people").mkdir(mode=0o700)
            candidate = Library(destination)
        else:
            raise LibraryUnavailable("An encrypted copy requires a password")
        self._activate(candidate)

    def change_password(self, current: str, new: str) -> None:
        library = self._active()
        if not isinstance(library, PrivateLibrary):
            raise LibraryUnavailable("No private library")
        library.change_password(current, new)

    def create_contact(self, name: str, stem: str = "") -> str:
        from uuid import uuid4
        from ..vault.naming import suggest_stem

        library = self._active()
        name = name.strip()
        if not name:
            raise ValueError("missing name")
        if not stem:
            stem = suggest_stem(name)
            if not stem or library.exists(library.people_dir / f"{stem}.md"):
                stem = f"contact-{uuid4().hex}"
        return library.create_person(stem, name).stem

    def trash_contact(self, key: str):
        library = self._active()
        if self._selected is None or self._selected.stem != key:
            raise LibraryUnavailable("Reload this contact before moving it")
        entry = library.trash(self._selected)
        self._selected = None
        self._paths.pop(key, None)
        self._search.pop(key, None)
        return entry

    def expired_entries(self):
        return frozenset(trash.expired(self._active()))

    def clean_trash(self, reviewed):
        trash.expire(self._active(), reviewed=reviewed)

    def keep_trash(self):
        self._active().set_retention(0)

    def trash_entries(self):
        return sorted(self._active().trashed(), key=lambda entry: entry.deleted, reverse=True)

    def remove_entry(self, entry, *, restore: bool) -> None:
        self._active().remove_entry(entry, restore=restore)
