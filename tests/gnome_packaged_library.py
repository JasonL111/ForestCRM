"""Exercise the installed GTK backend with disposable data under Xvfb."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
import os
import sys

from forest import flatpak
from forest.gnome.library import Adw, Gio, GLib, LibraryFlow, app_storage, native_folder
from forest.gnome.library_adapter import LibraryAdapter


def settle():
    context = GLib.MainContext.default()
    end = monotonic() + 0.5
    while monotonic() < end:
        context.iteration(False)
        sleep(0.002)


def verify(directory, sandbox):
    app = Adw.Application(application_id="io.github.jasonl111.Forest.PackageTest",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    flow = LibraryFlow(app, preview=False)
    flow.landing()
    settle()
    if sandbox:
        assert directory.parent == app_storage.root()
        for path in (directory.parent, directory.parent.parent, Path("/tmp")):
            try:
                native_folder(path)
            except PermissionError:
                continue
            raise AssertionError("External storage accepted")
        flow.choose("private")
        settle()
        dialog = flow.window.get_visible_dialog()
        dialog.get_focus().set_text(directory.name)
        dialog.get_default_widget().emit("clicked")
        settle()
    else:
        flow.selected("private", directory)
    password = "disposable packaging test"
    dialog = flow.window.get_visible_dialog()
    for entry in dialog.rows:
        entry.set_text(password)
    dialog.get_default_widget().emit("clicked")
    settle()
    session = flow.session
    assert session.is_private and session.is_open
    key = session.create_contact("Example")
    session.contacts()
    session.load(key)
    session.save(key, "Saved fixture\n")
    flow.secure()
    assert session.is_locked
    if sandbox:
        flow.leave()
        flow.choose("open")
        settle()
        dialog = flow.window.get_visible_dialog()
        def rows(widget):
            if isinstance(widget, Adw.ActionRow):
                yield widget
            for child in widget:
                yield from rows(child)
        row = next(row for row in rows(dialog.get_child()) if row.get_title() == directory.name)
        row.emit("activated")
        settle()
        prompt = flow.window.get_visible_dialog()
        prompt.rows[0].set_text(password)
        prompt.get_default_widget().emit("clicked")
        settle()
        assert session.is_open and session.is_private
    session.close()
    other = LibraryAdapter()
    other.open_private(directory, password)
    other.contacts()
    assert other.load(key) == "Saved fixture\n"
    other.close()
    flow.window.destroy()


with ExitStack() as stack:
    sandbox = os.path.lexists("/.flatpak-info")
    if "simulate" in sys.argv:
        assert not sandbox
        sandbox = True
        base = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(flatpak, "app_dir", return_value=base))
        stack.enter_context(patch.object(flatpak, "app_id", return_value="io.github.jasonl111.Forest"))
        original = os.path.lexists
        stack.enter_context(patch.object(os.path, "lexists", lambda p: p == "/.flatpak-info" or original(p)))
    directory = stack.enter_context(TemporaryDirectory(dir=app_storage.root() if sandbox else None))
    verify(Path(directory), sandbox)
print("Packaged GTK library create, save, lock and independent reopen passed")
