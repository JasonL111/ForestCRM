"""Exercise the native profile editor with a disposable library."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from forest import settings as preferences
from forest.gnome.window import ForestWindow
from forest.gnome.library_adapter import LibraryAdapter
from forest.gnome import profile_avatar as photos
from forest.i18n import set_language, tr
from forest.important_dates import ImportantDate
from forest.vault import Library
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk
from gnome_smoke import capture


def settle():
    until = monotonic() + .16
    while monotonic() < until:
        GLib.MainContext.default().iteration(False)
        sleep(.001)


def widgets(root, kind):
    if isinstance(root, kind):
        yield root
    child = root.get_first_child()
    while child:
        yield from widgets(child, kind)
        child = child.get_next_sibling()


def confirm(editor):
    settle()
    assert editor.dialog.get_mapped()
    editor.dialog.get_default_widget().emit("clicked")
    deadline = monotonic() + 3
    while editor.dialog is not None and monotonic() < deadline:
        settle()
    assert editor.dialog is None


def exercise(app, path, language, width):
    set_language(language)
    (path / "people").mkdir(parents=True)
    library = Library(path)
    person = library.create_person("fixture", "Example", [("location", "Paris")])
    person.set("important_dates", ["opaque"])
    person.set("language", "zh, en")
    person.set("hometown", "合肥")
    person.set("org", "原单位")
    person.set("email", "longaddress" * 12 + "@example.org")
    person.set("tags", ["one,two", "three"])
    person.set_body("Original\n")
    library.save(person)
    session = LibraryAdapter()
    session.open(path)
    with patch.object(preferences, "load", return_value=preferences.Settings(ui_language=language)):
        win = ForestWindow(app, session)
    win.set_default_size(width, 294 if width == 360 else 680)
    win.present()
    settle()
    win._activate(win.list, win.rows[0])
    assert win.contact_views.get_visible_child_name() == "profile"
    settle()
    editor = win.profile_editor
    view = win.profile_view
    assert editor.draft and view.get_mapped()
    def edit_work(role, org):
        assert editor.edit_work.get_mapped()
        assert Gtk.test_accessible_has_property(editor.edit_work, Gtk.AccessibleProperty.DESCRIPTION)
        editor.edit_work.emit("clicked")
        settle()
        job, company = widgets(editor.dialog, Adw.EntryRow)
        assert job.get_title() == tr("职位") and company.get_title() == tr("单位")
        assert company.get_text() == editor.draft.fields.get("org", "")
        job.set_text(role)
        company.set_text(org)
        confirm(editor)

    assert win.identity_subtitle.get_text() == "原单位"
    edit_work("Designer", "青山")
    assert win.identity_subtitle.get_text() == "Designer · 青山"
    assert not win.contact_switcher.get_sensitive() and win.pending
    assert library.load(person.path).field("org") == "原单位"
    assert editor.key_pressed(None, Gdk.KEY_Escape, 0, 0)
    assert win.identity_subtitle.get_text() == "原单位" and not win.pending
    edit_work("Designer", "青山")
    win.save_action.activate(None)
    assert not win.pending and win.rows[0].get_subtitle() == "Designer · 青山"
    assert library.load(person.path).field("role") == "Designer"
    win.search.set_text("青山")
    win._filter()
    assert win.rows[0].get_visible()
    edit_work("", "")
    win.save_action.activate(None)
    assert not win.identity_subtitle.get_visible() and not win.rows[0].get_visible()
    assert not library.load(person.path).doc.has("org")
    win.search.set_text("")
    win._filter()
    edit_work("", "Green Hill")
    win.save_action.activate(None)
    assert win.identity_subtitle.get_text() == "Green Hill"
    assert library.load(person.path).field("org") == "Green Hill"
    row = next(r for r in widgets(view, Adw.EntryRow) if r.get_title() == tr("现居地"))
    assert Gtk.test_accessible_has_property(row, Gtk.AccessibleProperty.LABEL)
    remove = next(b for b in widgets(row, Gtk.Button) if b.get_icon_name() == "user-trash-symbolic")
    assert not remove.get_visible() and not editor.reset.get_visible()
    assert row.grab_focus()
    settle()
    assert remove.get_mapped() and remove.grab_focus()
    assert remove.get_visible()
    assert win.contact_switcher.grab_focus()
    settle()
    assert not remove.get_visible()

    def shown(text):
        return [label for label in widgets(view, Gtk.Label)
                if label.get_mapped() and label.get_wrap() and label.get_text() == text]

    assert not any(shown(value) for value in ("zh, en", "合肥", "Paris"))
    deadline = monotonic() + 2
    while not shown(person.field("email")) and monotonic() < deadline:
        settle()
    assert len(shown(person.field("email"))) == 1
    if width == 960:
        capture(win, f"profile-{language}-{width}-fields.png")
    # Check both directions without reopening the profile or editing the value.
    if width == 960:
        # Make it wider than the narrow field with the actual system font.
        row.set_text("1234567890" * 2)
        settle()
        assert not shown(row.get_text())
        win.set_default_size(360, 640)
        settle()
        assert len(shown(row.get_text())) == 1
        win.set_default_size(width, 680)
        settle()
        assert not shown(row.get_text())
    row.set_text("LongValue" * 40)
    settle()
    assert len(shown(row.get_text())) == 1
    assert view.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= 324
    assert win.pending and win.save_action.get_enabled() and editor.reset.get_visible()
    for name in ("log-contact", "log-exchange", "add-task", "postpone-contact"):
        assert not win.lookup_action(name).get_enabled()
    assert win.overlay.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= win.get_width()
    row.set_text("合肥")
    settle()
    assert not shown("合肥")
    assert editor.key_pressed(None, Gdk.KEY_Escape, 0, 0)
    assert not row.get_text()
    assert not win.pending and editor.draft.fields["location"] == "Paris"
    editor.add_field()
    settle()
    name, value = widgets(editor.dialog, Adw.EntryRow)
    value.set_text("Alias")
    confirm(editor)
    assert editor.draft.fields["aliases"] == "Alias"
    editor.delete_field("location")
    assert editor.key_pressed(None, Gdk.KEY_z, 0, Gdk.ModifierType.ALT_MASK)
    assert editor.draft.fields["location"] == "Paris"
    assert editor.options.activate_action("profile.date", None)
    settle()
    next(widgets(editor.dialog, Adw.EntryRow)).set_text("Event")
    next(widgets(editor.dialog, Adw.ComboRow)).set_selected(3)
    next(widgets(editor.dialog, Adw.SpinRow)).set_value(7)
    confirm(editor)
    editor.edit_date(1)
    title, day = widgets(editor.dialog, Adw.EntryRow)
    title.set_text("Updated")
    day.set_text("2028-02-29")
    confirm(editor)
    editor.delete_date(1)
    editor.toast.emit("button-clicked")
    assert len(editor.draft.records) == 2
    win.save_action.activate(None)
    assert not win.pending
    saved = library.load(person.path)
    assert saved.body == "Original\n" and saved.tags == ["one,two", "three"]
    assert saved.aliases == ["Alias"]
    raw, event = saved.doc.get("important_dates")
    item = ImportantDate.decode(event)
    assert item.date.isoformat() == "2028-02-29"
    assert raw == "opaque" and (item.title, item.repeat, item.lead) == ("Updated", "yearly", 7)
    pix = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 500, 300)
    pix.fill(0x336699ff)
    source = path / "sample.png"
    pix.savev(str(source), "png", [], [])
    editor.pick()
    settle()
    chooser, = [w for w in Gtk.Window.list_toplevels()
                if isinstance(w, Gtk.FileChooserDialog) and w.get_mapped()]
    assert chooser.get_filter().get_name() == tr("JPEG 或 PNG 图片")
    target = Gio.File.new_for_path(str(source))
    chooser.set_file(target)
    deadline = monotonic() + 3
    while monotonic() < deadline:
        settle()
        selected = chooser.get_file()
        if selected and selected.equal(target):
            break
    assert chooser.get_file().equal(target)
    chooser.response(Gtk.ResponseType.ACCEPT)
    settle()
    zoom, horizontal, vertical = widgets(editor.dialog, Gtk.Scale)
    zoom.set_value(2)
    vertical.set_value(1)
    confirm(editor)
    data = library.read_avatar("fixture")
    assert photos.decode(data, stored=True).get_width() == 256
    editor.remove_avatar()
    assert library.read_avatar("fixture") is None
    editor.undo()
    assert library.read_avatar("fixture") == data
    editor.delete_date(1)
    editor.delete_field("location")
    win.save_action.activate(None)
    assert not win.pending
    assert not library.load(person.path).doc.has("location")
    editor.help()
    confirm(editor)
    other = library.load(person.path)
    other.set("location", "External edit")
    library.save(other)
    editor.delete_field("aliases")
    win.save_action.activate(None)
    assert win.pending and editor.draft.dirty
    assert library.load(person.path).field("location") == "External edit"
    assert session.profile_draft("fixture").fields["aliases"] == "Alias"
    editor.edit_date()
    stale_field = next(widgets(editor.dialog, Adw.EntryRow))
    stale_field.set_text("Private draft")
    stale = editor.request = Gio.Cancellable()
    win._lock()
    assert win.locked and not win.pending and not editor.draft and not editor.restore
    assert not view.get_first_child() and not win.identity_avatar.get_custom_image()
    assert not editor.dialog and stale.is_cancelled() and not stale_field.get_text()
    editor.picked(None, None, stale)
    win.destroy()
    session.close()


if __name__ == "__main__":
    app = Adw.Application(application_id="io.github.jasonl111.Forest.ProfileSmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-enable-animations", False)
    settings.set_property("gtk-xft-dpi", 144 * 1024)
    with TemporaryDirectory() as temp:
        for language, width in (("en", 360), ("zh", 360), ("en", 960), ("zh", 960)):
            style = Adw.StyleManager.get_default()
            style.set_color_scheme(Adw.ColorScheme.FORCE_DARK if language == "zh"
                                   else Adw.ColorScheme.FORCE_LIGHT)
            exercise(app, Path(temp) / f"{language}{width}", language, width)
    print("GNOME profile smoke passed")
