"""Run with PYTHONPATH=src xvfb-run -a /usr/bin/python3 tests/gnome_smoke.py."""
import os
from contextlib import redirect_stderr
from io import StringIO
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch
from time import monotonic, sleep
from types import SimpleNamespace
from xml.etree import ElementTree

from forest.gnome.window import ForestWindow
from forest.gnome.note_typography import note_attributes
from forest.llm import prompts
from forest.gnome.profile import Profile
from forest.gnome.preferences import PreviewPreferences
from gi.repository import Adw, GdkPixbuf, Gio, GLib, Gtk, Pango


@dataclass(frozen=True)
class Contact:
    key: str
    name: str
    subtitle: str


class Session:
    def __init__(self):
        self.notes = {"a": "# 近期关注\n\n<b>literal</b> [example](https://example.invalid/)",
                      "b": "Synthetic note B"}
        self.writes = []
        self.locked = False

    def contacts(self):
        assert not self.locked
        return [Contact("a", "Alex <Rivera>", "Gardener"),
                Contact("b", "Mina Park", "Designer")]

    def profile(self, key, day):
        assert not self.locked
        return Profile(basic=(("Residence", f"Synthetic residence <{key}>"),),
                       other=(("Affiliation", "InternationalResearchInstitute" * 4),))

    def load(self, key):
        assert not self.locked
        return self.notes[key]

    def save(self, key, text):
        assert not self.locked
        self.notes[key] = text
        self.writes.append((key, text))

    def lock(self):
        assert not self.locked
        self.locked = True


def read(buffer):
    return buffer.get_text(*buffer.get_bounds(), True)


def settle_frames():
    deadline = monotonic() + 0.35
    context = GLib.MainContext.default()
    while monotonic() < deadline:
        while context.pending() and monotonic() < deadline:
            context.iteration(False)
        sleep(0.01)


def capture(window, filename):
    output = os.environ.get("FOREST_GNOME_SCREENSHOT_DIR")
    if not output:
        return
    import gi

    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11

    path = Path(output)
    path.mkdir(parents=True, exist_ok=True)
    settle_frames()
    assert window.get_mapped()
    xid = GdkX11.X11Surface.get_xid(window.get_surface())
    run(["import", "-window", hex(xid), str(path / filename)], check=True)


def report_scaled_overflow(window, state, available):
    """Identify both active and inactive children contributing to the width."""
    labels = {window.views.get_child_by_name(n): f"app:{n}"
              for n in ("contacts", "today", "assistant", "capture")}
    labels.update({window.stack.get_child_by_name(n): f"detail:{n}"
                   for n in ("status", "note")})
    labels.update({window.contact_views.get_child_by_name(n): f"contact:{n}"
                   for n in ("notes", "profile")})

    def trace(widget, depth=0):
        minimum, natural, _, _ = widget.measure(Gtk.Orientation.HORIZONTAL, -1)
        tag = labels.get(widget, "")
        if minimum > available or tag:
            print(f"{'  ' * depth}{widget.__gtype__.name} {tag} "
                  f"min={minimum} natural={natural} allocated={widget.get_width()} "
                  f"mapped={widget.get_mapped()}", flush=True)
        child = widget.get_first_child()
        while child is not None:
            if child.get_visible():
                trace(child, depth + 1)
            child = child.get_next_sibling()

    print(f"Scaled Contacts overflow ({state}): client={available}", flush=True)
    trace(window.overlay)


def assert_scaled_window_fits(window, state):
    assert window.get_surface().get_width() == 430, "Scaled smoke must remain at 430px"
    available = window.get_width()
    widgets = [window.overlay]
    if not window.editing:
        widgets.append(window.switcher_bar)
    if window.contact_views.get_mapped():
        widgets.append(window.contact_views)
    for widget in widgets:
        minimum, _, _, _ = widget.measure(Gtk.Orientation.HORIZONTAL, -1)
        if minimum > available or widget.get_width() > available:
            report_scaled_overflow(window, state, available)
        assert 0 < widget.get_width() <= available and minimum <= available, (
            f"{state}: {widget.__gtype__.name} min={minimum}, "
            f"allocated={widget.get_width()}, client={available}"
        )
    assert window.switcher_bar.get_mapped() == (not window.editing)
    assert window.switcher_bar.get_reveal()


