"""Process hardening applied at start-up (decision 12 in the design notes).

* RLIMIT_CORE = 0: no core file is written by the kernel or kept by
  systemd-coredump, which honours the limit it receives with %c.
* PR_SET_DUMPABLE = 0: the kernel will not dump this process, and other
  processes of the same user cannot ptrace it or read /proc/<pid>/mem.

Both are best effort: a failure is reported to the caller, never fatal.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import resource

PR_SET_DUMPABLE = 4
PR_GET_DUMPABLE = 3


def disable_core_dumps() -> dict[str, bool]:
    result = {"rlimit_core": False, "not_dumpable": False}
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        result["rlimit_core"] = True
    except (ValueError, OSError):
        pass
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0:
            result["not_dumpable"] = libc.prctl(PR_GET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        pass
    return result


def ptrace_restricted() -> bool:
    """A successful exec resets dumpability. Yama is a host policy."""
    from pathlib import Path
    try:
        return int(Path("/proc/sys/kernel/yama/ptrace_scope").read_text()) >= 1
    except (OSError, ValueError):
        return False


def private_diagnostics(*, qt: bool = True) -> None:
    """Keep untrusted text, filenames and tracebacks out of desktop logs."""
    import sys
    import threading

    def report(*_):
        if sys.stderr is not None:
            sys.stderr.write("forest: unexpected error (details omitted)\n")

    sys.excepthook = report
    sys.unraisablehook = report
    threading.excepthook = report
    if qt:
        from PySide6.QtCore import qInstallMessageHandler
        qInstallMessageHandler(lambda *_: None)
