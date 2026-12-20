"""Exercise native settings in disposable XDG directories, never the user's files."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from gnome_smoke import ForestWindow, Session, capture, settle_frames, widget_descendants
from gnome_assistant_preview import tab_to
from gi.repository import Adw, Gio, GLib, Gtk

from forest import i18n, paths, settings
from forest.gnome.preferences import PreviewPreferences


def wait_for(predicate):
    context = GLib.MainContext.default()
    until = monotonic() + 4
    while not predicate():
        assert monotonic() < until, "Timed out waiting for preferences"
        context.iteration(False)
        sleep(0.005)


def open_settings(window):
    window.lookup_action("preferences").activate(None)
    dialog = window.get_visible_dialog()
    assert isinstance(dialog, PreviewPreferences) and dialog.get_search_enabled()
    settle_frames()
    return dialog


def layout(width, height, lang):
    window = Adw.Window(default_width=width, default_height=height)
    dialog = PreviewPreferences(language=1 if lang == "zh" else 2, due_days=365,
                                set_language=lambda _: None, set_due_days=lambda _: None,
                                ui_language=lang)
    window.present()
    dialog.present(window)
    try:
        for name, target in (("general", dialog.language), ("reminders", dialog.due),
                             ("privacy", dialog.remove_row)):
            dialog.set_visible_page_name(name)
            settle_frames()
            assert target.get_mapped() and target.get_title()
            assert target.get_accessible_role() != Gtk.AccessibleRole.NONE
            window.set_focus(None)
            tab_to(dialog, window, target, name)
            mapped, bounds = target.compute_bounds(window)
            assert mapped and 0 < window.get_width() <= width and bounds.get_x() >= -1
            assert bounds.get_x() + bounds.get_width() <= window.get_width() + 1
            clipped = [label.get_text() for label in widget_descendants(dialog)
                       if isinstance(label, Gtk.Label) and label.get_mapped()
                       and label.get_layout().is_ellipsized()]
            assert not clipped, (name, lang, clipped)
            capture(window, f"forest-gnome-settings-{name}-{width}-{lang}.png")
    finally:
        dialog.force_close()
        window.destroy()


def respond(dialog, response):
    prompt = dialog.prompt
    wait_for(prompt.get_mapped)
    label = prompt.get_response_label(response)
    button = next(w for w in widget_descendants(prompt)
                  if isinstance(w, Gtk.Button) and w.get_label() == label)
    button.emit("clicked")
    wait_for(lambda: dialog.prompt is not prompt and not prompt.get_mapped())


def verify(app):
    settings.save(settings.Settings(library="/fictional", model="keep.gguf", ui_language="en"))
    model = paths.models_dir() / "sample<1>.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"synthetic")
    digest = sha256(model.read_bytes()).hexdigest()
    window = ForestWindow(app, Session())
    window.present()
    dialog = open_settings(window)
    assert dialog.language.get_selected() == 2
    dialog.language.set_selected(1)
    assert window.save_button.get_label() == "保存"
    settle_frames()
    assert dialog.get_title() == "设置" and dialog.language_sample.get_title().endswith("简体中文")
    assert dialog.due.get_numeric()
    dialog.due.set_value(14)
    assert window.due_days == settings.load().due_days == 14
    assert settings.load().ui_language == "zh" and settings.load().model == "keep.gguf"
    assert settings.load().library == "/fictional" and not window.session.writes
    assert settings.settings_path().stat().st_mode & 0o777 == 0o600
    with patch.object(settings, "save", side_effect=OSError):
        dialog.due.set_value(30)
        dialog.language.set_selected(2)
        assert dialog.due.get_value() == 14 and dialog.language.get_selected() == 1
    dialog.close()
    settle_frames()
    window.destroy()

    window = ForestWindow(app, Session())
    window.present()
    assert window.language == 1 and window.due_days == 14 and i18n.language() == "zh"
    dialog = open_settings(window)
    dialog.set_visible_page_name("privacy")
    settle_frames()
    row, _ = dialog.files[0]
    assert row.get_title() == model.name and not row.get_use_markup()
    row.emit("activated")
    dialog.prompt.get_extra_child().set_text("abc")
    assert not dialog.prompt.get_response_enabled("confirm")
    dialog.prompt.get_extra_child().set_text("0" * 64)
    respond(dialog, "confirm")
    wait_for(lambda: not dialog.busy)
    assert not dialog.store.recorded()
    row.emit("activated")
    dialog.prompt.get_extra_child().set_text(digest.upper())
    respond(dialog, "confirm")
    wait_for(lambda: not dialog.busy)
    assert dialog.store.recorded() == {model.name: digest}
    with patch("forest.gnome.preferences.uninstall.remove") as remove:
        dialog.remove_row.emit("activated")
        assert dialog.prompt.get_default_response() == dialog.prompt.get_close_response() == "cancel"
        assert str(paths.config_dir()) in dialog.prompt.get_body()
        respond(dialog, "cancel")
        remove.assert_not_called()
        window.pending["a"] = "unsaved"
        dialog.remove_row.emit("activated")
        assert dialog.prompt is None
        window.pending.clear()

    started, release, finished = Event(), Event(), Event()

    def slow_hash(*_, **kwargs):
        started.set()
        release.wait(3)
        finished.set()
        return "0" * 64

    with patch("forest.gnome.preferences.sha256_file", slow_hash):
        row.emit("activated")
        respond(dialog, "confirm")
        wait_for(started.is_set)
        window._lock()
        # Redaction is synchronous, even while the closing animation runs.
        assert not row.get_title() and not dialog.files
        release.set()
        wait_for(finished.is_set)
        settle_frames()
        wait_for(lambda: window.get_visible_dialog() is None)
        assert dialog.store.recorded() == {model.name: digest}
    window.destroy()

    with patch("forest.gnome.preferences.bundle.appimage", return_value=Path("/fake.AppImage")), \
            patch("forest.gnome.preferences.bundle.menu_state", side_effect=["absent", "this"]), \
            patch("forest.gnome.preferences.bundle.add_to_menu") as add:
        window = ForestWindow(app, Session())
        window.present()
        dialog = open_settings(window)
        assert dialog.menu.get_activatable()
        dialog.menu.emit("activated")
        add.assert_called_once_with(Path("/fake.AppImage"))
        assert not dialog.menu.get_activatable()
        with patch("forest.gnome.preferences.uninstall.remove", return_value=[]) as remove:
            dialog.remove_row.emit("activated")
            remove.assert_not_called()
            respond(dialog, "confirm")
            remove.assert_called_once()
        window.destroy()

    with patch("forest.gnome.preferences.flatpak.inside", return_value=True):
        window = ForestWindow(app, Session())
        window.present()
        dialog = open_settings(window)
        assert dialog.remove_row is None and dialog.image is None
        dialog.files[0][0].emit("activated")
        settle_frames()
        entry = dialog.prompt.get_extra_child()
        entry.set_text(digest)
        window._lock()
        assert not entry.get_text()
        wait_for(lambda: window.get_visible_dialog() is None)
        window.destroy()


def main():
    app = Adw.Application(application_id="io.github.jasonl111.Forest.PreferencesSmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    gtk = Gtk.Settings.get_default()
    dpi = gtk.get_property("gtk-xft-dpi")
    gtk.set_property("gtk-xft-dpi", round((dpi if dpi > 0 else 96 * 1024) * 1.5))
    with TemporaryDirectory() as tmp, patch.dict("os.environ", {
        f"XDG_{key}_HOME": str(Path(tmp) / key) for key in ("CONFIG", "DATA", "STATE")
    }):
        for width, height in ((360, 294), (960, 680)):
            for lang in ("en", "zh"):
                layout(width, height, lang)
        gtk.set_property("gtk-xft-dpi", dpi)
        verify(app)
    app.quit()
    print("GTK preferences persistence, layout, trust, uninstall and lock passed")


if __name__ == "__main__":
    main()
