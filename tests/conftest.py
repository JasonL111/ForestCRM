import shutil
import sys
from pathlib import Path

import pytest

sys.dont_write_bytecode = True

FIXTURES = Path(__file__).parent / "fixtures" / "library"


@pytest.fixture
def lib_dir(tmp_path):
    """A fresh copy of the fictional test library."""
    dst = tmp_path / "library"
    shutil.copytree(FIXTURES, dst)
    return dst


TESTS_DIR = Path(__file__).parent


@pytest.fixture(autouse=True)
def chinese_ui(monkeypatch):
    """Tests read forest's Chinese text whatever the machine's locale; a test
    that wants English sets it itself, and every test starts in Chinese."""
    from forest import i18n
    monkeypatch.setattr(i18n, "system_language", lambda environ=None: i18n.ZH)
    i18n.set_language(i18n.ZH)
    yield
    i18n.set_language(i18n.ZH)


def bwrap_works() -> bool:
    """Whether the real bwrap can make a sandbox on this machine."""
    import subprocess
    from forest.llm import sandbox
    bw = sandbox.bwrap_path()
    if not bw:
        return False
    r = subprocess.run([bw, "--unshare-all", "--unshare-user", "--ro-bind", "/usr", "/usr",
                        "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/lib", "/lib",
                        "--", "/usr/bin/true"], capture_output=True)
    return r.returncode == 0


@pytest.fixture
def stand_in_bwrap(tmp_path, monkeypatch):
    """forest never runs llama-server outside the sandbox.  Where the real
    bwrap can't make one (cloud containers), the tests that start the fake
    server run it through tests/fake_bwrap.py instead, which reads forest's
    bwrap command line and isolates nothing.  Returns a function that swaps
    in a bwrap that always fails (like a system that forbids user namespaces)
    or none at all."""
    from forest.llm import sandbox
    d = tmp_path / "bwrap-bin"
    d.mkdir()
    fake = d / "bwrap"
    fake.write_text(f'#!/bin/sh\nexec /usr/bin/python3 -I {TESTS_DIR / "fake_bwrap.py"} "$@"\n')
    fake.chmod(0o755)
    broken = d / "bwrap-broken"
    broken.write_text("#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2\nexit 1\n")
    broken.chmod(0o755)
    working = sandbox.bwrap_path if bwrap_works() else (lambda: str(fake))
    monkeypatch.setattr(sandbox, "bwrap_path", working)

    def use(kind="broken"):
        """"broken", "missing", or "fake" to go back to the working one."""
        chosen = {"broken": lambda: str(broken), "missing": lambda: None, "fake": working}[kind]
        monkeypatch.setattr(sandbox, "bwrap_path", chosen)
    return use


# A real modal dialog in a test waits for a click that never comes.  Qt's
# nested event loop never hands control back to Python, so pytest-timeout's
# signal method cannot stop it and the whole suite stops at that test.  While
# a test runs, a Qt timer (which does run inside that nested loop) closes any
# modal dialog still open after MODAL_LIMIT seconds and fails the test with
# its title, so the rest of the suite carries on.  Tests answer dialogs
# through fakes (FakePrompter, ask_choice) or close them from a timer within
# milliseconds, far below the limit.
MODAL_LIMIT = 5.0


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    if "PySide6.QtWidgets" not in sys.modules:
        return (yield)
    import time
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:
        return (yield)
    seen: dict[int, float] = {}
    stuck: list[str] = []

    def check():
        w = QApplication.activeModalWidget()
        if w is None:
            return
        first = seen.setdefault(id(w), time.monotonic())
        if time.monotonic() - first >= MODAL_LIMIT:
            stuck.append(w.windowTitle() or type(w).__name__)
            w.close()
            if hasattr(w, "reject"):
                w.reject()

    timer = QTimer()
    timer.setInterval(250)
    timer.timeout.connect(check)
    timer.start()

    def fail_if_stuck():
        timer.stop()
        if stuck:
            pytest.fail(f"a modal dialog waited {MODAL_LIMIT:g} s for a click and was closed: "
                        + ", ".join(repr(t) for t in stuck) + " (answer it with a fake in the test)",
                        pytrace=False)

    try:
        result = yield
    except Exception:
        fail_if_stuck()
        raise
    fail_if_stuck()
    return result


# PySide6 can crash while the interpreter shuts down, after every test has
# passed and the results are written (Qt freeing widgets after Python's own
# objects are gone).  Once pytest is completely done, leave without that
# teardown, keeping pytest's exit status, so a clean run never ends in a
# segfault.
_exit_status = None


def pytest_sessionfinish(session, exitstatus):
    global _exit_status
    _exit_status = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    if _exit_status is not None and "PySide6.QtWidgets" in sys.modules:
        import os
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_exit_status)
