"""Native activity commands on throwaway libraries, including stale callbacks."""
import sys
from tempfile import TemporaryDirectory

from gnome_lifecycle_smoke import settle
from gnome_smoke import widget_descendants
from forest.gnome.library import LibraryFlow
from forest.gnome.activity import commands
from forest.gnome.transfers import commands as transfers
from forest.i18n import set_language, tr
from forest.vault.body import EXCHANGE_TYPES, list_exchanges
from gi.repository import Adw, Gio, Gtk


def verify(app, language, width, password=None):
    set_language(language)
    with TemporaryDirectory() as directory:
        flow = LibraryFlow(app)
        session = flow.session
        session.create(directory, password=password)
        key = session.create_contact("Test")
        flow.opened()
        w = flow.window
        reserved = {"<Primary>" + key for _, _, key in transfers(session.is_private)}
        for name, _, accel in commands():
            assert accel not in reserved, name
            assert app.get_actions_for_accel(accel) == ["win." + name]
        w.set_default_size(width, 294 if width == 360 else 680)
        w.present()
        settle()
        w._open_today_contact(key)
        assert w.contact_views.get_visible_child_name() == "profile"
        settle()
        ui = w.activity

        def command(name):
            action = w.lookup_action(name)
            assert action.get_enabled()
            action.activate(None)
            settle()
            return ui.dialog

        def submit(form):
            form.get_default_widget().emit("clicked")
            settle()

        assert w.profile_editor.options.get_mapped()
        assert ui.get_parent().get_next_sibling() is w.contact_switcher
        assert w.contact_switcher.get_homogeneous()
        def switch_bounds():
            ok, bounds = w.contact_switcher.compute_bounds(ui.get_parent().get_parent())
            assert ok and bounds.get_width() == ui.get_parent().get_width()
            return bounds.get_y()

        switch_y = switch_bounds()
        assert not ui.history.get_visible()
        ui.buttons[0].emit("clicked")
        settle()
        form = ui.dialog
        form.fields["date"].set_text("2027-02-29")
        submit(form)
        assert form.error.get_visible()
        form.fields["date"].set_text("2027-03-04")
        form.fields["occasion"].set_text("Phone")
        form.fields["note"].set_text("Lunch")
        submit(form)
        assert "2027-03-04 Phone Lunch" in session.load(key) == w.saved
        assert str(session._profile_person(key).field("last_contact")) == "2027-03-04"
        assert w.profile_editor.draft
        w.contact_views.set_visible_child_name("notes")
        settle()
        assert ui.get_mapped() and not w.followups.get_mapped()
        assert switch_bounds() == switch_y
        assert not w.profile_editor.options.get_mapped()
        assert all(button.get_mapped() for button in ui.buttons)
        ui.buttons[1].emit("clicked")
        settle()
        form = ui.dialog
        form.kind.set_selected(1)
        submit(form)
        assert form.error.get_visible()
        form.fields["item"].set_text("Tea & <cake>")
        form.fields["amount"].set_text("1234.56 EUR")
        form.fields["occasion"].set_text("Birthday")
        form.fields["note"].set_text("Thanks")
        submit(form)
        item, = list_exchanges(session.load(key))
        w.contact_views.set_visible_child_name("profile")
        settle()
        assert ui.rows.get_mapped() and w.followups.get_mapped()
        row = ui.rows.get_row_at_index(0)
        assert item.kind == EXCHANGE_TYPES[1] and tr(item.kind) in row.get_title()
        assert row.get_subtitle().splitlines() == [item.date, item.amount, "Birthday", "Thanks"]
        assert w.get_width() <= width and row.get_width() <= width
        for label in (*widget_descendants(ui), *widget_descendants(ui.history)):
            if isinstance(label, Gtk.Label) and label.get_mapped():
                assert not label.get_layout().is_ellipsized(), label.get_text()
                assert label.get_layout().get_pixel_size()[0] <= label.get_width() + 1, label.get_text()
        row.emit("activated")
        settle()
        form = ui.dialog
        assert form.fields["amount"].get_text() == "1234.56 EUR"
        form.kind.set_selected(0)
        form.fields["amount"].set_text("200 元")
        submit(form)
        before = session.load(key)
        item, = list_exchanges(before)
        assert item.amount == "200 元" and item.kind == EXCHANGE_TYPES[0]
        ui.delete(0)
        assert not list_exchanges(session.load(key))
        ui.toast.emit("button-clicked")
        settle()
        assert session.load(key) == before
        ui.delete(0)
        stale = ui.toast
        command("undo-exchange")
        assert session.load(key) == before
        form = command("log-contact")
        form.fields["note"].set_text("private")
        form.close()
        settle()
        assert not form.fields["note"].get_text()
        form = command("log-exchange")
        form.fields["item"].set_text("secret")
        if not password:
            path = session._profile_person(key).path
            path.write_bytes(path.read_bytes() + b"\nexternal\n")
            submit(form)
            assert form.error.get_visible() and path.read_bytes().endswith(b"external\n")
            assert "secret" not in session._profile_person(key).body
        w._lock(show_landing=False)
        stale.emit("button-clicked")
        submit(form)
        assert not ui.dialog and not ui.restore and not ui.rows.get_first_child()
        assert not any(field.get_text() for field in form.fields.values())
        assert not w.saved and not w.reader.get_text()
        w.destroy()
        session.close()


if __name__ == "__main__":
    sys.excepthook = lambda *args: (sys.__excepthook__(*args), sys.exit(1))
    app = Adw.Application(application_id="io.github.jasonl111.Forest.ActivitySmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-enable-animations", False)
    settings.set_property("gtk-decoration-layout", ":close")
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
    verify(app, "en", 960)
    settings.set_property("gtk-xft-dpi", 144 * 1024)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    verify(app, "zh", 360, "synthetic-password")
    verify(app, "en", 360)
