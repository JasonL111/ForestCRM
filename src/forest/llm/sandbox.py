"""bubblewrap command line for llama-server (spec 4.2, design notes section 3).

The sandbox sees /usr read-only, the GPU devices, GPU-specific parts of
/sys, one model file read-only (and its voice part, read-only, when you
downloaded one), the socket directory, and the API key as a
read-only in-memory file.  It never sees the home directory, the notes, or
the network.  Paths inside the sandbox are fixed.

The all-in-one bundle's llama-server lives in ~/.local/opt/forest/llama,
outside /usr. The server and its ggml libraries are bound read-only at
/opt/llama. The Landlock helper uses either the system interpreter or the
bundled Python tree, without needing a source-file mount.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from ..i18n import tr

from .argv import LIST_DEVICES

MODEL_IN = "/models/model.gguf"
VOICE_IN = "/models/voice.gguf"
SOCKET_DIR_IN = "/run/app"
SOCKET_IN = f"{SOCKET_DIR_IN}/llama.sock"
KEY_IN = "/run/secrets/api-key"
SERVER_ROOT_IN = "/opt/llama"
LANDLOCK_PYTHON_IN = "/opt/forest-python"


class SandboxError(RuntimeError):
    pass


def bwrap_path() -> str | None:
    """The system's bwrap, which gets the distribution's security updates;
    the bundle's own copy only when the system has none."""
    from .. import bundle
    return shutil.which("bwrap", path="/usr/bin:/bin") or bundle.bwrap()


def gpu_mounts() -> list[str]:
    """Expose render nodes and their sysfs links, never the whole host tree."""
    args = []
    for node in sorted(Path("/dev/dri").glob("renderD*")):
        if not node.name[7:].isdigit() or node.is_symlink() or not node.is_char_device():
            continue
        dev = node.stat().st_rdev
        entry = Path("/sys/class/drm") / node.name
        device = (entry / "device").resolve(strict=True)
        if not device.is_relative_to("/sys/devices") or device == Path("/sys/devices"):
            raise SandboxError(tr("显卡设备路径无效"))
        render = entry.resolve(strict=True)
        if not render.is_relative_to(device):
            raise SandboxError(tr("显卡渲染节点路径无效"))
        args += ["--dev-bind", str(node), str(node),
                 "--ro-bind", str(device), str(device),
                 "--symlink", str(render), str(entry),
                 "--symlink", str(render), f"/sys/dev/char/{os.major(dev)}:{os.minor(dev)}",
                 "--symlink", str(device), f"/sys/bus/pci/devices/{device.name}"]
    if Path("/dev/kfd").is_char_device():
        args += ["--dev-bind", "/dev/kfd", "/dev/kfd",
                 "--ro-bind-try", "/sys/class/kfd", "/sys/class/kfd",
                 "--ro-bind-try", "/sys/devices/virtual/kfd", "/sys/devices/virtual/kfd"]
    return args


