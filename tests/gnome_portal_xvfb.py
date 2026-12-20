"""Drive only the three test chooser windows in the isolated CI Xvfb session."""
from inspect import getsource
import os
import subprocess
from time import sleep
from gnome_portal_wayland import lookup, run_chooser


def identify(folder):
    # System Python has Gio. The fixture driver uses the pinned 3.13 wheels.
    code = "import os,sys\n" + getsource(lookup) + "\nprint(lookup(sys.argv[1]))"
    return subprocess.check_output(["/usr/bin/python3", "-I", "-c", code, folder], text=True).strip()


def drive(title, folder=None):
    def x(*args):
        return subprocess.check_output(["xdotool", *args], text=True, timeout=20).strip()

    window = x("search", "--sync", "--onlyvisible", "--name", "^" + title + "$")
    assert window.isdigit()
    x("windowfocus", "--sync", window)
    sleep(.5)
    if not folder:
        x("key", "Escape")
        return
    # Leave Recent, where GTK disables the Select button on a fresh profile.
    x("key", "alt+Home")
    sleep(.5)
    x("key", "ctrl+l")
    sleep(.25)
    x("key", "ctrl+a")
    x("type", "--delay", "10", str(folder) + "/")
    sleep(.6)
    assert x("getwindowfocus") == window
    x("key", "Return")
    for _ in range(30):
        sleep(.2)
        visible = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "^" + title + "$"],
                                 capture_output=True, text=True, timeout=5)
        if visible.returncode == 1 and not visible.stderr:
            return
        assert visible.stdout.strip() == window
    raise RuntimeError("GTK did not confirm the directory")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or "xvfb-run" not in os.environ.get("XAUTHORITY", ""):
        raise SystemExit("Only for the isolated CI display")
    run_chooser(identify, drive)
