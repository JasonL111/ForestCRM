"""GTK file selection for the native library and sandboxed builds."""
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, GObject, Gtk

from ..i18n import tr


def requires_portal():
    # A malformed Flatpak marker must never opt a sandbox into a local dialog.
    return os.path.lexists("/.flatpak-info") or "SNAP" in os.environ


def choose_file(parent, method, *, title, cancellable, done, initial_name=None, filters=None):
    """Deliver (Gio.File, None), (None, None) on dismissal, or (None, error)."""
    if requires_portal():
        dialog = Gtk.FileDialog(title=title, modal=True)
        if initial_name:
            dialog.set_initial_name(initial_name)
        if filters:
            dialog.set_filters(filters)

        def finished(source, result):
            try:
                file = getattr(source, method + "_finish")(result)
            except GLib.Error as error:
                cancelled = (error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                             or error.matches(Gtk.DialogError.quark(), Gtk.DialogError.CANCELLED)
                             or error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED))
                done(None, None if cancelled else error)
            else:
                done(file, None)

        getattr(dialog, method)(parent, cancellable, finished)
        return

    # The native launcher disables process dumps before GTK starts. Some
    # portals cannot inspect /proc/<pid>/root afterwards. GtkFileDialog may
    # then wait forever for a reply. GTK 4's in-process chooser avoids the
    # portal for this request only, without weakening process protection.
    action = {"open": Gtk.FileChooserAction.OPEN, "save": Gtk.FileChooserAction.SAVE,
              "select_folder": Gtk.FileChooserAction.SELECT_FOLDER}[method]
    dialog = Gtk.FileChooserDialog(title=title, transient_for=parent, modal=True,
                                   destroy_with_parent=True, action=action)
    dialog.add_button(tr("取消"), Gtk.ResponseType.CANCEL)
    dialog.add_button(tr("保存") if method == "save" else tr("打开"), Gtk.ResponseType.ACCEPT)
    dialog.set_default_response(Gtk.ResponseType.ACCEPT)
    if initial_name:
        dialog.set_current_name(initial_name)
    if filters:
        for file_filter in filters:
            dialog.add_filter(file_filter)

    def close(*_):
        if cancellable is not None:
            GObject.signal_handler_disconnect(cancellable, cancel_id)
        dialog.destroy()

    def response(chooser, result):
        file = chooser.get_file() if result == Gtk.ResponseType.ACCEPT else None
        close()
        done(file, None)

    # All cancellations here come from the GTK thread on lock or teardown.
    # Gio.Cancellable.disconnect() would block inside a cancellation handler.
    if cancellable is not None:
        if cancellable.is_cancelled():
            dialog.destroy()
            return
        cancel_id = GObject.Object.connect(cancellable, "cancelled", close)
    dialog.connect("response", response)
    dialog.present()
