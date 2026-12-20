"""Event log in ~/.local/state/forest/forest.log (mode 0600).

Only fixed event names and a few numbers or short values from the program
itself (backend, exit code).  Never note text,
questions, answers, people's names, or llama-server output (spec 4.6).
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path

from . import paths

MAX_BYTES = 256 * 1024
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.:+-]{0,64}$")
EVENTS = frozenset({
    "app_start", "app_exit",
    "model_download_start", "model_download_done", "model_download_failed",
    "model_verify_ok", "model_verify_failed", "model_trusted", "model_deleted",
    "sandbox_check_failed",
    "gpu_fallback_cpu",
    "server_start", "server_ready", "server_stop", "server_exit",
    "assistant_request", "assistant_done", "assistant_stopped", "assistant_error",
    "export_done", "export_failed",
})


def log_path() -> Path:
    return paths.state_dir() / "forest.log"


def event(name: str, path: Path | None = None, **fields: object) -> None:
    if name not in EVENTS:
        raise ValueError(f"unknown log event {name!r}")
    parts = [dt.datetime.now().astimezone().isoformat(timespec="seconds"), name]
    for k, v in sorted(fields.items()):
        s = str(v)
        if not _SAFE_VALUE.match(s):
            raise ValueError(f"log value for {k!r} is not a plain token")
        parts.append(f"{k}={s}")
    line = (" ".join(parts) + "\n").encode("ascii")
    path = path or log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.exists() and path.stat().st_size > MAX_BYTES:
            os.replace(path, path.with_suffix(".log.1"))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass  # logging must never break the app
