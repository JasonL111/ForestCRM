"""Exercise the extracted native test archive in an isolated Xvfb session."""
import json
import os
from pathlib import Path
from shutil import which
from subprocess import Popen, run
import sys
from tempfile import TemporaryDirectory
from time import sleep

from gi.repository import Gio, GLib


def check(program):
    package = program.parents[1] / "src" / "forest" / "gnome"
    assert not (package / "__main__.py").exists()
    assert not (package / "preview_contacts.json").exists()
    with TemporaryDirectory() as home:
        # An upgrade must leave the previous Qt settings and library untouched.
        config = Path(home) / "forest" / "settings.json"
        config.parent.mkdir()
        root = Path(home) / "old library"
        (root / "people").mkdir(parents=True)
        note = root / "people" / "sample.md"
        original = b"---\nname: Sample\n---\nExisting note\n"
        note.write_bytes(original)
        saved = json.dumps(dict(library=str(root), recent_libraries=[str(root)],
                                ui_language="zh", due_days=14, backend="Vulkan0"))
        config.write_text(saved, encoding="utf-8")
        env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=home, XDG_DATA_HOME=home,
                   XDG_CACHE_HOME=home, GSETTINGS_BACKEND="memory")
        env.pop("FOREST_UI", None)
        with Popen([str(program)], cwd=home, env=env) as process:
            try:
                for _ in range(100):
                    assert process.poll() is None, "launcher exited before opening a window"
                    result = run(["xdotool", "search", "--onlyvisible", "--all", "--pid",
                                  str(process.pid), "--name", "^Forest$"], capture_output=True)
                    if result.returncode == 0:
                        break
                    sleep(.1)
                else:
                    raise AssertionError("No Forest window")
                window = result.stdout.splitlines()[0].decode()
                if which("xprop"):
                    props = run(["xprop", "-id", window, "WM_CLASS", "_NET_WM_ICON"],
                                capture_output=True, check=True).stdout
                    assert b"io.github.jasonl111.Forest" in props
                    assert b"_NET_WM_ICON(CARDINAL)" in props
                # The sample app also has a window named Forest. Require
                # the native library application on this private bus.
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                owner, = bus.call_sync(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                    "GetConnectionUnixProcessID", GLib.Variant("(s)", ("io.github.jasonl111.Forest",)),
                    GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NONE, 2000, None,
                ).unpack()
                assert owner == process.pid
                run(["xdotool", "windowfocus", window], check=True)
                run(["xdotool", "key", "ctrl+q"], check=True)
                assert process.wait(timeout=10) == 0
                assert config.read_text(encoding="utf-8") == saved
                assert note.read_bytes() == original
            finally:
                if process.poll() is None:
                    process.terminate()


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(strict=True))
