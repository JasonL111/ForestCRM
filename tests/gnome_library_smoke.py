"""Library flow with native file dialogs and synthetic chooser replies. No live portal or real data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from forest.gnome import library
from forest.gnome.library import Adw, Gio, GLib, Gtk, LibraryFlow, PasswordDialog
from forest.i18n import tr
from forest.vault import Library
from forest.vault.encrypted import PrivateLibrary


def verify_native_pickers(flow, directory):
    from gnome_smoke import settle_frames, widget_descendants

    def click(label):
        button = next(w for w in widget_descendants(flow.window)
                      if isinstance(w, Gtk.Button) and w.get_label() == label)
        button.emit("clicked")
        settle_frames()

    def chooser(action):
        dialog, = [w for w in Gtk.Window.list_toplevels()
                   if isinstance(w, Gtk.FileChooserDialog) and w.get_mapped()]
        assert dialog.get_transient_for() == flow.window and dialog.get_modal()
        assert dialog.get_action() == action
        return dialog

    # A denied desktop portal can leave Gtk.FileDialog pending indefinitely.
    # Exercise the real buttons in order so a stuck request blocks the next.
    folder = Gtk.FileChooserAction.SELECT_FOLDER
    with patch.object(Gtk, "FileDialog", side_effect=AssertionError("Unexpected portal request")):
        for label, action in ((tr("打开资料库…"), folder),
                              (tr("导入加密副本…"), Gtk.FileChooserAction.OPEN),
                              (tr("普通资料库"), folder), (tr("加密资料库"), folder)):
            if label in (tr("普通资料库"), tr("加密资料库")):
                click(tr("新建资料库…"))
            click(label)
            chooser(action).close()
            settle_frames()
            assert flow.request is None and flow.transfer is None

        click(tr("打开资料库…"))
        pending = chooser(folder)
        flow.secure()
        assert not pending.get_mapped() and flow.request is None

        click(tr("新建资料库…"))
        click(tr("普通资料库"))
        dialog = chooser(folder)
        target = Gio.File.new_for_path(str(directory))
        dialog.set_current_folder(target)
        settle_frames()
        assert dialog.get_file().equal(target)
        dialog.response(Gtk.ResponseType.ACCEPT)
        settle_frames()
        assert flow.session.is_open and Library(directory).is_library()
        flow.window.lookup_action("copy-export").activate(None)
        settle_frames()
        save = chooser(Gtk.FileChooserAction.SAVE)
        assert save.get_current_name() == "Forest.forest"
        flow.secure()
        assert flow.session.is_locked and not save.get_mapped() and flow.transfer is None
        flow.leave()


def verify_flow(app):
    password = "fictional fixture password"
    changed = "other fictional password"
    flow = LibraryFlow(app)
    flow.landing()

    def submit(*values):
        dialog = flow.window.get_visible_dialog()
        assert isinstance(dialog, PasswordDialog)
        for row, value in zip(dialog.rows, values, strict=True):
            row.set_text(value)
        dialog.get_default_widget().emit("clicked")
        return dialog

    with TemporaryDirectory() as directory:
        plain, private, empty = (Path(directory) / p for p in ("plain", "private", "empty"))
        for path in plain, private, empty:
            path.mkdir()
        native = Path(directory) / "native"
        native.mkdir()
        verify_native_pickers(flow, native)
        with patch.object(library, "select_folder") as picker:
            flow.choose("open")
            picker.call_args.kwargs["done"](None, None)
            flow.selected("open", empty)
            assert not flow.session.is_open
            with patch.object(library.os.path, "lexists", return_value=True):
                flow.selected("plain", empty)
            assert not list(empty.iterdir())
            flow.selected("plain", plain)
            assert flow.session.is_open and not flow.session.is_private
            source = Library(plain)
            person = source.create_person("fixture", "Fixture")
            person.set_body("Saved fixture\n")
            source.save(person)
            flow.password()
            confirm = flow.window.get_visible_dialog()
            assert isinstance(confirm, Adw.AlertDialog)
            confirm.emit("response", "confirm")
            confirm.force_close()
            picker.call_args.kwargs["done"](private, None)
            assert submit(password, changed).rows[-1].has_css_class("error")
            assert not list(private.iterdir())
            submit(password, password)
            assert flow.session.is_private and source.is_library()
            flow.password()
            assert submit("wrong password", changed, changed).error.get_label() == tr("当前密码不对，请重试。")
            submit(password, changed, changed)
            flow.window.lookup_action("lock").activate(None)
            assert flow.session.is_locked
            flow.unlock()
            assert submit(password).error.get_label() == tr("密码不对，请重试。")
            submit(changed)
            assert flow.session.is_open
            window = flow.window
            window.list.emit("row-activated", window.rows[0])
            assert window.reader.get_text() == "Saved fixture\n"
            window._begin_edit()
            window.editor.get_buffer().set_text("Discard fixture")
            with patch.object(flow.session, "save", side_effect=PermissionError()), \
                    patch.object(window, "_toast") as toast:
                window._save()
                toast.assert_called_once()
                assert window.pending and window.editing
            window.capture_preview.draft.get_buffer().set_text("Hidden draft")
            window.assistant_preview.question.get_buffer().set_text("Hidden question")
            flow.password()
            dialog = window.get_visible_dialog()
            dialog.rows[0].set_text(changed)
            with patch.object(app, "get_property", return_value=True):
                flow.screen_changed(app)
            assert flow.session.is_locked and not window.pending and not window.reader.get_text()
            assert not dialog.rows[0].get_text()
            assert not window.capture_preview.draft.get_buffer().get_char_count()
            assert not window.assistant_preview.question.get_buffer().get_char_count()
            flow.leave()
            assert private in flow.recent
            flow.choose("open")
            late = picker.call_args.kwargs["done"]
            flow.secure()
            late(private, None)
            assert not flow.session.is_open and not flow.window.get_visible_dialog()
            flow.selected("open", private)
            submit(changed)
            assert flow.session.is_private
            GLib.source_remove(flow.timer)
            flow.idle()
            assert flow.session.is_locked
            flow.leave()
            flow.selected("private", empty)
            submit(password, password)
            assert flow.session.is_private
            flow.leave()
            reopened = PrivateLibrary.unlock(private, changed)
            assert reopened.scan().people[0].body == "Saved fixture\n"
            reopened.lock()
            GLib.source_remove(flow.timer)
            flow.window.destroy()
    print("GTK library flow with synthetic folder replies passed")


if __name__ == "__main__":
    app = Adw.Application(application_id="io.github.jasonl111.Forest.LibrarySmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    verify_flow(app)
