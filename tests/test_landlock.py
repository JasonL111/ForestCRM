"""Defensive policy tests; no real notes, devices or network access needed."""

import errno
import shutil
import tempfile
from pathlib import Path
import subprocess
import sys

import pytest

from forest.llm import landlock, subsandbox_guard


@pytest.mark.parametrize("error", sorted(landlock.UNAVAILABLE))
def test_abi_probe_returns_unavailable_only_for_known_errors(monkeypatch, error):
    def fail(*_args):
        raise OSError(error, "not available")

    monkeypatch.setattr(landlock, "_call", fail)
    assert landlock.abi_version() == 0
    monkeypatch.setattr(landlock, "_call",
                        lambda *_: (_ for _ in ()).throw(OSError(errno.EINVAL, "unexpected")))
    with pytest.raises(OSError) as exc:
        landlock.abi_version()
    assert exc.value.errno == errno.EINVAL


@pytest.mark.parametrize("abi", [1, 2, 3, 8])
def test_mask_and_syscall_order(tmp_path, monkeypatch, abi):
    import ctypes

    model = tmp_path / "model"
    model.write_bytes(b"")
    fd = landlock.os.open(model, landlock.os.O_PATH | landlock.os.O_CLOEXEC)
    calls = []

    def record(_function, *args):
        if args[0].value == landlock.CREATE:
            calls.append("create")
            mask = ctypes.cast(args[1], ctypes.POINTER(ctypes.c_uint64)).contents.value
            assert bool(mask & landlock.REFER) == (abi >= 2)
            assert bool(mask & landlock.TRUNCATE) == (abi >= 3)
            return fd
        if args[0].value == landlock.ADD:
            assert args[1].value == fd and args[2].value == 1
            rule = ctypes.cast(args[3], ctypes.POINTER(landlock.PathRule)).contents
            assert ctypes.sizeof(rule) == 12
            assert rule.allowed_access == landlock.READ
            assert rule.parent_fd != fd
            calls.append("allow")
        elif args[0].value == 38:
            assert args[1].value == 1
            calls.append("no-new-privs")
        else:
            assert args[0].value == landlock.RESTRICT and args[1].value == fd
            calls.append("restrict")

    monkeypatch.setattr(landlock, "_call", record)
    landlock.restrict([(str(model), landlock.READ | landlock.LIST)], abi)
    assert calls == ["create", "allow", "no-new-privs", "restrict"]


@pytest.mark.parametrize("flatpak", [False, True])
def test_rules_open_system_and_gpu_but_never_home_or_data(monkeypatch, flatpak):
    seen = []
    monkeypatch.setattr(landlock, "abi_version", lambda: 11)
    monkeypatch.setattr(landlock, "restrict", lambda rules, abi: seen.extend(rules))
    landlock.install("/models/model.gguf", "/run/app", key="/dev/null", flatpak=flatpak)
    rules = dict(seen)
    home = str(Path.home())
    for path, rights in rules.items():
        assert not path.startswith(("/home", "/root", "/var", "/mnt", "/media")), path
        assert path != home and not path.startswith(home + "/"), path
        if path not in ("/usr", "/app", "/opt/llama"):
            assert not rights & landlock.EXECUTE, path
    assert rules["/run/app"] == landlock.LIST | landlock.MAKE_SOCK | landlock.REMOVE_FILE
    assert "/run" not in rules and "/" not in rules and "/dev" not in rules
    for system in ("/etc", "/sys", "/proc"):
        if Path(system).exists():
            assert rules[system] == landlock.READ_TREE
    if Path("/dev/dri").is_dir():
        # libdrm lists /dev/dri to find the GPU; every node in it can be opened
        assert rules["/dev/dri"] == landlock.READ_TREE | landlock.WRITE
    # only bwrap's private /tmp is scratch space, never the Flatpak's shared one
    assert ("/tmp" in rules) == (not flatpak)


def test_supported_bwrap_setup_error_aborts_before_exec(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(landlock, "abi_version", lambda: 3)

    def refuse(*_args):
        raise OSError(errno.EPERM, "setup refused")

    monkeypatch.setattr(landlock, "restrict", refuse)
    monkeypatch.setattr(landlock.os, "execve", lambda *_: pytest.fail("unsafe exec"))
    assert landlock.main([str(tmp_path / "model"), str(tmp_path), "", "--", "/usr/bin/true"]) == 121
    assert landlock.FAILURE in capsys.readouterr().err


def test_flatpak_checks_then_landlock_and_refuses_enforcement_error(tmp_path, monkeypatch, capsys):
    actions = []
    model = str(tmp_path / "model")
    launch = ["--ro", model, "--rw", str(tmp_path), "--", "/usr/bin/true"]
    monkeypatch.setattr(subsandbox_guard, "run_checks", lambda _opts: actions.append("guard"))
    monkeypatch.setattr(subsandbox_guard.resource, "setrlimit", lambda *_: actions.append("core"))

    def refuse(model_path, socket_dir, *, flatpak):
        assert (model_path, socket_dir, flatpak) == (model, str(tmp_path), True)
        actions.append("landlock")
        raise OSError(errno.EPERM, "setup refused")

    monkeypatch.setattr(subsandbox_guard.runpy, "run_path", lambda _p: {"install": refuse})
    monkeypatch.setattr(subsandbox_guard.os, "execve", lambda *_: pytest.fail("unsafe exec"))
    assert subsandbox_guard.main(launch) == subsandbox_guard.FAIL_EXIT
    assert actions == ["guard", "core", "landlock"]
    assert "Landlock 附加隔离失败" in capsys.readouterr().out


def test_disposable_child_enforces_policy_if_kernel_exposes_landlock(tmp_path):
    # Inside bwrap /tmp is the sandbox's own scratch space and the helper lets
    # the model write there, so the fixtures live outside /tmp.
    base = Path(tempfile.mkdtemp(prefix=".landlock-probe-", dir=Path(__file__).parent))
    try:
        _probe_landlock(base)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _probe_landlock(base):
    model, other, run = (base / n for n in ("model", "other", "run"))
    model.write_bytes(b"mock model")
    other.write_bytes(b"unrelated fixture")
    run.mkdir()
    probe = r"""
import os, socket, sys
model, other, run, enforced = sys.argv[1:]
assert open(model, 'rb').read() == b'mock model'
if enforced == "yes":
    path = os.path.join(run, 'test.sock')
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(path)
        listener.listen()
    os.unlink(path)
    for filename, mode in ((other, 'rb'), (model, 'ab'), (os.path.join(run, 'x'), 'wb')):
        try:
            with open(filename, mode):
                pass
        except PermissionError:
            continue
        raise AssertionError(f"unexpected access to {os.path.basename(filename)}")
"""
    abi = landlock.abi_version()
    r = subprocess.run([sys.executable, "-I", "-B", "-S", landlock.__file__,
                        str(model), str(run), "", "--", "/usr/bin/python3",
                        "-I", "-B", "-S", "-c", probe,
                        str(model), str(other), str(run), "yes" if abi else "no"],
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    if abi:
        assert f"{landlock.STATUS} active (ABI {abi})" in r.stderr
    else:
        assert f"{landlock.STATUS} unavailable; primary sandbox retained" in r.stderr
    # It is the helper + exec child, never the test/GUI process, that is confined.
    assert other.read_bytes() == b"unrelated fixture"
