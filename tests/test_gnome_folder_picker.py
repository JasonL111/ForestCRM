import pytest

from forest.gnome.folder_picker import FolderSelectionError, _validated_path


@pytest.mark.parametrize("selection", [None, "", "relative/path", "smb://server/share"])
def test_reject_nonlocal_selection(selection):
    with pytest.raises(FolderSelectionError, match="local folder"):
        _validated_path(selection)


def test_reject_file_and_symlink(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    file = tmp_path / "file"
    file.touch()
    assert _validated_path(str(target)) == target.resolve()
    for path in (link, file):
        with pytest.raises(FolderSelectionError):
            _validated_path(str(path))


def test_sandbox_accepts_only_document_mount_descendants(tmp_path):
    mount = tmp_path / "doc"
    mount.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    child = mount / "grant-id" / "chosen"
    child.mkdir(parents=True)
    escaped = mount / "escape"
    escaped.symlink_to(tmp_path, target_is_directory=True)
    assert _validated_path(str(child), mount) == child.resolve()
    for path in (outside, mount, escaped / outside.name):
        with pytest.raises(FolderSelectionError, match="no document portal grant"):
            _validated_path(str(path), mount)
