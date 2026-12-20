"""Host driver for a disposable, explicitly selected encrypted Flatpak fixture."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import secrets
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

from gnome_portal_grant import NAME, BEFORE, AFTER
from forest.vault.encrypted import PrivateLibrary

APP = "io.github.jasonl111.Forest"
HERE = Path(__file__).resolve().parent


def preflight():
    if not __debug__ or len(sys.argv) != 1 or not sys.stdin.isatty():
        raise RuntimeError("Use an interactive terminal without arguments")
    if os.environ.get("XDG_SESSION_TYPE") != "wayland" or not stat.S_ISSOCK(
            (Path(os.environ["XDG_RUNTIME_DIR"]) / os.environ["WAYLAND_DISPLAY"]).stat().st_mode):
        raise RuntimeError("A GNOME Wayland desktop is required")
    policy = runpy.run_path(str(HERE.parent / "flatpak/gnome-preview-wayland-qa.py"))
    read = policy["read_command"]
    if read(*policy["DBUS"], "--dest", "org.freedesktop.DBus", "--object-path",
            "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.NameHasOwner",
            "org.gnome.Shell") != "(true,)":
        raise RuntimeError("GNOME Shell not found")
    policy["check_permissions"](read("flatpak", "info", "--user", "--show-permissions", APP))
    for installation in ("--user", "--system"):
        for target in ((), (APP,)):
            if read("flatpak", "override", installation, "--show", *target):
                raise RuntimeError("Use a clean QA session without overrides")


def lookup(folder):
    # The test host asks Documents about its own fixture. Do not trust an ID
    # or a host path supplied by the chooser or the sandboxed process.
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    result = bus.call_sync("org.freedesktop.portal.Documents",
                           "/org/freedesktop/portal/documents",
                           "org.freedesktop.portal.Documents", "Lookup",
                           GLib.Variant("(ay)", (os.fsencode(folder) + b"\0",)),
                           GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NONE, 5000, None)
    document_id, = result.unpack()
    if not document_id:
        raise RuntimeError("No independent grant for the fixture")
    return document_id


@contextmanager
def fixture(parent):
    folder = parent / NAME
    parent.mkdir()
    password = secrets.token_hex(24)
    token = secrets.token_hex(32)
    lib = PrivateLibrary.create(folder, password)
    try:
        contact = lib.create_person("qa", "QA")
        contact.set_body(BEFORE)
        lib.save(contact)
    finally:
        lib.lock()
    (folder / ".forest-qa").write_text(token)
    yield folder, token, password
    reopened = PrivateLibrary.unlock(folder, password)
    try:
        assert reopened.scan().people[0].body == AFTER
    finally:
        reopened.lock()


def run_chooser(identify, drive=None):
    source = (HERE / "gnome_portal_grant.py").read_text()
    command = ["flatpak", "run", "--user", "--command=python3", "--env=PYTHONPATH=/app/lib/forest",
               APP, "-P", "-B", "-c", source]
    with TemporaryDirectory(prefix="forest-portal-", dir="/tmp") as temp, \
            fixture(Path(temp) / "sample") as (folder, token, password):
        decoy = Path(temp) / "empty" / NAME
        decoy.mkdir(parents=True)
        print("Use only these temporary paths. In the chooser use Ctrl+L.")
        print("1. Cancel.\n2. Empty decoy:", decoy, "\n3. Encrypted fixture:", folder, flush=True)
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                if drive:
                    drive("Cancel the chooser")
                    drive("Choose the empty decoy", decoy)
                assert child.stdout.readline().strip() == "DECOY"
                print(identify(decoy), file=child.stdin, flush=True)
                if drive:
                    drive("Choose the encrypted fixture", folder)
                assert child.stdout.readline().strip() == "LOOKUP"
                print(json.dumps(dict(expected_id=identify(folder), token=token, password=password)),
                      file=child.stdin, flush=True)
                assert child.wait(timeout=90) == 0
            finally:
                if child.poll() is None:
                    child.terminate()
    print("Portal save, lock and host reopen passed. No production library was opened.")


if __name__ == "__main__":
    preflight()
    run_chooser(lookup)
