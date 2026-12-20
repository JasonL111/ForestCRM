"""Running as the Flatpak package (flatpak/ in this repository).

Inside Flatpak a few things differ from a git checkout:

* llama-server is the one built into the package, /app/bin/llama-server,
  and only the Vulkan backend is built (ROCm is not packaged).
* bubblewrap cannot run inside the Flatpak sandbox.  The model runs in a
  Flatpak sub-sandbox instead (``flatpak-spawn --sandbox``, see
  llm/flatpak_sandbox.py).  If that cannot be made, the model does not start;
  there is no unsandboxed fallback in the package.
* The XDG directories already point into ~/.var/app/<app id>/, so
  paths.py needs no change.  The socket directory moves to
  ~/.var/app/<app id>/.runtime, because the sub-sandbox can only be
  given paths that also exist outside the app's own sandbox.

Detection reads /.flatpak-info, which Flatpak writes into every sandbox and
which a process outside a sandbox cannot fake without root.
"""

from __future__ import annotations

import configparser
import os
from pathlib import Path

INFO = Path("/.flatpak-info")
SERVER = "/app/bin/llama-server"
BACKEND = "Vulkan0"
# The guard is run by path with ``python3 -I -S`` inside the sub-sandbox, so
# it must not import anything from forest.
GUARD = "/app/lib/forest/forest/llm/subsandbox_guard.py"
PYTHON = "/usr/bin/python3"


def _info() -> configparser.ConfigParser | None:
    try:
        text = INFO.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(text)
    except configparser.Error:
        return None
    return cp


def app_id() -> str:
    """The Flatpak application id, or "" outside Flatpak."""
    cp = _info()
    if cp is None:
        return ""
    name = cp.get("Application", "name", fallback="")
    # an application id is reverse DNS: letters, digits, _ - and dots
    if name.count(".") >= 2 and all(c.isalnum() or c in "._-" for c in name):
        return name
    return ""


def inside() -> bool:
    return bool(app_id())


def app_dir() -> Path:
    """~/.var/app/<app id>: everything the package writes for this user."""
    return Path.home() / ".var" / "app" / app_id()


def runtime_root() -> Path | None:
    """~/.var/app/<app id>/.runtime, or None without XDG_RUNTIME_DIR."""
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not base or not os.path.isabs(base) or not inside():
        return None
    # The portal can bind a real path in the per-app directory. The outer
    # sandbox's /run/user tree is a separate mount in the child.
    return app_dir() / ".runtime"
