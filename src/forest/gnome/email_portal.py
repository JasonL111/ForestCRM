"""Compose only. A portal method reply is a handle, not a successful launch."""
import uuid

from gi.repository import Gio, GLib

SERVICE = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
REQUEST = "org.freedesktop.portal.Request"


class Compose:
    def __init__(self, done):
        self.done = done
        self.cancel = Gio.Cancellable()
        self.subscription = self.timer = self.handle = None

    def start(self, addresses, subject, body):
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            token = "forest" + uuid.uuid4().hex
            sender = self.bus.get_unique_name()[1:].replace(".", "_")
            self.watch(f"{PATH}/request/{sender}/{token}")
            options = {"handle_token": GLib.Variant("s", token),
                       "subject": GLib.Variant("s", subject),
                       "body": GLib.Variant("s", body)}
            if addresses:
                options["addresses"] = GLib.Variant("as", addresses)
            self.timer = GLib.timeout_add_seconds(120, self.timeout)
            self.bus.call(SERVICE, PATH, "org.freedesktop.portal.Email", "ComposeEmail",
                          GLib.Variant("(sa{sv})", ("", options)), GLib.VariantType.new("(o)"),
                          Gio.DBusCallFlags.NONE, 10000, self.cancel, self.reply)
        except GLib.Error:
            self.finish(False)

    def watch(self, path):
        if self.subscription:
            self.bus.signal_unsubscribe(self.subscription)
        self.handle = path
        self.subscription = self.bus.signal_subscribe(
            SERVICE, REQUEST, "Response", path, None, Gio.DBusSignalFlags.NONE, self.response)

    def reply(self, bus, result):
        try:
            path, = bus.call_finish(result).unpack()
        except GLib.Error:
            self.finish(False)
            return
        if self.done and path != self.handle:
            self.watch(path)

    def response(self, bus, sender, path, interface, signal, params):
        self.handle = None
        self.finish(params.unpack()[0] == 0)

    def timeout(self):
        self.timer = None
        self.finish(False)
        return False

    def close(self):
        self.done = None
        self.cancel.cancel()
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.subscription:
            self.bus.signal_unsubscribe(self.subscription)
            self.subscription = None
        if self.handle:
            self.bus.call(SERVICE, self.handle, REQUEST, "Close", None, None,
                          Gio.DBusCallFlags.NONE, 1000, None, None)
            self.handle = None

    def finish(self, ok):
        if done := self.done:
            self.close()
            done(ok)
