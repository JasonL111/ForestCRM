"""G14 X11 integration test. Run only in a private xvfb-run session."""
from subprocess import run
from unittest.mock import patch

import gi

gi.require_version("GdkX11", "4.0")
from gnome_smoke import Session, settle_frames, widget_descendants
from forest.gnome.window import ForestWindow
from forest.gnome.preferences import LANGUAGE_VALUES
from gi.repository import Adw, GdkX11, Gio, Gtk


def press(key):
    run(["xdotool", "key", key], check=True)
    settle_frames()


def assert_fully_visible(widget, page):
    ok, bounds = widget.compute_bounds(page)
    assert ok and bounds.get_y() >= 0
    assert bounds.get_y() + bounds.get_height() <= page.get_height()


def check(app):
    session = Session()
    session.notes["a"] += "\nA long note." * 100
    w = ForestWindow(app, session)
    w.set_default_size(360, 294)
    w.present()
    settle_frames()
    try:
        run(["xdotool", "windowfocus", str(GdkX11.X11Surface.get_xid(w.get_surface()))], check=True)
        assert w.split.get_collapsed() and w.search.get_mapped()
        for widget in (w.search, w.rows[0], w.edit_button, w.editor, w.save_button, w.cancel_button,
                       w.contact_switcher, w.clear_search, *w.menus, w.assistant_preview.mode,
                       w.assistant_preview.try_button, w.assistant_preview.stop_button,
                       w.capture_preview.draft, w.capture_preview.review_button):
            assert Gtk.test_accessible_has_property(widget, Gtk.AccessibleProperty.DESCRIPTION), widget
        assert not Gtk.test_accessible_has_relation(w.rows[0], Gtk.AccessibleRelation.DESCRIBED_BY)
        assert w.rows[0].grab_focus()
        press("m")
        press("i")
        assert w.search.get_text() == "mi" and not w.rows[0].get_visible()
        press("Escape")
        assert not w.search.get_text() and w.get_focus() is w.rows[0]
        press("ctrl+f")
        press("z")
        original = w.language
        for language in ("zh", "en"):
            w._set_language(LANGUAGE_VALUES.index(language))
            settle_frames()
            assert_fully_visible(w.clear_search, w.list_status)
        w._set_language(original)
        settle_frames()
        assert w.clear_search.get_mapped() and w.list_status.get_title() != w.status.get_title()
        press("Escape")
        press("Return")
        assert w.key == "a" and not w.edit_button.get_mapped()
        assert w.contact_switcher.get_active_name() == "profile"
        assert w.contact_switcher.get_toggle(0).get_name() == "profile"
        assert not any(button.get_mapped() for button in w.menus)
        w.contact_switcher.set_active_name("profile")
        assert w.contact_views.get_visible_child_name() == "profile"
        w.contact_switcher.set_active_name("notes")
        w.set_default_size(360, 640)
        settle_frames()
        scroll = w.reader.get_ancestor(Gtk.ScrolledWindow).get_vadjustment()
        scroll.set_value(670)
        settle_frames()
        offset = scroll.get_value()
        ok, bounds = w.reader.compute_bounds(w)
        assert ok
        run(["xdotool", "mousemove", "--window", str(GdkX11.X11Surface.get_xid(w.get_surface())),
             str(int(bounds.get_x()) + 25), "300", "click", "1"], check=True)
        settle_frames()
        assert offset > 0 and scroll.get_value() == offset
        assert w.reading.has_focus() and not w.reader.has_focus() and not w.editing
        press("ctrl+a")
        assert w.reader.get_selection_bounds()[-2:] == (0, len(w.saved))
        press("ctrl+c")
        copied = []
        w.get_clipboard().read_text_async(None, lambda cb, result: copied.append(cb.read_text_finish(result)))
        settle_frames()
        assert copied == [w.saved]
        w.set_default_size(360, 294)
        settle_frames()
        press("ctrl+e")
        assert w.editing and not w.save_action.get_enabled()
        assert w.save_button.get_mapped() and not w.detail.get_can_pop()
        assert not w.sidebar.get_sensitive() and not w.switcher_bar.get_sensitive()
        assert not w.contact_switcher.get_sensitive() and not w.editor.get_accepts_tab()
        buffer = w.editor.get_buffer()
        buffer.set_text("一行很长的笔记。\n" * 250 + "End")
        settle_frames()
        for key, offset in (("ctrl+Home", 0), ("ctrl+End", buffer.get_char_count())):
            press(key)
            cursor = buffer.get_iter_at_mark(buffer.get_insert())
            assert cursor.get_offset() == offset
            line = w.editor.get_iter_location(cursor)
            visible = w.editor.get_visible_rect()
            assert visible.y <= line.y and line.y + line.height <= visible.y + visible.height
            ok, bounds = w.editor.compute_bounds(w)
            y = bounds.get_y() + line.y - visible.y
            assert ok and 0 <= y and y + line.height <= w.get_height()
        buffer.set_text(w.saved)
        for key in ("alt+2", "alt+Left", "ctrl+f", "F10"):
            press(key)
            assert w.views.get_visible_child_name() == "contacts" and w.split.get_show_content()
            assert w.editing and not w.get_visible_dialog()
        press("Tab")
        assert w.get_focus() is not w.editor
        press("Escape")
        assert not w.editing and w.sidebar.get_sensitive() and not session.writes
        press("ctrl+e")
        w.editor.get_buffer().set_text("Uncommitted")
        with patch.object(session, "save", side_effect=OSError):
            press("ctrl+w")
            dialog = w.get_visible_dialog()
            assert dialog.get_default_response() == "save"
            assert dialog.get_extra_child().has_css_class("destructive-action")
            assert not any(label.get_layout().is_ellipsized() for label in widget_descendants(dialog)
                           if isinstance(label, Gtk.Label) and label.get_mapped())
            press("Return")
            assert w.get_mapped() and w.editing and w.pending["a"] == "Uncommitted"
        press("ctrl+s")
        assert session.writes == [("a", "Uncommitted")] and not w.editing
        press("alt+Left")
        assert w.get_focus() is w.rows[0]
        press("F10")
        assert sum(b.get_popover().get_mapped() for b in w.menus) == 1
        press("Escape")
        press("alt+2")
        assert_fully_visible(w.today_view.find_button, w.today_view.status)
        w.set_default_size(360, 640)
        settle_frames()
        assert w.today_view.status.get_description()
        w.set_default_size(360, 294)
        settle_frames()
        assert_fully_visible(w.today_view.find_button, w.today_view.status)
        press("alt+4")
        capture = w.capture_preview
        capture.load_sample()
        assert not capture.fill.get_visible()
        press("ctrl+Return")
        assert capture.result_header.get_mapped()
        for check in capture.selected:
            for relation in (Gtk.AccessibleRelation.LABELLED_BY, Gtk.AccessibleRelation.DESCRIBED_BY):
                assert not Gtk.test_accessible_has_relation(check, relation)
            assert Gtk.test_accessible_has_property(check, Gtk.AccessibleProperty.DESCRIPTION)
        press("alt+Left")
        assert capture.review_button.is_focus() and capture._text() and not capture.selected
        press("alt+3")
        assistant = w.assistant_preview
        assistant.question.grab_focus()
        press("ctrl+Return")
        for _ in range(8):
            if assistant.result_header.get_mapped():
                break
            settle_frames()
        assert assistant.result_header.get_mapped() and assistant.answer.get_text()
        press("Escape")
        assert assistant.question.is_focus() and not assistant.answer.get_text()
        press("ctrl+l")
        assert w.lock_page.get_mapped() and not w.views.get_mapped()
        assert not w.switcher_bar.get_mapped() and not capture._text()
        assert not any(w.lookup_action(name).get_enabled() for name in ("search", "today", "edit"))
    finally:
        w.destroy()


