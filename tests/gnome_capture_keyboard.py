"""Optional GTK smoke for keyboard navigation through the Capture preview."""
from time import monotonic, sleep
from types import SimpleNamespace

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from forest.i18n import EN_, ZH, set_language
from forest.capture import Change
from forest.gnome.capture_preview import CapturePreview


def wait_for_allocation(*widgets):
    # Focus order can depend on the widget allocation. present() alone only
    # requests a frame; wait until both controls actually have a layout.
    context = GLib.MainContext.default()
    deadline = monotonic() + 2
    while monotonic() < deadline:
        context.iteration(False)
        if all(w.get_mapped() and w.get_width() > 0 and w.get_height() > 0
               for w in widgets):
            return
        sleep(0.01)
    raise AssertionError("Capture draft and review button never received an allocation")


def verify():
    Adw.init()
    set_language(EN_)
    window = Adw.Window(default_width=430, default_height=680)
    capture = CapturePreview()
    window.set_content(capture)
    window.present()
    try:
        wait_for_allocation(capture.draft, capture.review_button)
        card = capture.draft.get_ancestor(Adw.Bin)
        assert card.has_css_class("card") and card.get_overflow() == Gtk.Overflow.HIDDEN
        capture.draft.get_buffer().set_text("A fictional note.")
        assert capture.draft.grab_focus()
        assert not capture.draft.get_accepts_tab(), "Tab must navigate, not insert whitespace"
        assert window.child_focus(Gtk.DirectionType.TAB_FORWARD)
        assert window.get_focus() is capture.review_button, "Tab must reach Review Sample"
        assert window.child_focus(Gtk.DirectionType.TAB_BACKWARD)
        focus = window.get_focus()
        # Honor GTK's own scroll-container focus stop, but don't permit a
        # focus loop or an unrelated control before returning to the draft.
        if focus is capture.draft.get_parent():
            assert window.child_focus(Gtk.DirectionType.TAB_BACKWARD)
            focus = window.get_focus()
        assert focus is capture.draft, f"Shift+Tab must return to the draft, got {focus!r}"

        capture.review()
        check, other = capture.selected
        row = check.get_ancestor(Adw.ActionRow)
        assert row is not None and row.get_activatable()
        assert row.get_activatable_widget() is check
        wait_for_allocation(row, check)
        assert check.grab_focus() and window.get_focus() is check
        assert check.get_accessible_role() == Gtk.AccessibleRole.CHECKBOX

        toggles = []
        check.connect("toggled", lambda button: toggles.append(button.get_active()))
        rows = row.get_parent()
        assert isinstance(rows, Gtk.ListBox) and rows.get_activate_on_single_click()
        # Exercise native dispatch paths, not synthetic mouse/key events:
        # the list's row signal and the focused checkbox's keybinding action.
        rows.emit("row-activated", row)
        assert toggles == [True] and not other.get_active()
        assert capture.selection_summary.get_text() == "1 selected · Preview only"
        assert check.activate()
        assert toggles == [True, False] and not other.get_active()
        assert capture.selection_summary.get_text() == "0 selected · Preview only"
    finally:
        window.destroy()


def verify_live_review():
    saved = []
    person = SimpleNamespace(field=lambda _: "Old Town")
    proposal = SimpleNamespace(name="Fictional <name>", person=person,
                               change=Change("location", "River District", "River District", False))
    other = SimpleNamespace(name="Second fictional contact", person=person,
                            change=Change("location", "Hilltown", "Hilltown", False))
    filing = SimpleNamespace(clear=lambda: None, prepare=lambda *_: (proposal, other),
                             commit=saved.append)
    window = Adw.Window(default_width=360, default_height=410)
    capture = CapturePreview(filing=filing)
    window.set_content(capture)
    window.present()
    try:
        wait_for_allocation(capture.draft, capture.review_button)
        draft = "Fictional note about River District and Hilltown."
        capture.draft.get_buffer().set_text(draft)
        capture.set_visible(False)
        capture.set_visible(True)
        wait_for_allocation(capture.draft, capture.review_button)
        assert capture._text() == draft
        capture.listen_button.emit("clicked")
        assert "microphone is off" in capture.voice_status.get_title() and not capture.voice.busy
        capture.offer(draft, ())
        wait_for_allocation(capture.result_header, capture.commit_button)
        assert all(not check.get_active() for check in capture.selected)
        assert "Old Town" in capture.rows[0].get_subtitle()
        assert not capture.commit_button.get_sensitive()
        capture.commit_button.emit("clicked")
        assert not saved
        capture.back()
        assert capture._text() == draft
        capture.offer(draft, ())
        capture.selected[0].set_active(True)
        assert capture.commit_button.get_sensitive() and not saved
        capture.commit_button.emit("clicked")
        assert saved == [(proposal,)]
        assert capture._text() == draft  # keep the draft if there were unfiled rows
        capture.offer(draft, ())
        row = capture.rows[0]
        capture.lock()
        assert not row.get_title() and not row.get_subtitle() and not row.person_heading.get_text()
        assert not capture._text() and not capture.proposals
    finally:
        window.destroy()


