"""The Flatpak package: detection, the sub-sandbox command line, the guard that
runs inside the sub-sandbox, and the rule that the package never runs the
model without a sandbox.  None of this needs Flatpak installed; the live
checks are in flatpak/README.md (forest-check-sandbox)."""

import os
import stat
import sys
from pathlib import Path

import pytest

from forest import flatpak, uninstall
from forest.llm import flatpak_sandbox as fs
from forest.llm import sandbox
from forest.llm import subsandbox_guard as guard
from forest.llm.models import ModelStore
from forest.llm.server import LaunchOptions, LlamaServer, ServerError

APP = "io.github.jasonl111.Forest"
INFO = f"""[Application]
name={APP}
runtime=runtime/org.kde.Platform/x86_64/6.11

[Instance]
instance-id=1234
"""


@pytest.fixture
def in_flatpak(tmp_path, monkeypatch):
    info = tmp_path / "flatpak-info"
    info.write_text(INFO)
    monkeypatch.setattr(flatpak, "INFO", info)
    home = tmp_path / "home"
    app = home / ".var" / "app" / APP
    for d in ("config", "data", "cache", ".local/state"):
        (app / d).mkdir(parents=True)
    run = tmp_path / "run"
    (run / "app" / APP).mkdir(parents=True)
    os.chmod(run, 0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(app / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(app / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(app / ".local/state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    return app


# ---------------------------------------------------------------- detection
def test_outside_flatpak(tmp_path, monkeypatch):
    monkeypatch.setattr(flatpak, "INFO", tmp_path / "missing")
    assert not flatpak.inside() and flatpak.app_id() == ""
    assert flatpak.runtime_root() is None


def test_inside_flatpak(in_flatpak, tmp_path):
    assert flatpak.inside() and flatpak.app_id() == APP
    assert flatpak.app_dir() == in_flatpak
    assert flatpak.runtime_root() == in_flatpak / ".runtime"


@pytest.mark.parametrize("name", ["", "forest", "a.b", "../../x.y.z", "a.b.c;rm"])
def test_bad_app_ids_are_not_flatpak(tmp_path, monkeypatch, name):
    info = tmp_path / "info"
    info.write_text(f"[Application]\nname={name}\n")
    monkeypatch.setattr(flatpak, "INFO", info)
    assert not flatpak.inside()


# --------------------------------------------------------------- spawn argv
def test_spawn_argv(tmp_path, in_flatpak):
    model = in_flatpak / "data/forest/models/m.gguf"
    run = tmp_path / "run/app" / APP / "forest/run"
    a = fs.spawn_argv("/usr/bin/flatpak-spawn", "/app/bin/llama-server", model, run, 7,
                      ["-m", str(model)])
    head = a[:a.index(flatpak.PYTHON)]
    for opt in ("--sandbox", "--no-network", "--watch-bus", "--clear-env",
                "--sandbox-flag=share-gpu", f"--sandbox-expose-path-ro={model}",
                f"--sandbox-expose-path={run}", "--forward-fd=7"):
        assert opt in head
    # nothing else is exposed, and no flag that weakens the sandbox
    exposed = [x for x in head if x.startswith("--sandbox-expose")]
    assert exposed == [f"--sandbox-expose-path-ro={model}", f"--sandbox-expose-path={run}"]
    assert not any(x.startswith(("--host", "--share-pids", "--expose-pids", "--env=LLAMA",
                                 "--app-path", "--usr-path")) for x in head)
    assert [x for x in head if x.startswith("--sandbox-flag")] == ["--sandbox-flag=share-gpu"]
    # the guard runs first, isolated, then llama-server
    i = a.index(flatpak.PYTHON)
    assert a[i:i + 4] == [flatpak.PYTHON, "-I", "-S", flatpak.GUARD]
    tail = a[a.index("--") + 1:]
    assert tail == ["/app/bin/llama-server", "-m", str(model)]
    assert "--hidden" in a and str(in_flatpak / "config/forest") in a


def test_spawn_argv_without_gpu(tmp_path):
    a = fs.spawn_argv("/usr/bin/flatpak-spawn", "/app/bin/llama-server", tmp_path / "m",
                      tmp_path, None, [], gpu=False)
    assert not any(x.startswith("--sandbox-flag") for x in a)
    assert "--gpu" not in a and not any(x.startswith("--forward-fd") for x in a)


@pytest.mark.parametrize("server", ["/home/x/llama-server", "llama-server", "/tmp/llama-server"])
def test_spawn_argv_refuses_server_outside_app(tmp_path, server):
    with pytest.raises(fs.SubSandboxError):
        fs.spawn_argv("/usr/bin/flatpak-spawn", server, tmp_path / "m", tmp_path, None, [])


def test_spawn_env_is_only_the_bus(monkeypatch):
    monkeypatch.setenv("LLAMA_ARG_HOST", "0.0.0.0")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    env = fs.env()
    assert set(env) <= {"PATH", "LANG", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"}


# -------------------------------------------------------------------- guard
def _info(**ctx):
    lines = [f"[Application]\nname={APP}\n", "[Context]"]
    lines += [f"{k}={v}" for k, v in ctx.items()]
    return "\n".join(lines) + "\n"


def test_guard_accepts_a_tight_sandbox():
    guard.check_info(_info(shared="ipc;", devices="dri;"), True, [])
    guard.check_info(_info(filesystems="/m/model.gguf:ro;/run/x;"), False, ["/m/model.gguf", "/run/x"])


@pytest.mark.parametrize("ctx, gpu", [
    ({"shared": "network;ipc;"}, True),
    ({"sockets": "wayland;"}, True),
    ({"sockets": "session-bus;"}, True),
    ({"devices": "all;"}, True),
    ({"devices": "dri;"}, False),
    ({"devices": "kvm;dri;"}, True),
    ({"filesystems": "home;"}, True),
    ({"filesystems": "xdg-documents;"}, True),
    ({"filesystems": "/m/model.gguf;/home/u/notes;"}, True),
])
def test_guard_refuses_loose_contexts(ctx, gpu):
    with pytest.raises(guard.Refused):
        guard.check_info(_info(**ctx), gpu, ["/m/model.gguf"])


def test_guard_refuses_bus_policy_and_non_flatpak():
    with pytest.raises(guard.Refused):
        guard.check_info(_info() + "[Session Bus Policy]\norg.freedesktop.Notifications=talk\n", True, [])
    with pytest.raises(guard.Refused):
        guard.check_info("[Context]\nshared=\n", True, [])


def test_guard_network(tmp_path):
    dev = tmp_path / "dev"
    head = "Inter-|   Receive\n face |bytes    packets\n"
    dev.write_text(head + "    lo: 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n")
    guard.check_network(str(dev))
    dev.write_text(head + "    lo: 0 0\n  eth0: 1 2\n")
    with pytest.raises(guard.Refused):
        guard.check_network(str(dev))
    with pytest.raises(guard.Refused):
        guard.check_network(str(tmp_path / "missing"))


def test_guard_home_shows_only_the_exposed_path(tmp_path):
    home = tmp_path / "home"
    model = home / ".var/app" / APP / "data/forest/models/m.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"x")
    guard.check_home(str(home), [str(model), "/run/user/1000/app/x/forest/run"])
    (home / ".var/app" / APP / "config").mkdir()
    with pytest.raises(guard.Refused):
        guard.check_home(str(home), [str(model)])
    (home / ".var/app" / APP / "config").rmdir()
    (home / "notes").mkdir()
    with pytest.raises(guard.Refused):
        guard.check_home(str(home), [str(model)])


def test_guard_empty_home_ok_and_missing_exposed_refused(tmp_path):
    guard.check_home(str(tmp_path / "nohome"), [])
    with pytest.raises(guard.Refused):
        guard.check_home(str(tmp_path / "nohome"), [str(tmp_path / "nohome/a/m.gguf")])


def test_guard_exposed_files(tmp_path):
    m = tmp_path / "m.gguf"
    m.write_bytes(b"x")
    if os.geteuid() != 0:            # root can write anything; skip the ro check then
        os.chmod(m, 0o444)
        guard.check_exposed([str(m)], [str(tmp_path)])
    with pytest.raises(guard.Refused):
        guard.check_exposed([str(tmp_path / "missing")], [])
    with pytest.raises(guard.Refused):
        guard.check_exposed([], [str(tmp_path / "missing")])


def test_guard_hidden_and_document_portal(tmp_path):
    run = tmp_path / "run"
    (run / "doc").mkdir(parents=True)
    guard.check_hidden([str(tmp_path / "nope")], [str(run)])
    with pytest.raises(guard.Refused):
        guard.check_hidden([str(run)], [])
    (run / "doc" / "abc123").mkdir()
    with pytest.raises(guard.Refused):
        guard.check_hidden([], [str(run)])


@pytest.mark.parametrize("argv", [
    [], ["--", "llama-server"], ["--", "/home/x/llama-server"], ["--ro", "rel", "--", "/app/bin/x"],
    ["--bogus", "--", "/app/bin/x"],
])
def test_guard_parse_refuses(argv):
    with pytest.raises(guard.Refused):
        guard.parse(argv)


def test_guard_main_refuses_outside_flatpak(capsys):
    # This test machine is not a Flatpak sandbox: the guard must refuse and
    # must not exec the command.
    code = guard.main(["--", "/usr/bin/true"])
    out = capsys.readouterr().out
    assert code == guard.FAIL_EXIT and out.startswith(guard.MARKER)
    assert fs.guard_failure(out)


# ------------------------------------------------------- never unsandboxed
@pytest.fixture
def model_store(tmp_path):
    return ModelStore(tmp_path / "models", tmp_path / "hashes.json")


def test_flatpak_never_starts_without_sandbox(in_flatpak, model_store, monkeypatch):
    """No flatpak-spawn: refuse, and never fall back to bwrap or a bare run."""
    import subprocess
    monkeypatch.setattr(fs, "spawn_path", lambda: None)
    monkeypatch.setattr(sandbox, "bwrap_path", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("started a process"))
    srv = LlamaServer(model_store, root=in_flatpak / "run")
    m = model_store.dir / "x.gguf"
    with pytest.raises(ServerError, match="flatpak-spawn"):
        srv.start(type("M", (), {"path": m, "name": "x"})(),
                  LaunchOptions(server=flatpak.SERVER, backend=flatpak.BACKEND), verify=False)
    assert srv.proc is None


def test_flatpak_ignores_a_custom_server_path(in_flatpak, tmp_path):
    from forest import settings as settings_mod
    from forest.gui.llm_control import ModelController
    s = settings_mod.Settings()
    s.server_path = str(tmp_path / "evil" / "llama-server")
    s.backend = "ROCm0"
    ctl = ModelController.__new__(ModelController)
    ctl.settings = s
    ctl.bundle_root = tmp_path
    ch = ctl.server_choice()
    assert ch.path == flatpak.SERVER and ch.builtin and ch.root is None
    assert ctl.effective_backend() == flatpak.BACKEND
    assert ctl.is_bundle()


def test_flatpak_self_test_without_flatpak_spawn(in_flatpak, model_store, monkeypatch):
    monkeypatch.setattr(fs, "spawn_path", lambda: None)
    srv = LlamaServer(model_store)
    m = type("M", (), {"path": in_flatpak / "data/m.gguf", "name": "m"})()
    r = srv.self_test(LaunchOptions(server=flatpak.SERVER, backend=flatpak.BACKEND), m)
    assert not r.ok and "flatpak-spawn" in r.reason


def test_flatpak_self_test_refuses_a_weak_sandbox(in_flatpak, model_store, monkeypatch, tmp_path):
    """A flatpak-spawn that ignores every option (runs the command straight
    away, with network and the whole home directory) must lead to a refusal
    from the guard, not to a running llama-server."""
    fake = tmp_path / "flatpak-spawn"
    fake.write_text("#!/bin/sh\nwhile [ \"${1#-}\" != \"$1\" ]; do shift; done\nexec \"$@\"\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(fs, "spawn_path", lambda: str(fake))
    monkeypatch.setattr(flatpak, "PYTHON", sys.executable)
    monkeypatch.setattr(flatpak, "GUARD", guard.__file__)
    m = in_flatpak / "data/forest/models/m.gguf"
    m.parent.mkdir(parents=True)
    m.write_bytes(b"x")
    srv = LlamaServer(model_store)
    r = srv.self_test(LaunchOptions(server="/usr/bin/true", backend=flatpak.BACKEND),
                      type("M", (), {"path": m, "name": "m"})())
    assert not r.ok and "隔离环境不合格" in r.reason


def test_exit_hint_names_the_guard(model_store):
    srv = LlamaServer(model_store)
    srv._tail.append(f"{guard.MARKER} 隔离环境里还有网络")
    srv.proc = type("P", (), {"poll": lambda self: guard.FAIL_EXIT})()
    assert "隔离环境里还有网络" in srv.exit_hint()


# ---------------------------------------------------------------- uninstall
def test_uninstall_plan_inside_flatpak(in_flatpak, tmp_path):
    (in_flatpak / "config/forest").mkdir()
    (in_flatpak / "data/forest/models").mkdir(parents=True)
    (in_flatpak / ".local/state/forest").mkdir()
    (in_flatpak / "cache/fontconfig").mkdir()
    root = flatpak.runtime_root()
    root.mkdir()
    items = {it.label: it for it in uninstall.plan([])}
    assert items["设置"].path == in_flatpak / "config/forest"
    assert items["模型和记录"].path == in_flatpak / "data/forest"
    assert items["日志"].path == in_flatpak / ".local/state/forest"
    assert items["缓存"].path == in_flatpak / "cache"
    assert items["运行时"].path == root
    assert "菜单项" not in items and "图标" not in items
    assert not any(it.blocked for it in items.values())
    notes = dict(uninstall.program_notes())
    assert APP in notes["程序"] and "flatpak uninstall --delete-data" in notes["程序"]
    assert "flatpak uninstall" in uninstall.done_message()
