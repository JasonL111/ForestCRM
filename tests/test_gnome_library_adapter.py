import pytest

from forest.gnome import library_adapter
from forest.gnome.library_adapter import LibraryAdapter, LibraryUnavailable, PasswordRequired
from forest.vault import ConflictError, Library


@pytest.fixture
def library(tmp_path):
    (tmp_path / "people").mkdir()
    lib = Library(tmp_path)
    person = lib.create_person("example", "Example Contact", [("身份", "Designer")])
    person.set_body("Existing note\n")
    lib.save(person)
    return lib


def test_read_edit_and_reopen_preserves_profile(library):
    session = LibraryAdapter()
    session.open(library.root)
    contact, = session.contacts()
    assert (contact.key, contact.name) == ("example", "Example Contact")
    assert session.load(contact.key) == "Existing note\n"
    session.save(contact.key, "Revised note\n")
    session.close()
    note = library.scan().people[0]
    assert note.body == "Revised note\n"
    assert note.field("身份") == "Designer"


def test_external_edit_is_never_overwritten(library):
    session = LibraryAdapter()
    session.open(library.root)
    session.contacts()
    session.load("example")
    external = library.scan().people[0]
    external.set_body("Other editor\n")
    library.save(external)
    with pytest.raises(ConflictError):
        session.save("example", "Attempted overwrite\n")
    assert library.scan().people[0].body == "Other editor\n"


def test_lock_rejects_access_and_invalidates_the_previous_edit(library):
    session = LibraryAdapter()
    session.open(library.root)
    session.contacts()
    session.load("example")
    session.lock()
    assert session.is_locked and not session.is_open
    with pytest.raises(LibraryUnavailable):
        session.contacts()
    session.unlock()
    session.contacts()
    with pytest.raises(LibraryUnavailable, match="Reload"):
        session.save("example", "Old edit\n")


def test_pending_capture_blocks_activation(library, monkeypatch):
    monkeypatch.setattr(library_adapter.batch, "pending", lambda _: True)
    session = LibraryAdapter()
    with pytest.raises(LibraryUnavailable, match="Interrupted capture"):
        session.open(library.root)
    assert not session.is_open


def test_private_marker_does_not_fall_back_to_plain(library):
    (library.root / library_adapter.META).symlink_to("missing")
    with pytest.raises(PasswordRequired):
        LibraryAdapter().open(library.root)
