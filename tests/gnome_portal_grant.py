"""Test-only probe. Not installed in the Flatpak or in the desktop launcher."""
from contextlib import contextmanager, ExitStack
from pathlib import Path, PosixPath
import os
import sys

from forest.gnome.library_adapter import LibraryAdapter
from forest.vault.encrypted import PrivateLibrary
from forest.vault.files import read_file
from forest.vault.library import PEOPLE_DIR, TEMPLATE

NAME = "Forest-QA"
BEFORE = "Disposable portal note\n"
AFTER = "Saved through the grant\n"


class _Directory(PosixPath):
    """Open '.' beneath the held fd, even for O_NOFOLLOW directory opens."""

    def __fspath__(self):
        return str(self) + "/."

    def with_segments(self, *segments):
        # O_NOFOLLOW must apply to every regular child, including vault.meta.
        return Path(*segments)


class _FixtureLibrary(PrivateLibrary):
    def __init__(self, fd):
        # Never call resolve() on /proc/self/fd/N. It would turn the held
        # directory back into a name that another process could replace.
        self.root = _Directory("/proc/self/fd", str(fd))
        self.people_dir = self.root / PEOPLE_DIR
        self.template_path = self.root / TEMPLATE


@contextmanager
def fixture_session(mount, selected, expected_id, token, password):
    """The host supplies both the document ID and the random marker."""
    if (not expected_id or selected.relative_to(mount).parts != (expected_id, NAME)
            or expected_id in (".", "..") or not token):
        raise ValueError("Not the QA grant")
    with ExitStack() as lifetime:
        fd = None
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
        for part in (mount, expected_id, NAME):
            fd = os.open(part, flags, dir_fd=fd)
            lifetime.callback(os.close, fd)
        root = _Directory("/proc/self/fd", str(fd))
        if read_file(root, Path(".forest-qa"), 64) != token.encode("ascii"):
            raise ValueError("Wrong QA marker")
        if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
            raise PermissionError("Grant is not writable")
        session = LibraryAdapter()
        lifetime.callback(session.close)
        session._activate(_FixtureLibrary.unlock(fd, password))
        yield session


def exercise(app, session):
    from forest.gnome.window import ForestWindow
    from unittest.mock import patch

    window = ForestWindow(app, session)
    try:
        window.present()
        row, = window.rows
        window.list.emit("row-activated", row)
        assert window.reader.get_text() == BEFORE
        window._begin_edit()
        window.editor.get_buffer().set_text(AFTER)
        window._save()
        assert not window.pending and not window.editing
        window._begin_edit()
        window.editor.get_buffer().set_text("This must never reach the library")
        with patch.object(session, "save", side_effect=PermissionError), patch.object(window, "_toast") as toast:
            window._save()
            toast.assert_called_once()
            assert window.pending and window.editing
        window._lock()
        assert session.is_locked and not window.reader.get_text() and not window.pending
        assert not window.editor.get_buffer().get_char_count()
    finally:
        window.destroy()


def main():
    import json
    from forest.harden import disable_core_dumps
    disable_core_dumps()
    from forest import flatpak
    from forest.gnome.folder_picker import _document_mount, select_folder
    from forest.gnome.library import Adw, Gio, GLib, Gtk

    if not __debug__ or flatpak.app_id() != "io.github.jasonl111.Forest" or len(sys.argv) != 1:
        raise SystemExit("Run only via the QA harness")
    app = Adw.Application(application_id=flatpak.app_id(), flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    mount = _document_mount(Gio, GLib).resolve(strict=True)
    window = Adw.ApplicationWindow(application=app, title="Forest QA", default_width=440)
    window.set_content(Gtk.Label(label="Disposable QA folders only. Follow the terminal instructions."))
    window.present()
    for step in ("Cancel the chooser", "Choose the empty decoy", "Choose the encrypted fixture"):
        print(step, file=sys.stderr, flush=True)
        results = []
        loop = GLib.MainLoop()

        def done(path, error):
            results.append((path, error))
            loop.quit()

        select_folder(window, title=step, done=done)
        if not results:
            loop.run()
        (path, error), = results
        if error:
            raise RuntimeError("Portal failure")
        if step.startswith("Cancel"):
            assert path is None
        elif step.endswith("decoy"):
            assert path is not None
            print("DECOY", flush=True)
            expected = input()
            assert expected and path.relative_to(mount).parts == (expected, NAME)
        else:
            assert path is not None
            print("LOOKUP", flush=True)
            credentials = json.loads(input())
            with fixture_session(mount, path, **credentials) as session:
                exercise(app, session)
    window.destroy()


if __name__ == "__main__":
    main()
