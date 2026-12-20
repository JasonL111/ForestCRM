# Forest GNOME tab icons

The four main tabs (Contacts, Today, Assistant, Quick notes) use 16×16
symbolic icons from this directory. They keep Forest-specific names so their
meaning does not change with the system theme version; GTK still recolors
them with the current foreground color, so they follow dark mode, high
contrast and the accent color. Other controls use stock Adwaita icons by
name. The app icon is not part of this directory.

| File | Tab | Source | License |
| --- | --- | --- | --- |
| `forest-preview-contacts-symbolic.svg` | Contacts | Adwaita `system-users-symbolic`, path data unchanged | LGPL-3.0 or CC-BY-SA-3.0 |
| `forest-preview-today-symbolic.svg` | Today | Adwaita `x-office-calendar-symbolic`, path data unchanged | LGPL-3.0 or CC-BY-SA-3.0 |
| `forest-preview-capture-symbolic.svg` | Quick notes | Adwaita `document-edit-symbolic`, path data unchanged | LGPL-3.0 or CC-BY-SA-3.0 |
| `forest-preview-assistant-symbolic.svg` | Assistant | Drawn for Forest after Adwaita `chat-message-new-symbolic`: same bubble outline, plus sign replaced by two text lines | LGPL-3.0 or CC-BY-SA-3.0 |

Adwaita icons: © GNOME Project, <https://www.gnome.org>. They come from
adwaita-icon-theme 46.0, which is dual-licensed under the GNU LGPL v3 or
Creative Commons Attribution-Share Alike 3.0 (“When attributing the artwork,
using ‘GNOME Project’ is enough”). Forest uses them under the LGPL v3 option,
which is compatible with the repository’s AGPL-3.0-or-later license; the
changes are limited to the SVG wrapper (one fill color, `#2e3436`, no
metadata). The assistant icon is a derivative and carries the same terms.

The window registers this directory on the display icon theme before creating
either view stack. The checkout uses this directory directly; the local
Flatpak manifest copies it, with the surrounding Python package, to
`/app/lib/forest/gnome/icons`. The native SVG loader must be available in the
runtime. CI checks the lookup’s selected file and its SVG decode, not just the
name’s presence in the theme index, and `tests/test_gnome_icons.py` checks that
every icon here is a plain 16×16 symbolic SVG listed in this file.
