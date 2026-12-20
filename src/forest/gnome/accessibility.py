"""Screen reader announcements that cannot crash the app."""
from __future__ import annotations

import os

from gi.repository import Gio, GLib, Gtk

_bus_ready: bool | None = None


def _accessibility_bus_ready() -> bool:
    # GTK 4.14 (Ubuntu 24.04) crashes in Gtk.Accessible.announce() when no
    # accessibility bus is running, as on CI or in a minimal session.  A
    # GNOME desktop always has one; Flatpak passes it in AT_SPI_BUS_ADDRESS.
    global _bus_ready
    if _bus_ready is None:
        _bus_ready = False
        if os.environ.get("GTK_A11Y") == "none":
            return False
        if os.environ.get("AT_SPI_BUS_ADDRESS"):
            _bus_ready = True
            return True
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            for method, args in (("NameHasOwner", GLib.Variant("(s)", ("org.a11y.Bus",))),
                                 ("ListActivatableNames", None)):
                reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                      "org.freedesktop.DBus", method, args, None,
                                      Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
                if reply is True or (isinstance(reply, list) and "org.a11y.Bus" in reply):
                    _bus_ready = True
                    break
        except GLib.Error:
            pass
    return _bus_ready


def announce(widget: Gtk.Widget, text: str) -> None:
    """Ask screen readers to speak ``text`` without moving keyboard focus."""
    # Gtk.Accessible.announce was added in GTK 4.14.
    if hasattr(widget, "announce") and _accessibility_bus_ready():
        widget.announce(text, Gtk.AccessibleAnnouncementPriority.MEDIUM)
