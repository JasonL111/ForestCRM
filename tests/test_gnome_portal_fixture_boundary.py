"""Headless QA for a fake Documents mapping; not shipped or a live portal test."""
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path

import pytest

from forest.vault.encrypted import META
from forest.vault.files import read_file


def read_pinned_fixture_index(selected, mount: Path, expected_digest: bytes) -> bytes:
    """Use a trusted mount and digest from the harness, never from selection.

    The bounded helper walks from the broker's mount with dir_fd and
    O_NOFOLLOW. Return the verified snapshot, not a handle or authorization
    to reopen the selected path: reopening would introduce a race.
    """
    if not selected.is_native() or not selected.get_path() or not mount.is_absolute():
        raise OSError("Not a native Documents selection")
    root = Path(selected.get_path())
    try:
        relative = root.relative_to(mount)
    except ValueError:
        raise OSError("Outside Documents mount") from None
    if len(relative.parts) != 2 or ".." in relative.parts:
        raise OSError("Not a direct Documents directory grant")
    # The synthetic vault index is tiny; refuse unexpected large inputs
    # before any attempt at password work.
    index = read_file(mount, relative / META, 64 * 1024)
    if not compare_digest(sha256(index).digest(), expected_digest):
        raise OSError("Not the enrolled QA fixture")
    return index


class FakeSelection:
    def __init__(self, path, *, native=True):
        self._path = str(path)
        self._native = native

    def is_native(self):
        return self._native

    def get_path(self):
        return self._path


@pytest.fixture
def mapping(tmp_path):
    mount = tmp_path / "doc"
    selected = mount / "grant-id" / "fixture"
    selected.mkdir(parents=True)
    index = b"synthetic opaque index; no key and no real notes"
    (selected / META).write_bytes(index)
    return mount, selected, index, sha256(index).digest()


def test_verified_snapshot_not_path_authorization(mapping):
    mount, selected, index, digest = mapping
    assert read_pinned_fixture_index(FakeSelection(selected), mount, digest) == index
    (selected / META).write_bytes(b"new unrelated index")
    with pytest.raises(OSError, match="enrolled"):
        read_pinned_fixture_index(FakeSelection(selected), mount, digest)


def test_native_direct_grant_required(mapping, tmp_path):
    mount, selected, _, digest = mapping
    for result in (FakeSelection(selected, native=False), FakeSelection(tmp_path / "fixture"),
                   FakeSelection(mount), FakeSelection(selected / "..")):
        with pytest.raises(OSError):
            read_pinned_fixture_index(result, mount, digest)


def test_refuses_link_even_if_target_is_enrolled(mapping):
    mount, selected, _, digest = mapping
    alias = mount / "alias-id"
    alias.symlink_to(selected.parent, target_is_directory=True)
    with pytest.raises(OSError):
        read_pinned_fixture_index(FakeSelection(alias / selected.name), mount, digest)
    raw = selected / META
    renamed = raw.with_name("moved")
    raw.rename(renamed)
    raw.symlink_to(renamed.name)
    with pytest.raises(OSError):
        read_pinned_fixture_index(FakeSelection(selected), mount, digest)
