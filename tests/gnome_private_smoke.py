"""Opt-in encrypted GTK smoke; only opens a disposable synthetic vault.

Run from the checkout with the same interpreter providing PyGObject, GTK4,
libadwaita, PyYAML and Argon2id-capable cryptography:
  PYTHONPATH=src xvfb-run -a dbus-run-session -- python3 -B tests/gnome_private_smoke.py
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

from forest.gnome.library_adapter import LibraryAdapter
from forest.gnome.window import ForestWindow
from forest.vault.encrypted import PrivateLibrary
from gi.repository import Adw, Gio, GLib


KEY = "fixture"
ORIGINAL = "Synthetic encrypted contact note\n"
SAVED = "Updated synthetic contact note\n"
UNSAVED = "Discard this unsaved synthetic draft\n"
PASSWORD = "fixture-only-password-not-a-real-secret"


def read(buffer):
    return buffer.get_text(*buffer.get_bounds(), True)


def settle():
    context = GLib.MainContext.default()
    for _ in range(50):
        if not context.pending():
            break
        context.iteration(False)


def mount(app, directory):
    session = LibraryAdapter()
    session.open(directory, password=PASSWORD)
    assert session.is_private and session.is_open
    window = ForestWindow(app, session)
    window.present()
    settle()
    row, = window.rows
    window.list.emit("row-activated", row)
    assert window.key == KEY
    return window, session


def verify():
    app = Adw.Application(application_id="io.github.jasonl111.Forest.PrivateSmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    with TemporaryDirectory(prefix="forest-gtk-private-smoke-") as temp:
        directory = Path(temp) / "fixture"
        library = PrivateLibrary.create(directory, PASSWORD)
        try:
            person = library.create_person(KEY, "Synthetic Contact",
                                           [("location", "Synthetic village")])
            person.set_body(ORIGINAL)
            library.save(person)
        finally:
            library.lock()

        window, session = mount(app, directory)
        try:
            assert window.reader.get_text() == ORIGINAL
            assert window.contact_switcher.get_active_name() == "profile"
            window.contact_views.set_visible_child_name("notes")
            window.lookup_action("edit").activate(None)
            window.editor.get_buffer().set_text(SAVED)
            assert window.lookup_action("save").get_enabled()
            window.lookup_action("save").activate(None)
            assert window.reader.get_text() == SAVED

            # Verify through a freshly opened encrypted backend, not the
            # window's cache. No GUI step shares the verification object.
            reopened = PrivateLibrary.unlock(directory, PASSWORD)
            try:
                note, = reopened.scan().people
                assert note.body == SAVED
                assert note.field("location") == "Synthetic village"
            finally:
                reopened.lock()

            window.lookup_action("edit").activate(None)
            stale_buffer = window.editor.get_buffer()
            stale_buffer.set_text(UNSAVED)
            assert read(stale_buffer) == UNSAVED
            window.lookup_action("lock").activate(None)
            confirmation = window.get_visible_dialog()
            assert isinstance(confirmation, Adw.AlertDialog)
            confirmation.emit("response", "confirm")
            assert window.locked and session.is_locked and not session.is_open
            assert not window.pending and window.key is None
            assert not read(stale_buffer) and not stale_buffer.get_can_undo()
            assert not read(window.editor.get_buffer()) and not window.reader.get_text()
        finally:
            window.destroy()
            session.close()

        # Use a new session to verify the independent visible profile path.
        window, session = mount(app, directory)
        try:
            assert window.reader.get_text() == SAVED, "lock must not save a draft"
            window.contact_views.set_visible_child_name("profile")
            assert window.profile_view.get_first_child() is not None
            window.lookup_action("lock").activate(None)
            assert window.locked and session.is_locked
            assert window.profile_view.get_first_child() is None
            assert not window.reader.get_text()
        finally:
            window.destroy()
            session.close()

    from gnome_library_smoke import verify_flow
    verify_flow(app)
    print("GTK encrypted synthetic fixture: read, save, reopen and lock passed")


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("This synthetic smoke does not accept a library path.")
    verify()
