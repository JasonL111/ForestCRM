"""GTK folder dialog smoke demo; never loads a library or reads chosen files."""
from __future__ import annotations

import sys


FIXTURE_NAME = "forest-gnome-portal-fixture"


def main() -> int:
    if len(sys.argv) != 1:
        print("The folder portal demo does not accept any arguments.", file=sys.stderr)
        return 2

    from ..harden import disable_core_dumps

    disable_core_dumps()
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, Gtk

    from .folder_picker import select_folder

    # No registration/forwarding of arguments to a running contact preview.
    app = Adw.Application(application_id="io.github.jasonl111.Forest.Preview",
                           flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(application):
        if (existing := application.get_active_window()) is not None:
            existing.present()
            return
        window = Adw.ApplicationWindow(application=application, title="Forest Preview",
                                       default_width=480, default_height=330)
        layout = Adw.ToolbarView()
        layout.add_top_bar(Adw.HeaderBar())
        page = Adw.StatusPage(
            icon_name="folder-symbolic",
            title="Test the Folder Portal",
            description=f"Choose only the disposable QA folder named {FIXTURE_NAME}. "
                        "The demo will not open the folder or read its contents.",
        )
        button = Gtk.Button(label="Choose Test Folder…", halign=Gtk.Align.CENTER)
        button.add_css_class("suggested-action")
        button.add_css_class("pill")
        page.set_child(button)
        layout.set_content(page)
        window.set_content(layout)

        def done(path, error):
            button.set_sensitive(True)
            if error is not None:
                title, detail = "Folder Not Selected", "The folder chooser or grant is unavailable."
            elif path is None:
                title, detail = "Selection Cancelled", "Nothing was opened."
            elif path.name != FIXTURE_NAME:
                title, detail = "Not the Test Folder", "Nothing was opened. Choose the disposable fixture."
            else:
                title, detail = "Test Selection Received", "No folder contents were opened."
            page.set_title(title)
            page.set_description(detail)

        def choose(_button):
            button.set_sensitive(False)
            select_folder(window, title="Choose the Disposable QA Folder", done=done)

        button.connect("clicked", choose)
        window.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