def check_navigation_positions(app, settings):
    settings.set_property("gtk-decoration-layout", ":minimize,maximize,close")
    settings.set_property("gtk-xft-dpi", 96 * 1024)
    w = ForestWindow(app, Session())
    w.set_default_size(960, 640)
    w.present()
    settle_frames()

    def targets():
        switcher, = [s for s in widget_descendants(w)
                     if isinstance(s, Adw.ViewSwitcher) and s.get_mapped()]
        buttons = [b for b in widget_descendants(switcher) if isinstance(b, Gtk.Button)]
        assert len(buttons) == 4
        assert not any(label.get_layout().is_ellipsized() for label in widget_descendants(switcher)
                       if isinstance(label, Gtk.Label) and label.get_mapped())
        result = []
        for button in buttons:
            ok, rect = button.compute_bounds(w)
            assert ok
            result.append((rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
        menus = [button for button in w.menus if button.get_mapped()]
        if w.views.get_visible_child_name() == "contacts":
            if w.split.get_collapsed():
                assert not menus  # The current contact is a child page.
            else:
                assert len(menus) == 1 and menus[0].is_ancestor(w.list_header)
        else:
            assert len(menus) == 1
            ok, menu = menus[0].compute_bounds(w)
            assert ok and menu.get_x() > w.get_width() / 2
            if not w.split.get_collapsed():
                x, _, button_width, _ = result[-1]
                assert menu.get_x() >= x + button_width
        return result

    try:
        xid = str(GdkX11.X11Surface.get_xid(w.get_surface()))
        w._activate(w.list, w.rows[0])
        for width, lang in ((960, "zh"), (1100, "en"), (880, "en"), (360, "en")):
            w.set_default_size(width, 640)
            w._set_language(LANGUAGE_VALUES.index(lang))
            settle_frames()
            assert w.split.get_collapsed() == (width < 950)
            original = targets()
            w.contact_switcher.set_active_name("notes")
            settle_frames()
            assert w.edit_button.get_mapped() and targets() == original
            for index, page in ((1, "today"), (2, "assistant"), (3, "capture"), (0, "contacts")):
                x, y, width_px, height_px = original[index]
                run(["xdotool", "mousemove", "--window", xid, str(round(x + width_px / 2)),
                     str(round(y + height_px / 2)), "click", "1"], check=True)
                settle_frames()
                assert w.views.get_visible_child_name() == page
                assert targets() == original, (page, original, targets())
                if page == "capture":
                    press("F10")
                    menu, = [button for button in w.menus if button.get_mapped()]
                    assert menu.get_popover().get_mapped()
                    press("Escape")
            w.contact_switcher.set_active_name("profile")
            settle_frames()
            assert targets() == original
    finally:
        w.destroy()


def check_reading_position(app, settings):
    session = Session()
    session.notes["a"] = "".join(f"第 {i} 行 🐈 hello\n" for i in range(120))
    w = ForestWindow(app, session)
    w.set_default_size(360, 640)
    w.present()
    settle_frames()
    try:
        w._activate(w.list, w.rows[0])
        settle_frames()
        for enabled in (False, True):
            settings.set_property("gtk-enable-animations", enabled)
            w.contact_switcher.set_active_name("notes")
            assert not w.contact_views.get_transition_running()
            settle_frames()
            assert not w.profile_view.get_first_child()
            assert not w.contact_views.get_transition_running()
            scroll = w.reader.get_ancestor(Gtk.ScrolledWindow).get_vadjustment()
            scroll.set_value(670)
            settle_frames()
            w._begin_edit()
            settle_frames()
            buffer = w.editor.get_buffer()
            cursor = buffer.get_iter_at_mark(buffer.get_insert())
            line = w.editor.get_iter_location(cursor)
            visible = w.editor.get_visible_rect()
            assert 0 < cursor.get_line() < 60
            assert visible.y <= line.y and line.y + line.height <= visible.y + visible.height
            if enabled:
                buffer.insert_at_cursor("修改")
                w._save()
            else:
                w._request_cancel_edit()
            settle_frames()
            assert scroll.get_value() == 670
            w.contact_switcher.set_active_name("profile")
            settle_frames()
        w.contact_switcher.set_active_name("notes")
        w.contact_switcher.set_active_name("profile")
        w.contact_switcher.set_active_name("notes")
        w._activate(w.list, w.rows[1])
        assert w.key == "b" and not w.contact_views.get_transition_running()
        assert w.contact_switcher.get_active_name() == "profile"
        w.contact_switcher.set_active_name("notes")
        w._lock()
        assert not w.reader.get_text() and not w.views.get_mapped()
        settle_frames()
        assert w.lock_page.get_mapped()
    finally:
        w.destroy()
        settings.set_property("gtk-enable-animations", False)


if __name__ == "__main__":
    app = Adw.Application(application_id="io.github.jasonl111.Forest.Keyboard",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-enable-animations", False)
    check_navigation_positions(app, settings)
    settings.set_property("gtk-decoration-layout", ":close")
    settings.set_property("gtk-xft-dpi", 144 * 1024)
    check_reading_position(app, settings)
    check(app)
    app.quit()
