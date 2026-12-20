"""QA-only seam: open an already-created synthetic encrypted library.

This test helper is not shipped with Forest. It cannot nominate another directory,
even if it has the same basename or is another valid Forest library.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from forest.vault.encrypted import PrivateLibrary
from forest.gnome.folder_picker import _validated_path
from forest.gnome.library_adapter import LibraryAdapter, LibraryUnavailable, PasswordRequired


class EncryptedFixture(LibraryAdapter):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self._fixture = root
        stat = root.stat()
        self._identity = stat.st_dev, stat.st_ino

    def open(self, path: str | Path, *, password: str | None = None) -> None:
        if Path(path) != self._fixture or _validated_path(str(path)) != self._fixture:
            raise LibraryUnavailable("Selection is not this synthetic fixture")
        stat = self._fixture.stat()
        if (stat.st_dev, stat.st_ino) != self._identity:
            raise LibraryUnavailable("The synthetic fixture directory changed")
        if password is None:
            raise PasswordRequired()
        # Do not use the mixed plain/private opener: no plaintext fallback,
        # even if vault.meta goes missing or changes after the selection.
        self._activate(PrivateLibrary.unlock(self._fixture, password))


@contextmanager
def encrypted_fixture(password: str):
    """Create disposable synthetic data, close it, then yield its QA seam."""
    with TemporaryDirectory(prefix="forest-encrypted-qa-") as temp:
        root = Path(temp).resolve() / "fixture"
        library = PrivateLibrary.create(root, password)
        try:
            contact = library.create_person("fixture", "QA Synthetic Contact")
            contact.set_body("Synthetic note only\n")
            library.save(contact)
        finally:
            library.lock()
        session = EncryptedFixture(root)
        try:
            yield root, session
        finally:
            session.close()



def test_only_approved_fixture_opens_and_lock_drops_loaded_contact(tmp_path):
    password = "synthetic-fixture-test-password"
    with encrypted_fixture(password) as (root, session):
        other = tmp_path / root.name
        other.mkdir()
        with pytest.raises(LibraryUnavailable, match="synthetic fixture"):
            session.open(other, password=password)
        with pytest.raises(PasswordRequired):
            session.open(root)
        with pytest.raises(OSError):
            session.open(root, password="wrong password")
        assert not session.is_open
        session.open(root, password=password)
        assert session.is_open and session.is_private
        contact, = session.contacts()
        assert session.load(contact.key) == "Synthetic note only\n"
        session.lock()
        with pytest.raises(LibraryUnavailable):
            session.contacts()
        session.unlock(password)
        session.contacts()
        with pytest.raises(LibraryUnavailable, match="Reload"):
            session.save(contact.key, "Stale text")
        assert session.load(contact.key) == "Synthetic note only\n"
    assert not root.exists()
