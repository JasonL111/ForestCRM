"""llama-server in a Flatpak sub-sandbox (used only inside the Flatpak package).

bubblewrap cannot run inside Flatpak, so the package uses Flatpak's own
sub-sandbox: ``flatpak-spawn --sandbox``.  The Flatpak portal starts a new,
fully sandboxed instance of this same app with:

* no network (``--no-network``) and no filesystem access at all;
* only the GPU (``--sandbox-flag=share-gpu``), no display, sound or D-Bus;
* one model file, read-only (``--sandbox-expose-path-ro``), and its voice
  part, read-only, when you downloaded one;
* the socket directory, read-write (``--sandbox-expose-path``);
* the API key as an inherited pipe (``--forward-fd``), never a file;
* an empty environment (``--clear-env``);
* ``--watch-bus``: it is killed when forest exits, even by SIGKILL.

The command it runs is subsandbox_guard.py, which checks from the inside
that the sub-sandbox really is like that and only then becomes llama-server.
If flatpak-spawn is missing, the portal refuses, or a check fails, the model
does not start.  There is no unsandboxed fallback.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .. import flatpak
from ..i18n import tr
from . import argv as argvmod
from .presets import CPU_BACKEND
from .subsandbox_guard import FAIL_EXIT, MARKER

def missing_reason(backend: str) -> str:
    """The reason when the chosen GPU backend is not there."""
    return tr("隔离环境里没找到 {backend}。可能是显卡驱动没有进到 Flatpak 里，"
              "也可能这台机器本来就没有可用的 Vulkan 显卡。", backend=backend)


class SubSandboxError(RuntimeError):
    pass


def spawn_path() -> str | None:
    return shutil.which("flatpak-spawn", path="/usr/bin:/app/bin")


def env() -> dict[str, str]:
    """What flatpak-spawn itself needs: the session bus, to reach the portal.
    Nothing else of forest's environment is passed on."""
    out = {"PATH": "/usr/bin:/app/bin", "LANG": "C.UTF-8"}
    for k in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        v = os.environ.get(k, "")
        if v:
            out[k] = v
    return out


def hidden_paths() -> list[str]:
    """Paths that must not be visible inside the sub-sandbox; the guard
    checks each one.  (The notes library is not listed: its path is not
    needed, because nothing under the home directory except the way to the
    model file may be visible at all, and the document portal must be empty.)"""
    from .. import paths
    return [str(paths.config_dir()), str(paths.state_dir())]


def spawn_argv(spawn: str, server: str, model: Path, socket_dir: Path, key_fd: int | None,
               inner_args: list[str], *, gpu: bool = True, digest: str | None = None,
               voice: Path | None = None, voice_digest: str | None = None) -> list[str]:
    server_path = Path(server)
    if not server_path.is_absolute() or not str(server_path).startswith(("/app/", "/usr/")):
        raise SubSandboxError(tr("llama-server 不在 Flatpak 应用里"))
    model = Path(model)
    socket_dir = Path(socket_dir)
    if not model.is_absolute() or not socket_dir.is_absolute():
        raise SubSandboxError(tr("内部错误：路径不是绝对路径"))
    if voice is not None:
        voice = Path(voice)
        if not voice.is_absolute():
            raise SubSandboxError(tr("内部错误：路径不是绝对路径"))
        if (digest is None) != (voice_digest is None):
            raise SubSandboxError(tr("内部错误：语音组件没有对应的 SHA-256"))
    a = [spawn, "--sandbox", "--no-network", "--watch-bus", "--clear-env",
         "--env=LANG=C.UTF-8", "--directory=/"]
    if gpu:
        a.append("--sandbox-flag=share-gpu")
    a.append(f"--sandbox-expose-path-ro={model}")
    if voice is not None:
        a.append(f"--sandbox-expose-path-ro={voice}")
    a.append(f"--sandbox-expose-path={socket_dir}")
    if key_fd is not None:
        a.append(f"--forward-fd={key_fd}")
    a += [flatpak.PYTHON, "-I", "-S", flatpak.GUARD]
    if gpu:
        a.append("--gpu")
    # Each --sha256 belongs to the --ro path in the same place.
    if digest is not None:
        a += ["--sha256", digest]
        if voice is not None:
            a += ["--sha256", voice_digest]
    a += ["--ro", str(model)]
    if voice is not None:
        a += ["--ro", str(voice)]
    a += ["--rw", str(socket_dir)]
    for h in hidden_paths():
        a += ["--hidden", h]
    a += ["--", str(server_path), *inner_args]
    return a


def server_config(model: Path, socket_dir: Path, key_fd: int, ctx: int, backend: str,
                  kv_q8: bool, voice: Path | None = None) -> argvmod.ServerConfig:
    """Inside the sub-sandbox the exposed paths keep their names, and the
    forwarded pipe keeps its number."""
    return argvmod.ServerConfig(str(model), ctx, str(socket_dir / "llama.sock"),
                                f"/dev/fd/{key_fd}", backend, kv_q8,
                                str(voice) if voice is not None else None)


def guard_failure(text: str) -> str:
    """The guard's reason, if its line is in ``text``; else ""."""
    for line in text.splitlines():
        if line.startswith(MARKER):
            return _translate_guard(line[len(MARKER):].strip())
    return ""


def _translate_guard(why: str) -> str:
    """The guard runs without forest's code, so it writes its reason in
    Chinese; its strings are in the catalogue like forest's own (the guard's
    detail in （） is kept as it is)."""
    reason, sep, detail = why.partition("（")
    if sep and detail.endswith("）"):
        return tr("{reason}（{detail}）", reason=tr(reason), detail=detail[:-1])
    return tr(why)


def self_test(server: str, model: Path, socket_dir: Path, backend: str,
              gpu: bool = True) -> tuple[bool, str, list[str]]:
    """``llama-server --list-devices`` in the sub-sandbox, after the guard.
    Returns (ok, reason, devices)."""
    from .server import parse_devices
    spawn = spawn_path()
    if spawn is None:
        return False, tr("没有找到 flatpak-spawn，建不起模型的隔离环境"), []
    try:
        argv = spawn_argv(spawn, server, model, socket_dir, None, argvmod.LIST_DEVICES, gpu=gpu)
    except SubSandboxError as e:
        return False, str(e), []
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=env(), timeout=90, close_fds=True)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, tr("模型的隔离环境没能建起来（{error}）", error=type(e).__name__), []
    text = r.stdout.decode("utf-8", "replace")
    why = guard_failure(text)
    if why or r.returncode == FAIL_EXIT:
        return False, tr("模型的隔离环境不合格：{why}", why=why or tr("自检没通过")), []
    devices = parse_devices(text)
    if r.returncode != 0:
        if not devices and ("portal" in text.lower() or "flatpak" in text.lower()):
            return False, tr("Flatpak 没能建起模型的隔离环境（门户服务拒绝了或者不可用）"), []
        return False, tr("隔离环境里的 llama-server 没能列出设备（退出码 {code}）", code=r.returncode), devices
    if backend != CPU_BACKEND and backend not in devices:
        return False, missing_reason(backend), devices
    return True, "", devices
