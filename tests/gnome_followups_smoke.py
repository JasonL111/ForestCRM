"""G08: disposable real libraries and a private test double for the Email portal."""
from datetime import date
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from gnome_lifecycle_smoke import settle
from gnome_smoke import widget_descendants
from forest import today, settings as preferences
from forest.gnome import email_portal
from forest.gnome.library import LibraryFlow
from forest.gnome.window import ForestWindow
from forest.i18n import set_language, tr
from gi.repository import Adw, Gio, GLib, Gtk


class Portal:
    def __init__(self):
        self.calls = []
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.service = self.bus.get_unique_name()
        info = Gio.DBusNodeInfo.new_for_xml("""
            <node><interface name="org.freedesktop.portal.Email">
            <method name="ComposeEmail">
            <arg type="s" direction="in"/><arg type="a{sv}" direction="in"/>
            <arg type="o" direction="out"/></method></interface></node>""")
        self.registration = self.bus.register_object(email_portal.PATH, info.interfaces[0], self.call)

    def call(self, bus, sender, path, interface, method, params, invocation):
        assert method == "ComposeEmail"
        _, options = params.unpack()
        self.calls.append(options)
        self.path = (email_portal.PATH + "/request/" + sender[1:].replace(".", "_")
                     + "/" + options["handle_token"])
        invocation.return_value(GLib.Variant("(o)", (self.path,)))

    def respond(self, code):
        self.bus.emit_signal(None, self.path, email_portal.REQUEST, "Response",
                             GLib.Variant("(ua{sv})", (code, {})))
        settle()


def find(root, cls):
    return next(w for w in widget_descendants(root) if isinstance(w, cls))


