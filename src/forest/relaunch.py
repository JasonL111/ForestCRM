"""Start forest again after it has quit: 设置 › 界面语言 › 现在重启.

Every window is built in one language, so a new interface language needs a
fresh start.  A restart is an ordinary quit first (MainWindow.closeEvent:
unsaved changes are asked about, an encrypted library is locked, the model
is stopped; cancelling the question cancels the restart), then this process
replaces itself with the command that started it:

* The command is ``sys.executable`` with the interpreter's arguments from
  ``sys.orig_argv``, up to where forest's own arguments begin.  That is what
  the launcher ran (bin/forest in a checkout or in the AppImage, forest.sh
  in the Flatpak), so the new forest gets the same Python, the same flags
  (``-I`` isolation included) and the same environment.  A library named on
  the command line is left off: forest reopens the library it last had
  open, which is the one that was on screen.
* It is an exec, not a child process.  The new forest keeps this process
  id, so it stays inside the Flatpak sandbox and inside the mounted
  AppImage, which both end when the first process exits.
* No shell runs, and nothing is added to the command line or the
  environment.  Every descriptor except stdin, stdout and stderr is closed
  by the exec, and the memory of this run is replaced as a whole, so no key,
  note or socket of this run reaches the next one.

When the command cannot be worked out for certain, ``command()`` returns
None, and forest asks the user to reopen it rather than guessing.
"""

from __future__ import annotations

import os
import signal
import sys


def command(executable: str | None = None, orig_argv: list[str] | None = None,
            argv: list[str] | None = None) -> list[str] | None:
    """The argv that starts this forest again, or None if unsure."""
    executable = sys.executable if executable is None else executable
    orig = list(getattr(sys, "orig_argv", []) if orig_argv is None else orig_argv)
    args = list(sys.argv if argv is None else argv)
    if not executable or not os.path.isabs(executable):
        return None
    if not os.path.isfile(executable) or not os.access(executable, os.X_OK):
        return None
    if not orig or not args:
        return None
    own = len(args) - 1                       # forest's own arguments: the library, if given
    keep = len(orig) - own
    if keep < 2:                              # nothing but the interpreter: no program to run again
        return None
    if own and orig[keep:] != args[1:]:       # the two lists disagree: don't guess
        return None
    if any(not isinstance(a, str) or "\0" in a for a in orig[:keep]):
        return None
    return [executable, *orig[1:keep]]


def _close_on_exec() -> None:
    """Mark every descriptor above stderr close-on-exec.  Raises OSError when
    they cannot be listed, so that nothing of this run is passed on."""
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 2:
            try:
                os.set_inheritable(fd, False)
            except OSError:               # the descriptor of the listing itself, already closed
                pass


def restart(cmd: list[str]) -> None:
    """Replace this process with ``cmd``.  Only returns by raising OSError."""
    if not cmd or not os.path.isabs(cmd[0]):
        raise OSError("no command")
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass
    _close_on_exec()
    # Signals as the first start had them: Python ignores these two, and an
    # ignored signal would stay ignored through the exec.
    sigs = [s for s in (getattr(signal, n, None) for n in ("SIGPIPE", "SIGXFSZ")) if s is not None]
    before = {s: signal.signal(s, signal.SIG_DFL) for s in sigs}
    mask = signal.pthread_sigmask(signal.SIG_SETMASK, [])
    try:
        os.execv(cmd[0], cmd)
    except OSError:
        for s, handler in before.items():
            signal.signal(s, handler)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        raise