def until(predicate):
    deadline = monotonic() + 3
    while not predicate():
        assert monotonic() < deadline, "Timed out waiting for a GTK callback"
        GLib.MainContext.default().iteration(False)
        sleep(0.01)


def verify_session(lang, width):
    from gnome_smoke import capture, widget_descendants

    set_language(lang)
    records = []

    class Recorder:
        seconds = 1

        def __init__(self, on_end):
            self.on_end = on_end
            self.data = bytearray(b"sample")
            records.append(self)

        def start(self):
            self.open = True

        def stop(self, wait=False):
            self.open = False
            self.on_end("")

        def audio(self):
            assert not self.open
            return memoryview(self.data)

        def wipe(self):
            self.data[:] = bytes(len(self.data))

    def prepare(stop, ready):
        ready(SimpleNamespace(transcribe=lambda audio, cancelled: "Example"))
        stop.wait(10)

    window = Adw.Window(default_width=width, default_height=294 if width == 360 else 680)
    view = CapturePreview(filing=SimpleNamespace(clear=lambda: None),
                          prepare_voice=prepare, recording_factory=Recorder)
    window.set_content(view)
    window.present()

    def dictate(*, release=True):
        assert view._key_pressed(None, Gdk.KEY_d, 0, Gdk.ModifierType.CONTROL_MASK)
        if release:
            view._key_released(None, Gdk.KEY_d, 0, 0)

    try:
        wait_for_allocation(view.draft, view.listen_button)
        assert not view.review_button.get_sensitive()
        original = "原有草稿" if lang == ZH else "Original draft"
        view.draft.get_buffer().set_text(original)
        view.listen_button.emit("clicked")
        until(lambda: view.voice_state == "ready")
        view.cancel_button.emit("clicked")
        assert not view.voice_status.get_revealed() and not view.voice_status.get_title()
        assert view.draft.get_editable() and view._text() == original and not records
        view.retranslate()
        assert not view.voice_status.get_revealed()
        capture(window, f"capture-{lang}-{width}-cancelled.png")
        view.draft.get_buffer().set_text("")
        assert view.listen_button.grab_focus()
        view.listen_button.emit("clicked")
        until(lambda: view.voice_state == "ready")
        assert window.get_focus() is view.cancel_button and not records
        wait_for_allocation(view.listen_button, view.cancel_button)
        assert window.child_focus(Gtk.DirectionType.TAB_BACKWARD)
        assert window.get_focus() is view.listen_button
        view.listen_button.emit("clicked")
        assert window.get_focus() is view.finish_button
        assert view._key_pressed(None, Gdk.KEY_Escape, 0, 0)
        until(lambda: not view.voice.running)
        assert window.get_focus() is view.listen_button and not records[-1].open
        assert not view.voice_status.get_revealed() and not view.voice_status.get_title()
        assert not view.elapsed.get_visible() and not view.cancel_button.get_visible()
        records.clear()
        assert view.draft.grab_focus()
        dictate(release=False)
        until(lambda: view.voice_state == "ready")
        dictate()  # key repeat followed by release
        assert not records
        dictate()
        assert records[-1].open and view.voice_status.get_revealed()
        assert view.elapsed.get_visible() and not view.draft.get_editable()
        capture(window, f"g12-{lang}-{width}-dictation.png")
        assert not any(label.get_layout().is_ellipsized() for label in widget_descendants(view)
                       if isinstance(label, Gtk.Label) and label.get_mapped())
        dictate()
        assert not records[-1].open
        until(lambda: view._text() == "Example")
        assert not any(records[-1].data)
        for action in ("escape", "hide", "lock"):
            dictate()
            until(lambda: view.voice_state == "ready")
            token = view.session_stop
            dictate()
            assert records[-1].open
            if action == "escape":
                assert view._key_pressed(None, Gdk.KEY_Escape, 0, 0)
            elif action == "hide":
                view.set_visible(False)
                view.set_visible(True)
            else:
                view.lock()
            assert not records[-1].open and token.is_set() and not any(records[-1].data)
            until(lambda: not view.voice.running)
            assert view._text() == ("" if action == "lock" else "Example")
        assert view.timer is None and not view.elapsed.get_text()
        view._ready(token, object())
        assert not view.prepared and not view.voice.busy and not view.voice_status.get_title()
    finally:
        window.destroy()


if __name__ == "__main__":
    verify()
    verify_live_review()
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-decoration-layout", ":close")
    settings.set_property("gtk-enable-animations", False)
    verify_session(EN_, 960)
    verify_session(ZH, 960)
    settings.set_property("gtk-xft-dpi", 144 * 1024)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    for language in (EN_, ZH):
        verify_session(language, 360)
    print("GTK Capture draft keyboard navigation passed")