def widget_descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from widget_descendants(child)
        child = child.get_next_sibling()


def verify_language_switch(app):
    session = Session()
    window = ForestWindow(app, session)
    settings = window.get_settings()
    dpi = settings.get_property("gtk-xft-dpi")
    decorations = settings.get_property("gtk-decoration-layout")
    try:
        # Use GNOME's close-only titlebar in the isolated display.
        settings.set_property("gtk-decoration-layout", ":close")
        settings.set_property("gtk-xft-dpi", round((dpi if dpi > 0 else 96 * 1024) * 1.5))
        window.set_default_size(360, 680)
        window.present()
        settle_frames()
        assistant = window.assistant_preview
        capture_view = window.capture_preview
        assistant.question.get_buffer().set_text("A question")
        assistant.change_reference("Mina Park", True)
        capture_view.draft.get_buffer().set_text("A draft")
        capture_view.review()
        capture_view.selected[0].set_active(True)
        window.list.emit("row-activated", window.rows[0])
        window._begin_edit()
        editor = window.editor.get_buffer()
        editor.set_text("Unsaved")
        for index, lang, save, prompt, review in (
            (1, "zh", "保存", "你的问题", "查看示例"),
            (2, "en", "Save", "Your Question", "Review Sample"),
        ):
            window.lookup_action("preferences").activate(None)
            dialog = window.get_visible_dialog()
            dialog.language.set_selected(index)
            assert window.save_button.get_label() == save
            dialog.close()
            settle_frames()
            assert window.get_visible_dialog() is None
            assert assistant.compose.get_title() == prompt
            assert capture_view.review_button.get_label() == review
            assert window.today_view.ui_language == lang
            assert window.editor.get_buffer() is editor and read(editor) == "Unsaved"
            assert assistant.references == {"Mina Park"}
            assert read(assistant.question.get_buffer()) == "A question"
            assert read(capture_view.draft.get_buffer()) == "A draft"
            assert capture_view.selected[0].get_active()
            assert not session.writes
            for name in ("assistant", "capture", "today", "search"):
                assert not window.lookup_action(name).get_enabled()
            if os.environ.get("FOREST_GNOME_SCREENSHOT_DIR"):
                # A separate reader can navigate without discarding the unsaved
                # editor or weakening the 360px checks on the other two pages.
                reader = ForestWindow(app, Session())
                reader.set_default_size(360, 680)
                reader.present()
                settle_frames()
                try:
                    reader._set_language(index)
                    assert reader.views.get_page(reader.capture_preview).get_title() == (
                        "Write" if lang == "en" else "速记")
                    reader.assistant_preview.change_reference("Mina Park", True)
                    reader.capture_preview.draft.get_buffer().set_text("A draft")
                    reader.capture_preview.review()
                    for name in ("contacts", "assistant", "capture"):
                        target = window if name == "contacts" else reader
                        target.views.set_visible_child_name(name)
                        capture(target, f"forest-{lang}-{name}-360-150.png")
                        assert target.views.get_visible_child_name() == name
                        assert target.get_surface().get_width() == 360
                        minimum = target.overlay.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                        assert minimum <= target.get_width(), (name, lang, minimum)
                        clipped = [label.get_text() for label in widget_descendants(target)
                                   if isinstance(label, Gtk.Label) and label.get_mapped()
                                   and label.get_layout().is_ellipsized()]
                        assert not clipped, (name, lang, clipped)
                finally:
                    reader.destroy()
        window._lock()
        window._set_language(1)
        window._apply_language()
        assert window.lock_page.get_title() == "资料库已锁定"
        assert not read(editor) and not window.pending and not capture_view.selected
        assert not read(assistant.question.get_buffer()) and not read(capture_view.draft.get_buffer())
    finally:
        settings.set_property("gtk-xft-dpi", dpi)
        settings.set_property("gtk-decoration-layout", decorations)
        window.destroy()
