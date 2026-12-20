"""The Flatpak chooser must never turn portal paths into library roots."""
import pytest

from forest.gnome import app_storage as storage


@pytest.mark.parametrize("name", ["", ".", "..", "../notes", "/tmp/notes", "a/b", ".hidden", "people"])
def test_reject_non_library_names(tmp_path, name):
    with pytest.raises(ValueError):
        storage.child(tmp_path, name)


def test_private_storage_rejects_links_and_unknown_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.flatpak, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(storage.flatpak, "app_id", lambda: "")
    with pytest.raises(PermissionError):
        storage.root()
    monkeypatch.setattr(storage.flatpak, "app_id", lambda: "io.github.jasonl111.Forest")
    outside = tmp_path / "other"
    outside.mkdir()
    directory = storage.root()
    assert directory == tmp_path / "data" / "libraries"
    assert storage.child(directory, "联系人") == directory / "联系人"
    (directory / "link").symlink_to(outside)
    with pytest.raises(PermissionError):
        storage.child(directory, "link")
    directory.rename(tmp_path / "moved")
    directory.symlink_to(outside)
    with pytest.raises(PermissionError):
        storage.root()
