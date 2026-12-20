#!/usr/bin/env python3
"""Guided, synthetic-only acceptance for the installed Forest GNOME Flatpak."""
from configparser import ConfigParser
from pathlib import Path
import os
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

APP = "io.github.jasonl111.Forest.Preview"
FIXTURE_NAME = "forest-gnome-portal-fixture"
DBUS = ("gdbus", "call", "--session")
# Exactly the manifest's finish-args: window (Wayland, X11 fallback), GPU and opt-in model downloads.
EXPECTED_CONTEXT = {
    "sockets": {"wayland", "fallback-x11", "pulseaudio"},
    "shared": {"ipc", "network"},
    "devices": {"dri"},
}


class CheckFailed(RuntimeError):
    """A prerequisite or hands-on checkpoint could not be confirmed."""


def read_command(*args):
    return subprocess.run(args, capture_output=True, text=True,
                          check=True, timeout=15).stdout.strip()


def check_permissions(raw):
    config = ConfigParser(interpolation=None)
    config.read_string(raw)
    if "Context" not in config:
        raise CheckFailed("No installed Flatpak permissions were reported.")
    granted = {key: {item for item in value.split(";") if item.strip()}
               for key, value in config["Context"].items()}
    granted = {key: items for key, items in granted.items() if items}
    # Flatpak also serializes x11 when fallback-x11 is enabled. Never
    # accept x11 on its own, which would grant it even on Wayland.
    if "fallback-x11" in granted.get("sockets", set()):
        granted["sockets"].discard("x11")
    if granted != EXPECTED_CONTEXT:
        raise CheckFailed("Preview must have only the manifest's window, GPU and model download grants.")
    if config.defaults() or any(dict(config[s]) for s in config.sections() if s != "Context"):
        raise CheckFailed("Preview has unexpected policy sections.")


def preflight():
    # Do not count Xvfb, X11, or a display variable alone as GNOME Wayland.
    runtime, display = os.environ.get("XDG_RUNTIME_DIR"), os.environ.get("WAYLAND_DISPLAY")
    if os.environ.get("XDG_SESSION_TYPE") != "wayland" or not runtime or not display:
        raise CheckFailed("Use a signed-in GNOME Wayland desktop.")
    if not stat.S_ISSOCK((Path(runtime) / display).stat().st_mode):
        raise CheckFailed("The Wayland display socket is unavailable.")
    shell = read_command(*DBUS, "--dest", "org.freedesktop.DBus", "--object-path",
                         "/org/freedesktop/DBus", "--method",
                         "org.freedesktop.DBus.NameHasOwner", "org.gnome.Shell")
    if shell != "(true,)":
        raise CheckFailed("GNOME Shell is not present on the session bus.")
    check_permissions(read_command("flatpak", "info", "--user", "--show-permissions", APP))
    # Overrides widen or replace effective permissions independently of the manifest.
    for installation in ("--user", "--system"):
        for app in ((), (APP,)):
            if read_command("flatpak", "override", installation, "--show", *app):
                raise CheckFailed("Flatpak overrides exist. Use a clean QA session; none were changed.")
    for service, path, interface in (
        ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
         "org.freedesktop.portal.FileChooser"),
        ("org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents",
         "org.freedesktop.portal.Documents"),
    ):
        read_command(*DBUS, "--dest", service, "--object-path", path, "--method",
                     "org.freedesktop.DBus.Properties.Get", interface, "version")
    print("Preflight passed: GNOME Shell, Wayland, both portal interfaces and preview-only sandbox.")


def confirm(label):
    if input(f"{label} [type yes only if observed]: ").strip().lower() != "yes":
        raise CheckFailed("Checkpoint not confirmed; acceptance is incomplete.")


def launch_and_check(command, *checkpoints):
    switches = () if command is None else (f"--command={command}",)
    with subprocess.Popen(("flatpak", "run", "--user", *switches, APP)) as child:
        try:
            for checkpoint in checkpoints:
                if child.poll() is not None:
                    raise CheckFailed("Preview exited before the checkpoint.")
                confirm(checkpoint)
            input("Close this preview window, then press Enter here: ")
            if child.wait(timeout=15):
                raise CheckFailed("Preview did not exit cleanly.")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()


def main():
    if len(sys.argv) != 1 or not sys.stdin.isatty():
        print("Run this without arguments from a terminal on the QA desktop.", file=sys.stderr)
        return 2
    try:
        preflight()
        with TemporaryDirectory(prefix="forest-gnome-qa-", dir="/tmp") as temp:
            good = Path(temp) / FIXTURE_NAME
            wrong = Path(temp) / "unrelated-empty-folder"
            good.mkdir(mode=0o700)
            wrong.mkdir(mode=0o700)
            print("Use Ctrl+L in the picker for these paths only. Never select a real library.")
            print(f"Expected fixture: {good}\nWrong-name fixture: {wrong}", flush=True)
            launch_and_check(
                "forest-gnome-portal-demo",
                "Open the picker and press Escape. Did it say Selection Cancelled?",
                "Open it again and select the wrong-name fixture. Did it say Not the Test Folder?",
                "Open it again and select the expected fixture. Did it say Test Selection Received "
                "without listing its contents or showing its path?",
            )
            launch_and_check(
                None,
                "Use Ctrl+F, type part of a sample contact name, then Enter. "
                "Does the matching contact open with no need for a mouse?",
                "Press Ctrl+L. Did the sample contacts and note disappear? "
                "Does tabbing leave locked notes and the editor inaccessible?",
            )
        print("Manual checkpoints passed. Temporary folders removed. Existing portal grants not reset.")
        print("Real libraries, model execution, and screen-reader output were not tested.")
        return 0
    except (CheckFailed, OSError, ValueError, subprocess.SubprocessError, EOFError,
            KeyboardInterrupt) as error:
        print(f"Not accepted: {error or 'interrupted'}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