def verify_help(win, app):
    from forest.gnome.help import ACCELS, PAGES, shortcut_groups
    from forest.i18n import EN_, ZH, language_as

    package = Path(__file__).resolve().parents[1] / "flatpak"
    component = package / "io.github.jasonl111.Forest.Preview.metainfo.xml"
    release = ElementTree.parse(component).find("releases/release")
    version = release.attrib["version"]
    manifest = package / "io.github.jasonl111.Forest.Preview.json"
    assert version and f"version = '{version}'" in manifest.read_text()
    for index, lang, label in ((1, ZH, "键盘快捷键"), (2, EN_, "Keyboard Shortcuts")):
        win._set_language(index)
        with language_as(lang):
            listed = {accel for _, rows in shortcut_groups() for _, accel in rows}
        assert set(ACCELS.values()) <= listed
        for button in win.menus:
            model = button.get_menu_model()
            assert model.get_n_items() == 2
            general = model.get_item_link(1, Gio.MENU_LINK_SECTION)
            assert general.get_item_attribute_value(1, "label", None).unpack() == label
            assert button.get_accessible_role() == Gtk.AccessibleRole.BUTTON
        win.lookup_action("about").activate(None)
        settle_frames()
        dialog = win.get_visible_dialog()
        assert isinstance(dialog, Adw.AboutDialog)
        assert dialog.get_license_type() == Gtk.License.AGPL_3_0
        assert dialog.get_issue_url().endswith("/issues")
        with patch("forest.gnome.help.requires_portal", return_value=False), \
                patch.object(Gio.AppInfo, "get_default_for_uri_scheme") as handler:
            for uri in (dialog.get_website(), dialog.get_issue_url()):
                assert dialog.emit("activate-link", uri)
                handler.assert_called_with("https")
                assert handler.return_value.launch_uris.call_args.args[0] == [uri]
            handler.return_value = None
            assert dialog.emit("activate-link", dialog.get_issue_url())
            settle_frames()
            error = win.get_visible_dialog()
            assert isinstance(error, Adw.AlertDialog) and error.get_body() == dialog.get_issue_url()
            assert error.has_response("copy")
            error.close()
            settle_frames()
        with patch("forest.gnome.help.requires_portal", return_value=True), \
                patch.object(Gtk.UriLauncher, "new") as launcher, \
                patch.object(Gio.AppInfo, "get_default_for_uri_scheme") as handler:
            assert dialog.emit("activate-link", dialog.get_website())
            launcher.assert_called_once_with(dialog.get_website())
            launcher.return_value.launch.assert_called_once()
            handler.assert_not_called()
        assert dialog.get_release_notes_version() == version
        expected = [" ".join("".join(p.itertext()).split()) for p in release.findall("description/p")
                    if p.get("{http://www.w3.org/XML/1998/namespace}lang", "en").startswith(lang)]
        notes = ElementTree.fromstring(f"<notes>{dialog.get_release_notes()}</notes>")
        assert expected and all(expected) and notes.findall("p")
        assert [p.text for p in notes.findall("p")] == expected
        dialog.close()
        settle_frames()

    for name, accel in ACCELS.items():
        assert win.lookup_action(name) is not None
        assert Gtk.accelerator_parse(accel) in [
            Gtk.accelerator_parse(a) for a in app.get_accels_for_action("win." + name)]
    assert not app.get_actions_for_accel("<Primary>n")
    for name in reversed(PAGES):
        win.lookup_action(name).activate(None)
        assert win.views.get_visible_child_name() == name
    settle_frames()
    win.lookup_action("menu").activate(None)
    settle_frames()
    opened = [b for b in win.menus if b.get_popover().get_visible()]
    assert len(opened) == 1 and opened[0].get_mapped()
    opened[0].popdown()
    settle_frames()
    win.lookup_action("shortcuts").activate(None)
    settle_frames()
    if hasattr(Adw, "ShortcutsDialog"):
        dialog = win.get_visible_dialog()
        assert isinstance(dialog, Adw.ShortcutsDialog)
    else:
        dialog = next(w for w in Gtk.Window.list_toplevels() if isinstance(w, Gtk.ShortcutsWindow))
        assert dialog.get_transient_for() == win and dialog.get_modal()
    dialog.close()
    settle_frames()
    win._set_language(0)

    compact = ForestWindow(app, Session())
    compact.set_default_size(360, 294)
    try:
        compact.present()
        settle_frames()
        for command in ("shortcuts", "about"):
            compact.lookup_action(command).activate(None)
            settle_frames()
            dialog = compact.get_visible_dialog()
            assert dialog is not None and dialog.get_mapped()
            assert compact.get_surface().get_width() == 360
            assert compact.child_focus(Gtk.DirectionType.TAB_FORWARD)
            capture(compact, f"forest-gnome-{command}-compact.png")
            dialog.close()
            settle_frames()
    finally:
        compact.destroy()


