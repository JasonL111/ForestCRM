"""Simulated document mount. Real FUSE and Wayland acceptance is separate."""
from unittest.mock import patch

import pytest

from gnome_portal_grant import BEFORE, AFTER, NAME, fixture_session
from forest.vault.encrypted import PrivateLibrary


def test_wrong_grant_or_marker_is_rejected_before_unlock(tmp_path):
    folder = tmp_path / "id" / NAME
    folder.mkdir(parents=True)
    with patch.object(PrivateLibrary, "unlock") as unlock:
        for grant in ("", "..", "other", "id"):
            with pytest.raises((ValueError, OSError)), fixture_session(tmp_path, folder, grant, "x", "unused"):
                pytest.fail("opened")
        (folder / ".forest-qa").write_text("wrong")
        with pytest.raises(ValueError), fixture_session(tmp_path, folder, "id", "x", "unused"):
            pytest.fail("wrong marker")
        folder.rename(tmp_path / "elsewhere")
        folder.symlink_to(tmp_path / "elsewhere")
        with pytest.raises(OSError), fixture_session(tmp_path, folder, "id", "x", "unused"):
            pytest.fail("symbolic link")
        unlock.assert_not_called()


def test_replacing_grant_name_cannot_redirect_read_or_write(tmp_path):
    folder = tmp_path / "grant" / NAME
    folder.parent.mkdir()
    password = "disposable fixture only"
    lib = PrivateLibrary.create(folder, password)
    person = lib.create_person("qa", "QA")
    person.set_body(BEFORE)
    lib.save(person)
    lib.lock()
    (folder / ".forest-qa").write_text("marker")
    held = tmp_path / "held"
    with fixture_session(tmp_path, folder, "grant", "marker", password) as session:
        folder.rename(held)
        folder.mkdir()
        (folder / "vault.meta").write_bytes(b"untouched")
        contact, = session.contacts()
        assert session.load(contact.key) == BEFORE
        session.save(contact.key, AFTER)
        assert (folder / "vault.meta").read_bytes() == b"untouched"
        assert list(folder.iterdir()) == [folder / "vault.meta"]
    assert not session.is_open
    check = PrivateLibrary.unlock(held, password)
    assert check.scan().people[0].body == AFTER
    check.lock()