@patch.dict("os.environ", XDG_CURRENT_DESKTOP="GNOME", KDE_FULL_SESSION="false")
def verify(app, portal, width, lang, password=None):
    set_language(lang)
    day = date(2027, 3, 4)
    with TemporaryDirectory() as directory:
        flow = LibraryFlow(app)
        session = flow.session
        session.create(directory, password=password)
        key = session.create_contact("Test")
        other = session.create_contact("Other")
        session.contacts()
        library = session._active()

        def read_other():
            return library.load(session._paths[other])

        person = read_other()
        person.set("email", "other@example.org")
        person.set("next_contact", day.isoformat())
        person.set("next_reason", "Call")
        person.set("birthday", "1990-03-04")
        person.set("dates_done", ["2020-01-01 Keep"])
        person.add_task("Review")
        library.save(person)
        with patch.object(preferences, "load", return_value=preferences.Settings(ui_language=lang)):
            flow.window = w = ForestWindow(app, session, today=lambda: day, library_flow=flow)
        w.set_default_size(width, 294 if width == 360 else 680)
        w.present()
        settle()
        w._open_today_contact(other)
        settle()
        adjustment = w.stack.get_child_by_name("note").get_vadjustment()
        adjustment.set_value(adjustment.get_upper())
        if width == 360:
            assert adjustment.get_value() > 0
        w._open_today_contact(key)
        settle()
        assert adjustment.get_value() == 0
        assert w.contact_views.get_visible_child_name() == "profile"
        assert w.followups.get_mapped()
        settle()
        ui = w.followups

        def command(name):
            action = w.lookup_action(name)
            assert action.get_enabled()
            action.activate(None)
            settle()
            return w.assistant_preview.mail_dialog if name == "compose-mail" else ui.dialog

        def submit(form):
            form.get_default_widget().emit("clicked")
            settle()

        add = ui.section.get_header_suffix()
        assert add.get_mapped() and add.get_action_name() == "win.add-task"
        add.emit("clicked")
        settle()
        form = ui.dialog
        submit(form)
        assert form.message.get_visible()
        form.fields["title"].set_text("Book tickets")
        picker = find(form.fields["date"], Gtk.MenuButton)
        picker.popup()
        settle()
        calendar = find(picker.get_popover(), Gtk.Calendar)
        calendar.select_day(GLib.DateTime.new_local(2027, 3, 5, 12, 0, 0))
        settle()
        assert form.fields["date"].get_text() == "2027-03-05"
        assert w.get_width() <= width
        submit(form)
        assert ui.selected().tasks()[0].due == date(2027, 3, 5)
        for label in widget_descendants(ui):
            if isinstance(label, Gtk.Label) and label.get_mapped():
                assert not label.get_layout().is_ellipsized(), label.get_text()
                assert label.get_layout().get_pixel_size()[0] <= label.get_width() + 1, label.get_text()
        check = find(ui.rows.get_row_at_index(0), Gtk.CheckButton)
        check.set_active(True)
        settle()
        assert ui.selected().tasks()[0].done
        find(ui.rows.get_row_at_index(0), Gtk.CheckButton).set_active(False)
        settle()
        before = w.saved
        ui.delete(ui.selected().tasks()[0])
        assert not ui.selected().tasks()
        old_toast = ui.toast
        old_toast.emit("button-clicked")
        settle()
        assert w.saved == before == session.load(key)
        form = command("postpone-contact")
        form.fields["date"].set_text(day.isoformat())
        submit(form)
        assert form.message.get_visible()
        form.fields["date"].set_text("2027-05-15")
        submit(form)
        assert ui.selected().date("next_contact") == date(2027, 5, 15)
        w.views.set_visible_child_name("today")
        settle()

        def action(title, label):
            row = next(r for r in widget_descendants(w.today_view.groups)
                       if isinstance(r, Adw.ActionRow) and r.get_title() == title)
            menu = find(row, Gtk.MenuButton)
            menu.popup()
            settle()
            buttons = menu.get_popover().get_child()
            next(b for b in widget_descendants(buttons)
                 if isinstance(b, Gtk.Button) and b.get_label() == label).emit("clicked")
            settle()

        action("Review", tr("推迟提醒"))
        submit(ui.dialog)
        assert read_other().tasks()[0].due == date(2027, 3, 5)
        action("Review", tr("标记完成"))
        assert read_other().tasks()[0].done
        action(tr("生日"), tr("标记完成"))
        assert today.marks(read_other(), today.DATES_DONE) == ["2020-01-01 Keep", "2027-03-04 生日"]
        action("Call", tr("推迟提醒"))
        submit(ui.dialog)
        person = read_other()
        assert person.date("next_contact") == date(2027, 3, 5)
        assert person.field("next_reason") == "Call" and not person.field("last_contact")
        assert w.saved == before and ui.selected().stem == key
        action("Book tickets", tr("标记完成"))
        assert ui.selected().tasks()[0].done and w.saved == session.load(key)
        action(tr("计划联系"), tr("标记完成"))
        ui.dialog.close()
        settle()
        assert read_other().field("next_reason") == "Call"
        action(tr("计划联系"), tr("标记完成"))
        submit(ui.dialog)
        assert read_other().date("last_contact") == day and not read_other().field("next_reason")
        w.views.set_visible_child_name("contacts")
        settle()
        assert not w.lookup_action("compose-mail").get_enabled()
        w.views.set_visible_child_name("assistant")
        settle()
        assistant = w.assistant_preview
        assert not assistant.manual.get_visible()
        assistant.mode.set_selected(assistant.tasks.index("email"))
        settle()
        assert assistant.manual.get_mapped()
        assert not hasattr(assistant, "mail_language")
        with patch.dict("os.environ", XDG_CURRENT_DESKTOP="KDE"):
            form = command("compose-mail")
            assert form.use_link and form.button.get_mapped()
            assert not form.button.get_ancestor(Gtk.ScrolledWindow)
            with patch.object(Gio.AppInfo, "get_default_for_uri_scheme") as handler:
                form.fields["to"].set_text("test@example.org")
                form.editor.get_buffer().set_text("A & B")
                submit(form)
                handler.return_value.launch_uris.assert_called_once_with(
                    ["mailto:test@example.org?body=A%20%26%20B"], None)
                assert not assistant.mail_dialog
            with patch("forest.gnome.followup_forms.requires_portal", return_value=True):
                form = command("compose-mail")
                assert not form.use_link
                form.close()
                settle()
        form = command("compose-mail")
        assert not form.fields["to"].get_text()
        form.close()
        settle()
        assistant.change_reference(other, True)
        assistant.change_reference(key, True)
        form = command("compose-mail")
        assert not form.fields["to"].get_text()
        form.close()
        settle()
        assistant.change_reference(key, False)
        form = command("compose-mail")
        assert form.fields["to"].get_text() == "other@example.org"
        assert ui.selected().stem == key
        form.fields["to"].set_text("bad?address")
        submit(form)
        assert form.message.get_visible() and not form.request
        form.fields["to"].set_text("test@example.org")
        form.fields["subject"].set_text("Hello")
        form.editor.get_buffer().set_text("A & B")
        with patch.object(email_portal, "SERVICE", "org.example.Forest.Missing"):
            submit(form)
            assert not form.request and form.button.get_sensitive()
            assert form.editor.get_buffer().props.text == "A & B"
            assert form.use_link
            with patch.object(Gio.AppInfo, "get_default_for_uri_scheme") as handler:
                form.fields["to"].set_text("bad?address")
                submit(form)
                handler.assert_not_called()
                form.fields["to"].set_text("test@example.org")
                handler.return_value.launch_uris.return_value = False
                submit(form)
                handler.assert_called_once_with("mailto")
                handler.return_value.launch_uris.assert_called_once_with(
                    ["mailto:test@example.org?subject=Hello&body=A%20%26%20B"], None)
                assert form.editor.get_buffer().props.text == "A & B"
        form.close()
        settle()
        form = command("compose-mail")
        form.fields["to"].set_text("test@example.org")
        form.editor.get_buffer().set_text("A & B")
        with patch.object(email_portal, "SERVICE", portal.service):
            submit(form)
            assert form.request and portal.calls[-1]["addresses"] == ["test@example.org"]
            assert portal.calls[-1]["body"] == "A & B"
            portal.respond(2)
            assert not form.request and form.button.get_sensitive()
            form.close()
            settle()
            form = command("compose-mail")
            submit(form)
            portal.respond(0)
            assert not assistant.mail_dialog and not form.editor.get_buffer().props.text
            form = command("compose-mail")
            form.editor.get_buffer().set_text("private")
            old_buffer = form.editor.get_buffer()
            submit(form)
            assert form.request
            w._lock(show_landing=False)
            portal.respond(0)
            old_toast.emit("button-clicked")
            assert not form.request and not form.editor.get_buffer().props.text
            assert not old_buffer.props.text and not old_buffer.get_can_undo()
            assert not ui.dialog and not ui.restore and not ui.rows.get_first_child()
            assert not w.today_view.groups.get_first_child() and not w.saved
        w.destroy()
        session.close()


if __name__ == "__main__":
    sys.excepthook = lambda *args: (sys.__excepthook__(*args), sys.exit(1))
    app = Adw.Application(application_id="io.github.jasonl111.Forest.FollowUpsSmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    portal = Portal()
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-enable-animations", False)
    settings.set_property("gtk-decoration-layout", ":close")
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
    verify(app, portal, 960, "en")
    settings.set_property("gtk-xft-dpi", 144 * 1024)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    verify(app, portal, 360, "zh", "synthetic-password")
    verify(app, portal, 360, "en")
    portal.bus.unregister_object(portal.registration)