def verify_note_typography():
    text = "# 春季读书会\n## Next meeting\n### 备忘\n正文\n```md\n# literal\n```"
    attributes = note_attributes(text)
    scales = {a.start_index: a.as_float().value for a in attributes.get_attributes()
              if a.klass.type == Pango.AttrType.SCALE}
    body = Gtk.Label()
    base = body.get_pango_context().get_font_description().get_size()
    expected = {}
    for prefix, style in (("# 春", "title-3"), ("## Next", "title-4"), ("### 备", "heading")):
        label = Gtk.Label(css_classes=[style])
        size = label.get_pango_context().get_font_description().get_size()
        expected[text.encode().index(prefix.encode())] = size / base
    assert scales == expected, "only headings outside code fences should use theme scales"


def verify():
    from gnome_demo import main
    with patch("sys.argv", ["gnome_demo.py", "existing-library"]), redirect_stderr(StringIO()):
        assert main() == 2, "the disposable fixture must reject library paths"
    with patch.object(Adw, "get_minor_version", return_value=6), redirect_stderr(StringIO()) as error:
        assert main() == 1
        assert "libadwaita 1.7" in error.getvalue()

    app = Adw.Application(application_id="io.github.jasonl111.Forest.Smoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    verify_note_typography()
    verify_language_switch(app)
    session = Session()
    win = ForestWindow(app, session)
    try:
        win.present()
        ctx = GLib.MainContext.default()
        for _ in range(50):
            if not ctx.pending():
                break
            ctx.iteration(False)
        assert win.detail_header.get_visible() and not win.switcher_bar.get_reveal()
        assert isinstance(win.detail_header.get_title_widget(), Adw.ViewSwitcher)
        assert win.list_header.get_show_start_title_buttons()
        assert win.detail_header.get_show_end_title_buttons()
        assert win.lookup_action("preferences") is not None
        assert win.lookup_action("lock") is not None
        verify_help(win, app)
        preferences = PreviewPreferences(language=0, due_days=7, set_language=win._set_language,
                                         set_due_days=win._set_due_days)
        preferences.language.set_selected(2)
        preferences.due.set_value(14)
        assert (win.language, win.due_days) == (2, 14)
        assert not session.writes
        # has_icon() only checks the theme index; GTK can still draw
        # image-missing if the runtime lacks a working SVG loader.
        assets = (Path(__file__).resolve().parents[1] /
                  "src/forest/gnome/icons/hicolor/scalable/actions")
        for name in ("contacts", "today", "assistant", "capture"):
            page = win.views.get_page(win.views.get_child_by_name(name))
            icon = f"forest-preview-{name}-symbolic"
            assert page.get_icon_name() == icon
            paintable = win.icon_theme.lookup_icon(
                icon, None, 16, 1, Gtk.TextDirection.LTR, Gtk.IconLookupFlags.FORCE_SYMBOLIC)
            source = paintable.get_file()
            assert source is not None and source.get_path(), f"no real icon file: {icon}"
            assert Path(source.get_path()).resolve() == assets / f"{icon}.svg"
            assert paintable.is_symbolic(), f"not a symbolic icon: {icon}"
            pixels = GdkPixbuf.Pixbuf.new_from_file(source.get_path())
            assert (pixels.get_width(), pixels.get_height()) == (16, 16)
        assert isinstance(win.contact_switcher, Adw.ToggleGroup)
        for name, title in (("notes", "Notes"), ("profile", "Profile")):
            page = win.contact_views.get_page(win.contact_views.get_child_by_name(name))
            assert page.get_title() == title and not page.get_icon_name()
        win.views.set_visible_child_name("assistant")
        assistant = win.assistant_preview
        assert assistant.mode.get_selected() == prompts.TASKS.index(prompts.CHAT)
        assert assistant.mode.get_model().get_n_items() == len(prompts.TASKS)
        assert not assistant.references
        assistant.change_reference("Mina Park", True)
        assert assistant.references == {"Mina Park"}
        assistant.start()
        assert assistant.source_id and assistant.stop_button.get_visible()
        assistant.change_reference("Mina Park", False)
        assert not assistant.source_id and not assistant.references
        assistant.mode.set_selected(prompts.TASKS.index(prompts.ASK))
        assistant.question.get_buffer().set_text("Disposable input")
        assistant.start()
        assert not assistant.source_id and not assistant.try_button.get_sensitive()
        assistant.change_reference("Mina Park", True)
        assistant.start()
        assistant.stop()
        assert not assistant.source_id and assistant.status.get_text() == "Simulation stopped"
        win.views.set_visible_child_name("capture")
        capture_preview = win.capture_preview
        capture_preview.load_sample()
        sample = read(capture_preview.draft.get_buffer())
        capture_preview.review()
        assert capture_preview.pages.get_visible_page_tag() == "result"
        capture_preview.selected[0].set_active(True)
        assert capture_preview.selection_summary.get_text().startswith("1 selected")
        capture_preview.back()
        assert read(capture_preview.draft.get_buffer()) == sample and not session.writes
        assert len(win.rows) == 2, "contact construction failed"
        alex, mina = win.rows
        assert alex.get_title() == "Alex <Rivera>", "name must stay literal"
        win.lookup_action("search").activate(None)
        # Exercise Enter before the delayed search-changed signal can refresh rows.
        win.search.set_text("No such contact")
        win.search.emit("activate")
        assert win.key is None, "Enter must not open a stale match for an empty result"
        win.search.set_text("Mina")
        win.search.emit("activate")
        assert win.key == "b" and win.list.get_selected_row() is mina
        win._close_search()
        win.views.set_visible_child_name("today")
        assert win.today_view.status.get_title() == "Nothing on the Agenda"
        win._open_today_contact("a")
        assert win.views.get_visible_child_name() == "contacts" and win.key == "a"
        assert win.reader.get_text() == session.notes["a"] and not win.editing
        assert win.reader.get_selectable() and not win.reader.get_use_markup()
        assert win.reader.get_current_uri() is None
        win.reader.select_region(0, -1)
        assert win.reader.get_selection_bounds()[-2:] == (0, len(session.notes["a"]))
        # Pango's iterator borrows the list; keep the boxed owner alive.
        attributes = win.reader.get_attributes()
        formatting = attributes.get_iterator()
        assert formatting.get(Pango.AttrType.WEIGHT) is not None
        assert formatting.get(Pango.AttrType.SHAPE) is not None
        assert formatting.range() == (0, len("# "))
        assert formatting.next()
        assert formatting.get(Pango.AttrType.SHAPE) is None
        assert formatting.get(Pango.AttrType.WEIGHT) is not None
        assert formatting.range()[1] == len("# 近期关注".encode())
        assert formatting.next()
        assert formatting.get(Pango.AttrType.WEIGHT) is None
        # A long organization name must not force horizontal overflow.
        subtitle = win.identity_subtitle
        saved_subtitle = subtitle.get_text()
        larger = Pango.AttrList()
        larger.insert(Pango.attr_scale_new(1.5))
        subtitle.set_attributes(larger)
        subtitle.set_text("InternationalResearchInstitute" * 4)
        try:
            minimum, _, _, _ = subtitle.measure(Gtk.Orientation.HORIZONTAL, -1)
            assert minimum <= 300, f"large contact subtitle needs {minimum}px"
        finally:
            subtitle.set_text(saved_subtitle)
            subtitle.set_attributes(None)
        win.contact_views.set_visible_child_name("profile")
        assert win.profile_view.get_first_child() is not None
        fields = {row.get_title(): row for row in widget_descendants(win.profile_view)
                  if isinstance(row, Adw.PreferencesRow)}
        assert set(fields) == {"Residence", "Affiliation"}
        assert not fields["Residence"].get_activatable()
        def subtitle_label(row):
            assert row.has_css_class("property") and row.get_subtitle_selectable()
            return next(label for label in widget_descendants(row)
                        if isinstance(label, Gtk.Label) and label.get_text() == row.get_subtitle())

        value = subtitle_label(fields["Residence"])
        assert value.get_text() == "Synthetic residence <a>"
        assert value.get_selectable() and not value.get_use_markup()
        long_value = subtitle_label(fields["Affiliation"])
        long_value.set_attributes(larger)
        assert long_value.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= 300
        assert not win.lookup_action("edit").get_enabled()
        win.contact_views.set_visible_child_name("notes")
        assert win.profile_view.get_first_child() is None
        win.lookup_action("edit").activate(None)
        first = win.editor.get_buffer()
        assert read(first) == session.notes["a"]
        assert not first.get_can_undo(), "initial load must not enter edit history"

        original = session.notes["a"]
        first.begin_user_action()
        first.insert(first.get_end_iter(), " edited")
        first.end_user_action()
        assert first.get_can_undo(), "in-contact edits must support undo"
        for command in ("close", "quit", "lock"):
            win.lookup_action(command).activate(None)
            settle_frames()
            confirmation = win.get_visible_dialog()
            assert isinstance(confirmation, Adw.AlertDialog)
            assert confirmation.get_default_response() == ("cancel" if command == "lock" else "save")
            assert confirmation.get_close_response() == "cancel"
            assert win.get_focus() is confirmation.get_default_widget()
            confirmation.close()
            settle_frames()
            assert win.pending and not win.locked and win.get_mapped()
        save = win.lookup_action("save")
        assert save.get_enabled()
        save.activate(None)
        assert session.writes == [("a", original + " edited")]
        assert not save.get_enabled()
        assert win.reader.get_text() == session.notes["a"] and not win.editing

        win.list.emit("row-activated", mina)
        assert win.reader.get_text() == session.notes["b"]
        assert win.contact_switcher.get_active_name() == "profile"
        win.contact_views.set_visible_child_name("notes")
        win.lookup_action("edit").activate(None)
        second = win.editor.get_buffer()
        assert second is not first
        assert read(first) == "" and not first.get_can_undo() and not first.get_can_redo()
        assert read(second) == "Synthetic note B"
        assert not second.get_can_undo() and not second.get_can_redo()

        win.lookup_action("cancel-edit").activate(None)
        assert win.reader.get_text() == session.notes["b"] and not win.editing
        win.contact_views.set_visible_child_name("profile")
        assert win.profile_view.get_first_child() is not None
        win.lookup_action("lock").activate(None)
        assert win.profile_view.get_first_child() is None
        locked = win.editor.get_buffer()
        assert session.locked and win.locked
        assert locked is not second and read(second) == ""
        assert read(locked) == "" and not locked.get_can_undo() and not locked.get_can_redo()
        assert win.list.get_first_child() is None
        assert not win.pending and win.key is None
        assert win.reader.get_text() == ""
        locked_attributes = win.reader.get_attributes()
        assert locked_attributes.get_iterator().get(Pango.AttrType.WEIGHT) is None
        assert assistant.locked and not assistant.references
        assert capture_preview.locked and not capture_preview.get_mapped()
        assert win.lock_page.get_mapped() and not win.views.get_mapped()
        assert read(capture_preview.draft.get_buffer()) == "" and not capture_preview.selected
        assert read(assistant.question.get_buffer()) == "" and not assistant.source_id
        win.views.set_visible_child_name("today")
        assert win.today_view.status.get_title() == "Library Locked"
        assert not save.get_enabled() and not win.search.get_sensitive()
        assert len(session.writes) == 1, "switching and locking must not save"
        if os.environ.get("FOREST_GNOME_SCREENSHOT_DIR"):
            win.set_visible(False)
            class ScreenshotSession(Session):
                def __init__(self):
                    super().__init__()
                    self.notes["a"] = (
                        "## Latest conversation\n\n"
                        "Met at the neighborhood plant swap. Alex is helping the library "
                        "start a seed exchange this spring.\n\n"
                        "## Follow-up\n\n"
                        "Send the volunteer roster after Thursday’s meeting and ask "
                        "which herbs they still need."
                    )
                    self.notes["b"] = (
                        "Mina shared references for our typography project. She likes "
                        "quiet cafés and is free on Friday mornings.\n\n"
                        "Follow up next month about the design workshop."
                    )

                def contacts(self):
                    return [Contact("a", "Alex Rivera", "Community organizer"),
                            Contact("b", "Mina Park", "Product designer"),
                            Contact("c", "Renée Dubois", "Photographer"),
                            Contact("d", "Jordan Kim", "Archivist"),
                            Contact("e", "Sam Okafor", "Illustrator"),
                            Contact("f", "Tessa Morrow", "Librarian"),
                            Contact("g", "Kai Santos", "Ceramicist")]

                def profile(self, key, day):
                    return Profile(
                        basic=(("Residence", "北京市海淀区"),),
                        other=(("Affiliation",
                                "城市档案与社区口述历史资料整理志愿者协作小组"
                                "暨跨馆藏数字资源目录研究项目"),),
                    )

                def today(self, day, _due_days):
                    alex = SimpleNamespace(name="Alex Rivera", stem="a")
                    mina = SimpleNamespace(name="Mina Park", stem="b")
                    return SimpleNamespace(
                        empty=lambda: False,
                        contacts=[SimpleNamespace(person=alex, date=day,
                                                  reason="Confirm volunteers for the seed swap")],
                        tasks=[(mina, SimpleNamespace(title="Send the workshop date",
                                                     due=day + timedelta(days=1)))],
                        upcoming=[SimpleNamespace(person=mina, title="Design workshop",
                                                  kind="date", date=day + timedelta(days=4))],
                        quiet=[], recent=[], bad_fields=[],
                    )

            fixed_day = lambda: date(2027, 3, 12)
            wide = ForestWindow(app, ScreenshotSession(), today=fixed_day)
            try:
                wide.present()
                wide.list.emit("row-activated", wide.rows[0])
                capture(wide, "forest-gnome-wide.png")
                wide.views.set_visible_child_name("today")
                assert wide.today_view.get_visible_child_name() == "summary"
                capture(wide, "forest-gnome-today-wide.png")
            finally:
                wide.destroy()
            narrow = ForestWindow(app, ScreenshotSession(), today=fixed_day)
            narrow.set_default_size(430, 680)
            narrow.present()
            try:
                narrow.list.emit("row-activated", narrow.rows[1])
                capture(narrow, "forest-gnome-narrow.png")
                assert narrow.split.get_collapsed(), "narrow capture was not adaptive"
                assert not narrow.detail_switcher.get_mapped() and narrow.switcher_bar.get_reveal()
                assert narrow.list_header.get_show_start_title_buttons()
                assert narrow.detail_header.get_show_end_title_buttons()
                assert narrow.contact_switcher.get_active_name() == "profile"
                narrow.contact_views.set_visible_child_name("notes")
                assert narrow.edit_button.get_mapped(), "narrow detail keeps its local edit control"
                narrow.contact_views.set_visible_child_name("profile")
                assert narrow.profile_view.get_first_child() is not None
                assert not narrow.edit_button.get_mapped()
                # Match the preview's 430px target while applying 150% font DPI
                # in this isolated Xvfb process, not on the user's desktop.
                settings = narrow.get_settings()
                font_dpi = settings.get_property("gtk-xft-dpi")
                scale = font_dpi if font_dpi > 0 else 96 * 1024
                try:
                    settings.set_property("gtk-xft-dpi", round(scale * 1.5))
                    capture(narrow, "forest-gnome-profile-cjk-150-narrow.png")
                    assert narrow.profile_view.get_mapped() and narrow.split.get_collapsed()
                    assert_scaled_window_fits(narrow, "Profile")
                    narrow.contact_views.set_visible_child_name("notes")
                    settle_frames()
                    assert narrow.reader.get_mapped()
                    assert_scaled_window_fits(narrow, "Read Notes")
                    narrow.lookup_action("edit").activate(None)
                    settle_frames()
                    assert narrow.editor.get_mapped()
                    assert_scaled_window_fits(narrow, "Edit Notes")
                    narrow.lookup_action("cancel-edit").activate(None)
                    assert not narrow.editing
                    narrow.views.set_visible_child_name("capture")
                    assert narrow.capture_preview.pages.get_visible_page_tag() == "compose"
                    settle_frames()
                    assert_scaled_window_fits(narrow, "Capture Draft")
                    narrow.capture_preview.review()
                    settle_frames()
                    assert narrow.capture_preview.pages.get_visible_page_tag() == "result"
                    assert_scaled_window_fits(narrow, "Capture Review")
                    narrow.capture_preview.back()
                    narrow.views.set_visible_child_name("contacts")
                finally:
                    settings.set_property("gtk-xft-dpi", font_dpi)
                narrow.contact_views.set_visible_child_name("notes")
                assert narrow.edit_button.get_mapped()
                # Back returns to the selected list row, without losing selection.
                selected = narrow.list.get_selected_row()
                narrow.split.set_show_content(False)
                deadline = monotonic() + 1.0
                while narrow.get_focus() is not selected and monotonic() < deadline:
                    while ctx.pending() and monotonic() < deadline:
                        ctx.iteration(False)
                    sleep(0.01)
                assert narrow.list.get_selected_row() is selected
                assert narrow.get_focus() is selected
                narrow.views.set_visible_child_name("assistant")
                narrow.assistant_preview.change_reference("Mina Park", True)
                narrow.assistant_preview.question.get_buffer().set_text(
                    "What should I follow up on before Friday?")
                capture(narrow, "forest-gnome-assistant-narrow.png")
                assert narrow.assistant_preview.mode.get_mapped()
                assert narrow.switcher_bar.get_reveal()
                narrow.views.set_visible_child_name("capture")
                narrow.capture_preview.load_sample()
                narrow.capture_preview.review()
                capture(narrow, "forest-gnome-capture-narrow.png")
                assert narrow.capture_preview.pages.get_visible_page_tag() == "result"
                assert narrow.capture_preview.selected[0].get_mapped()
                narrow.views.set_visible_child_name("today")
                assert narrow.today_view.get_visible_child_name() == "summary"
                capture(narrow, "forest-gnome-today-narrow.png")
                assert narrow.switcher_bar.get_reveal()
            finally:
                narrow.destroy()
    finally:
        win.destroy()
        app.quit()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, patch("forest.paths.config_dir", return_value=Path(tmp)), \
            patch("forest.paths.data_dir", return_value=Path(tmp)):
        verify()
    print("GNOME GTK smoke check passed")
    from gnome_today_settings_smoke import main as verify_today_settings

    verify_today_settings()
