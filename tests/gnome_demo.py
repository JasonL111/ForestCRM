"""Launch the isolated GNOME design preview with disposable sample notes."""
from __future__ import annotations

import json
from datetime import date
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> int:
    if len(sys.argv) != 1:
        print("The Forest GNOME preview does not accept a library path.", file=sys.stderr)
        return 2

    from forest.harden import disable_core_dumps
    disable_core_dumps()

    from forest.i18n import language_as, system_language, tr

    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio
        if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 7):
            raise ImportError("libadwaita < 1.7")
    except (ImportError, ValueError):
        with language_as(system_language()):
            print(tr("需要 PyGObject、GTK 4 和 libadwaita 1.7 或更高版本。可用 --qt 启动 Qt 版。"), file=sys.stderr)
        return 1

    from forest.gnome.window import ForestWindow
    from forest.vault import Library
    from forest.gnome.library_adapter import LibraryAdapter

    with TemporaryDirectory(prefix="forest-gnome-demo-") as directory:
        root = Path(directory)
        (root / "people").mkdir()
        library = Library(root)
        data = (Path(__file__).parent / "fixtures" / "preview_contacts.json").read_text(encoding="utf-8")
        fixed_day = date(2027, 3, 12)
        for index, (key, name, role, note) in enumerate(json.loads(data)):
            person = library.create_person(key, name, [("role", role)])
            person.set_body(note + "\n")
            if index == 0:
                person.set("next_contact", "2027-03-12")
                person.set("location", "River District")
                person.set("birthday", "1994-07-26")
                person.set("important_dates", ['["Seed swap", "2027-04-17", "yearly", 7]'])
            elif index == 1:
                person.set("next_contact", "2027-03-15")
            elif index == 2:
                person.set("last_contact", "2027-03-10")
            library.save(person)

        session = LibraryAdapter()
        session.open(root)
        app = Adw.Application(
            application_id="io.github.jasonl111.Forest.Preview",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )

        def activate(application):
            window = application.get_active_window() or ForestWindow(application, session, today=lambda: fixed_day)
            window.present()

        app.connect("activate", activate)
        try:
            return app.run([sys.argv[0]])
        finally:
            session.close()


if __name__ == "__main__":
    raise SystemExit(main())
