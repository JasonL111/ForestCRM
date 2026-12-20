"""Restarting forest after a language change (relaunch.py): which command
runs again, and what the exec passes on to it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from forest import relaunch

PY = sys.executable
SRC = str(Path(__file__).resolve().parent.parent / "src")


def test_bin_forest_launcher():
    # bin/forest: python3 -I -B -c CODE <src> [library]; the code pops <src>.
    code = "import sys; ..."
    orig = [PY, "-I", "-B", "-c", code, "/repo/src", "/home/me/library"]
    assert relaunch.command(PY, orig, ["-c", "/home/me/library"]) == [PY, "-I", "-B", "-c", code, "/repo/src"]
    assert relaunch.command(PY, orig[:-1], ["-c"]) == [PY, "-I", "-B", "-c", code, "/repo/src"]


def test_module_launchers():
    # The AppImage's launcher and the Flatpak's forest.sh both run -m forest.
    main = "/app/lib/forest/forest/__main__.py"
    assert relaunch.command(PY, ["python3", "-m", "forest"], [main]) == [PY, "-m", "forest"]
    assert relaunch.command(PY, [PY, "-I", "-B", "-m", "forest", "lib"], [main, "lib"]) == [PY, "-I", "-B", "-m", "forest"]


def test_unsure_means_none(tmp_path):
    main = "/x/forest/__main__.py"
    assert relaunch.command("", ["python3", "-m", "forest"], [main]) is None
    assert relaunch.command("python3", ["python3", "-m", "forest"], [main]) is None       # not absolute
    assert relaunch.command(str(tmp_path / "gone"), ["p", "-m", "forest"], [main]) is None
    plain = tmp_path / "plain"
    plain.write_text("")
    plain.chmod(0o644)
    assert relaunch.command(str(plain), ["p", "-m", "forest"], [main]) is None              # not executable
    assert relaunch.command(PY, [], [main]) is None                                      # embedded
    assert relaunch.command(PY, ["python3"], [main]) is None                             # nothing to rerun
    assert relaunch.command(PY, ["p", "-m", "forest", "a"], [main, "b"]) is None          # disagree
    assert relaunch.command(PY, ["p", "lib"], [main, "x", "lib"]) is None                 # more args than ran


def _child(script: str, *args: str) -> dict:
    """Run ``script`` with forest importable; it restarts into a reporter."""
    out = subprocess.run([PY, "-I", "-c", textwrap.dedent(script), SRC, *args],
                         capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


# The restarted program is /bin/sh, which (unlike Python) leaves signals as it
# finds them: it reports its own descriptors and its ignored and blocked signals.
REPORT = r"""
fds=""; for f in /proc/$$/fd/*; do fds="$fds,${f##*/}"; done
while read -r key value; do
  case $key in SigIgn:) ign=$value ;; SigBlk:) blk=$value ;; esac
done < /proc/$$/status
printf '{"fds": [%s], "ign": "%s", "blk": "%s"}\n' "${fds#,}" "$ign" "$blk"
"""


@pytest.mark.skipif(not (os.path.isdir("/proc/self/fd") and os.path.isfile("/bin/sh")), reason="needs /proc")
def test_restart_replaces_the_process_and_passes_nothing_on():
    got = _child("""
        import os, signal, sys
        sys.path.insert(0, sys.argv.pop(1))
        from forest import relaunch
        os.dup2(os.open("/dev/null", os.O_RDONLY), 50)   # inheritable, as a C library might leave one
        signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR1])
        relaunch.restart(["/bin/sh", "-c", sys.argv[1]])
        """, REPORT)
    # Only stdin, stdout, stderr and the shell's own (the listing it reads).
    assert got["fds"][:3] == [0, 1, 2] and 50 not in got["fds"]
    ign, blk = int(got["ign"], 16), int(got["blk"], 16)
    assert not ign & (1 << (13 - 1))                   # SIGPIPE back to the default
    assert blk == 0                                    # nothing blocked


def test_restart_keeps_the_process_id():
    out = subprocess.run([PY, "-I", "-c", textwrap.dedent("""
        import os, sys
        sys.path.insert(0, sys.argv.pop(1))
        from forest import relaunch
        print(os.getpid(), flush=True)
        relaunch.restart([sys.executable, "-I", "-S", "-c", "import os; print(os.getpid())"])
        """), SRC], capture_output=True, text=True, timeout=60, check=True).stdout.split()
    assert out[0] == out[1]


def test_restart_failure_leaves_this_process_as_it_was(tmp_path):
    import signal
    before = signal.getsignal(signal.SIGPIPE)
    with pytest.raises(OSError):
        relaunch.restart([str(tmp_path / "missing")])
    assert signal.getsignal(signal.SIGPIPE) == before
    with pytest.raises(OSError):
        relaunch.restart(["relative/path"])
    with pytest.raises(OSError):
        relaunch.restart([])