def bwrap_argv(bwrap: str, server: str, model: Path, socket_dir: Path, key_fd: int | None,
               inner_args: list[str], *, gpu: bool = True,
               policy_fd: int | None = None, digest: str | None = None,
               extra_ro: tuple[Path, ...] = (), server_root: Path | None = None,
               landlock: bool = True, voice: Path | None = None,
               voice_digest: str | None = None) -> list[str]:
    """Full argv: bwrap options, the Landlock helper, then the server.

    ``landlock=False`` leaves the helper out.  Only ``--list-devices`` may run
    that way: forest uses it to tell the user that Landlock, and not the
    machine, hides a GPU.  The model is never served without it.

    ``server`` must be under /usr (it is reached through the read-only /usr
    bind), or inside ``server_root``, which is bound read-only at /opt/llama
    (the bundle's llama folder).  ``extra_ro`` exists for tests that run a
    server from elsewhere; the application never passes it.

    ``voice`` is the model's voice part, bound read-only at /models/voice.gguf
    and checked against ``voice_digest`` like the model itself.
    """
    if voice is not None and (digest is None) != (voice_digest is None):
        raise SandboxError(tr("内部错误：语音组件没有对应的 SHA-256"))
    if not landlock and inner_args != LIST_DEVICES:
        raise SandboxError(tr("只有列出设备可以不加 Landlock"))
    server_path = Path(server)
    if not server_path.is_absolute():
        raise SandboxError(tr("llama-server 的路径必须是绝对路径"))
    inner_server = server_path
    if server_root is not None:
        root = Path(server_root)
        if not root.is_absolute():
            raise SandboxError(tr("llama-server 所在文件夹的路径必须是绝对路径"))
        try:
            rel = server_path.relative_to(root)
        except ValueError:
            raise SandboxError(tr("llama-server 不在它的文件夹里")) from None
        if ".." in rel.parts or not rel.parts:
            raise SandboxError(tr("llama-server 不在它的文件夹里"))
        inner_server = Path(SERVER_ROOT_IN, *rel.parts)
    elif not extra_ro and not str(server_path).startswith("/usr/"):
        raise SandboxError(tr("llama-server 不在 /usr 下，沙箱里看不到它"))
    a = [
        bwrap,
        "--unshare-all", "--unshare-net", "--unshare-user", "--disable-userns",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--clearenv", "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp/home",
        "--setenv", "LANG", "C.UTF-8",
        "--hostname", "sandbox",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",
        "--proc", "/proc", "--dev", "/dev",
    ]
    if policy_fd is not None:
        a += ["--seccomp", str(policy_fd)]
    if gpu:
        a += gpu_mounts()
    a += ["--tmpfs", "/tmp", "--dir", "/tmp/home", "--tmpfs", "/run"]
    for p in extra_ro:
        a += ["--ro-bind", str(p), str(p)]
    if server_root is not None:
        a += ["--ro-bind", str(server_root), SERVER_ROOT_IN]
    a += ["--ro-bind", str(model), MODEL_IN]
    if voice is not None:
        a += ["--ro-bind", str(voice), VOICE_IN]
    a += ["--bind", str(socket_dir), SOCKET_DIR_IN]
    if key_fd is not None:
        a += ["--perms", "0400", "--ro-bind-data", str(key_fd), KEY_IN]
    from .. import bundle
    if bundle.active():
        python_root = bundle.ROOT / "python"
        python = f"{LANDLOCK_PYTHON_IN}/bin/{Path(sys.executable).name}"
        a += ["--ro-bind", str(python_root), LANDLOCK_PYTHON_IN]
    else:
        # /usr is already mounted. The base interpreter handles venvs
        # without exposing the venv or its parent to the model.
        base = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
        python = str(base) if base.is_relative_to("/usr") else "/usr/bin/python3"
    # Pass only trusted application code, never user data, into -c. The
    # helper need not be bind-mounted (a source checkout may be under HOME).
    try:
        helper = Path(__file__).resolve().with_name("landlock.py").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise SandboxError(tr("无法读取 Landlock 启动程序，没有启动")) from None
    a += ["--chdir", "/tmp", "--"]
    if digest is not None:
        # Ubuntu 24.04 bwrap has no --ro-bind-fd. Recheck the exact mounted
        # bytes before exec. User data is only passed as positional arguments.
        # Each file and its digest come as a pair, then "--" and the command.
        check = ('while [ "$1" != -- ]; do test -f "$1" && sum=$(/usr/bin/sha256sum -- "$1") && '
                 'test "${sum%% *}" = "$2" || exit 121; shift 2; done; shift; exec "$@"')
        pairs = [MODEL_IN, digest] + ([VOICE_IN, voice_digest] if voice is not None else [])
        a += ["/usr/bin/sh", "-c", check, "forest-verify", *pairs, "--"]
    if landlock:
        a += [python, "-I", "-B", "-S", "-c", helper,
              *(["--voice", VOICE_IN] if voice is not None else []),
              MODEL_IN, SOCKET_DIR_IN, KEY_IN if key_fd is not None else "", *map(str, extra_ro), "--"]
    a += [str(inner_server), *inner_args]
    return a
