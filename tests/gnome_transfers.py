"""Exercise G09 with synthetic picker replies and disposable libraries."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from forest.gnome.library import Adw, Gio, GLib, Gtk, LibraryFlow
from forest.gnome import transfers
from forest.i18n import tr
from forest.vault import Library, batch


def wait(condition):
    deadline = monotonic() + 20
    while not condition():
        assert monotonic() < deadline
        GLib.MainContext.default().iteration(False)
        sleep(.002)


def children(widget):
    child = widget.get_first_child()
    while child:
        yield child
        yield from children(child)
        child = child.get_next_sibling()


def verify(app, root):
    flow = LibraryFlow(app)
    flow.landing()
    folder = root / "library"
    folder.mkdir()
    flow.selected("plain", folder)
    lib = Library(folder)
    lib.create_person("existing", "Ada")
    source = root / "contacts.csv"
    source.write_text("Name,Email\nAda,a@example.org\nBill,b@example.org\nChris,c@example.org\n")
    password = "fixture password"
    archive = root / "copy.forest"
    dest = root / "restored"
    dest.mkdir()

    def pick(name, *paths):
        with patch("forest.gnome.file_dialog.requires_portal", return_value=True), \
                patch.object(Gtk, "FileDialog") as picker:
            flow.window.lookup_action(name).activate(None)
            job = flow.transfer
            assert job
            for path in paths:
                method = picker.return_value.method_calls[-1][0]
                callback = picker.return_value.method_calls[-1].args[-1]
                finish = getattr(picker.return_value, method + "_finish")
                if path:
                    finish.return_value = Gio.File.new_for_path(str(path))
                else:
                    finish.side_effect = GLib.Error.new_literal(
                        Gtk.DialogError.quark(), "dismissed", Gtk.DialogError.DISMISSED)
                callback(picker.return_value, None)
            return job

    def submit(job):
        job.dialog.get_default_widget().emit("clicked")

    def complete():
        wait(lambda: flow.transfer is None and not flow.window.get_visible_dialog())

    pick("contacts-import", None)
    pick("copy-export", None)
    pick("copy-import", source, None)
    assert not flow.transfer and not archive.exists() and not list(dest.iterdir())
    job = pick("contacts-import", source)
    wait(lambda: job.data is not None)
    choices = [w for w in children(job.body) if isinstance(w, Gtk.DropDown)]
    assert [w.get_selected() for w in choices] == [0, 1, 1]
    choices[0].set_selected(2)
    submit(job)
    complete()
    assert len(flow.window.rows) == 3
    assert lib.load(lib.people_dir / "existing.md").emails == ["a@example.org"]

    job = pick("copy-export", archive)
    accept = job.dialog.get_default_widget()
    cancel = accept.get_next_sibling()
    wait(lambda: accept.get_width() > 0)
    assert accept.has_css_class("suggested-action") and not accept.has_css_class("pill")
    assert cancel.get_label() == tr("取消") and not cancel.has_css_class("pill")
    assert accept.get_width() == cancel.get_width() and accept.get_height() == cancel.get_height()
    job.rows[0].set_text(password)
    submit(job)
    assert not archive.exists()
    job.rows[1].set_text(password)
    submit(job)
    complete()
    assert archive.is_file()
    for value in ("incorrect password", password):
        job = pick("copy-import", archive, dest)
        job.rows[0].set_text(value)
        assert job.dialog.get_default_widget().get_label() == tr("取消")
        job.dialog.get_default_widget().get_prev_sibling().emit("clicked")
        complete()
        if value != password:
            assert not list(dest.iterdir())
    assert len(Library(dest).scan().people) == 3

    source.write_text("Name,Email\nDave,d@example.org\nEva,e@example.org\n")
    job = pick("contacts-import", source)
    wait(lambda: job.data is not None)
    labels = job.labels.copy()
    flow.secure()
    assert flow.session.is_locked and job.data is None and all(not l.get_label() for l in labels)
    flow.unlock()

    # Interrupt after the first filesystem write. Failure of the next write
    # must roll the entire batch back, and no late result may reach the UI.
    entered, resume, finished = Event(), Event(), Event()
    create = batch.atomic_create
    save = batch.save

    def interrupt(path, *args):
        if path.suffix == ".md" and entered.is_set():
            raise PermissionError
        create(path, *args)
        if path.suffix == ".md":
            entered.set()
            assert resume.wait(10)

    def observe(*args):
        try:
            save(*args)
        finally:
            finished.set()

    with patch.object(batch, "atomic_create", interrupt), patch.object(batch, "save", observe):
        job = pick("contacts-import", source)
        wait(lambda: job.data is not None)
        submit(job)
        wait(entered.is_set)
        flow.secure()
        resume.set()
        wait(lambda: finished.is_set() and not flow.writing)
        assert not batch.pending(lib) and len(lib.scan().people) == 3
        assert flow.session.is_locked and flow.transfer is None
    flow.unlock()
    job = pick("copy-export", root / "late.forest")
    row = job.rows[0]
    row.set_text(password)
    flow.secure()
    assert not row.get_text() and not (root / "late.forest").exists()
    flow.leave()
    private = root / "private"
    private.mkdir()
    flow.session.create(private, password=password)
    flow.opened()
    source = root / "contacts.vcf"
    source.write_text("".join(f"BEGIN:VCARD\nVERSION:3.0\nFN:{name}\nEND:VCARD\n"
                              for name in ("Dave", "Eva")))
    job = pick("contacts-import", source)
    wait(lambda: job.data is not None)
    submit(job)
    complete()
    assert len(flow.window.rows) == 2
    private_copy = root / "private.forest"
    job = pick("copy-export", private_copy)
    for row in job.rows:
        row.set_text(password)
    submit(job)
    complete()
    assert len([name for name in transfers.vc.inspect(private_copy, password) if name.endswith(".md")]) == 2
    output = root / "plain"
    output.mkdir()
    job = pick("plain-export", output)
    submit(job)
    complete()
    assert not list(output.iterdir())
    job = pick("plain-export", output)
    job.dialog.get_default_widget().get_prev_sibling().emit("clicked")
    complete()
    assert len(Library(output).scan().people) == 2
    flow.leave()
    GLib.source_remove(flow.timer)
    flow.window.destroy()


if __name__ == "__main__":
    app = Adw.Application(application_id="io.github.jasonl111.Forest.Transfers",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    with TemporaryDirectory() as directory:
        verify(app, Path(directory))
    print("GNOME transfer smoke passed")
