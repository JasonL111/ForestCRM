"""Runs first inside the Flatpak sub-sandbox, checks it, then becomes llama-server.

forest starts this with ``flatpak-spawn --sandbox ... python3 -I -S <this
file> <options> -- /app/bin/llama-server <arguments>``.  Before llama-server
gets anything, this script checks from the inside that the sub-sandbox is
what forest asked for:

* /.flatpak-info says: no network, no sockets (display, sound, D-Bus, ssh
  agent...), no devices except the GPU, no buses, and no filesystem except
  the paths forest exposed;
* there is no network interface except loopback;
* the model file (and its voice part, if forest exposed one) is visible and
  read-only, the socket directory is visible and writable;
* under the home directory nothing is visible except the way down to the
  exposed paths (so no settings, no notes, no other files);
* the paths given with --hidden (the settings folder, the notes library) do
  not exist in here, and the document portal shows no files.

If any check fails it prints one line that starts with ``forest-subsandbox:``
and exits with code 121 (the reason is in Chinese, followed by any detail in
（）; forest translates it with ``flatpak_sandbox.guard_failure``); llama-server is never started.  If all pass, it sets
RLIMIT_CORE to 0 (the sub-sandbox is started by the Flatpak portal, not by
forest, so forest's own limit is not inherited) and replaces itself with
llama-server, with an environment built from nothing.

Standard library only, and nothing from forest: it runs with ``-I -S``.
"""

from __future__ import annotations

import configparser
import hashlib
import os
import resource
import runpy
import sys

MARKER = "forest-subsandbox:"
FAIL_EXIT = 121


class Refused(Exception):
    pass


# ----------------------------------------------------------------- options
def parse(argv: list[str]) -> dict:
    opts = {"ro": [], "rw": [], "hidden": [], "gpu": False, "cmd": [], "digests": []}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            opts["cmd"] = argv[i + 1:]
            break
        if a == "--sha256" and i + 1 < len(argv):
            opts["digests"].append(argv[i + 1])
            i += 2
            continue
        if a == "--gpu":
            opts["gpu"] = True
            i += 1
            continue
        if a in ("--ro", "--rw", "--hidden") and i + 1 < len(argv):
            p = argv[i + 1]
            if not os.path.isabs(p):
                raise Refused("内部错误：路径不是绝对路径")
            opts[a[2:]].append(os.path.normpath(p))
            i += 2
            continue
        raise Refused("内部错误：不认识的参数")
    if not opts["cmd"] or not os.path.isabs(opts["cmd"][0]):
        raise Refused("内部错误：没有要启动的程序")
    if not opts["cmd"][0].startswith(("/app/", "/usr/")):
        raise Refused("内部错误：要启动的程序不在应用里")
    # The model, then optionally its voice part; nothing else is read-only.
    if not 1 <= len(opts["ro"]) <= 2 or len(opts["rw"]) != 1:
        raise Refused("内部错误：要开放的文件不对")
    if opts["digests"] and len(opts["digests"]) != len(opts["ro"]):
        raise Refused("内部错误：SHA-256 和文件对不上")
    return opts


# ------------------------------------------------------------ flatpak-info
def check_info(text: str, gpu: bool, exposed: list[str]) -> None:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(text)
    except configparser.Error:
        raise Refused("读不懂 Flatpak 的沙箱说明") from None
    if not cp.has_section("Application"):
        raise Refused("不在 Flatpak 沙箱里")

    def items(key: str) -> list[str]:
        raw = cp.get("Context", key, fallback="")
        return [x.strip() for x in raw.split(";") if x.strip()]

    shared = items("shared")
    if "network" in shared:
        raise Refused("隔离环境里还有网络")
    if items("sockets"):
        raise Refused("隔离环境里还能连到桌面、声音或其他服务")
    devices = set(items("devices"))
    if devices - ({"dri"} if gpu else set()):
        raise Refused("隔离环境里能看到多余的设备")
    allowed = {os.path.normpath(p) for p in exposed}
    for fs in items("filesystems"):
        path = fs.lstrip("!")
        for suffix in (":ro", ":rw", ":create"):
            if path.endswith(suffix):
                path = path[: -len(suffix)]
        if fs.startswith("!"):
            continue                       # a denial only takes access away
        if os.path.normpath(os.path.expanduser(path)) not in allowed:
            raise Refused("隔离环境里能看到多余的文件夹")
    for section in ("Session Bus Policy", "System Bus Policy"):
        if cp.has_section(section) and cp.items(section):
            raise Refused("隔离环境里还能用 D-Bus")


# ------------------------------------------------------------------ network
def interfaces(proc_net_dev: str = "/proc/self/net/dev") -> list[str]:
    with open(proc_net_dev, encoding="ascii", errors="replace") as f:
        lines = f.read().splitlines()[2:]
    return [ln.split(":", 1)[0].strip() for ln in lines if ":" in ln]


def check_network(proc_net_dev: str = "/proc/self/net/dev") -> None:
    try:
        names = interfaces(proc_net_dev)
    except OSError:
        raise Refused("查不了隔离环境里的网络") from None
    if any(n != "lo" for n in names):
        raise Refused("隔离环境里还有网络")
    # No interface but loopback means no way out: the network namespace has
    # nothing to route through.  (No socket is opened here: forest keeps all
    # network code in llm/download.py and llm/client.py.)


# ------------------------------------------------------------------- files
def check_exposed(ro: list[str], rw: list[str]) -> None:
    for p in ro:
        try:
            with open(p, "rb") as f:
                f.read(1)
        except OSError:
            raise Refused("隔离环境里看不到模型文件") from None
        if os.access(p, os.W_OK):
            raise Refused("隔离环境里的模型文件不是只读的")
    for p in rw:
        if not os.path.isdir(p) or not os.access(p, os.W_OK | os.X_OK):
            raise Refused("隔离环境里用不了 socket 文件夹")


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def check_home(home: str, exposed: list[str]) -> None:
    """Under ``home`` only the directories leading to the exposed paths may
    be visible, and in each of them only the next step down."""
    home = os.path.normpath(home)
    allowed: dict[str, set[str]] = {home: set()}
    for p in exposed:
        if not _within(p, home) or p == home:
            continue
        parts = os.path.relpath(p, home).split(os.sep)
        d = home
        for part in parts:
            allowed.setdefault(d, set()).add(part)
            d = os.path.join(d, part)
    for d, names in allowed.items():
        try:
            entries = set(os.listdir(d))
        except FileNotFoundError:
            if names:
                raise Refused("隔离环境里看不到需要的文件") from None
            continue
        except OSError:
            raise Refused("查不了隔离环境里的主目录") from None
        if entries - names:
            raise Refused("隔离环境里能看到主目录里的其他文件")


def check_hidden(hidden: list[str], runtime_dirs: list[str]) -> None:
    for p in hidden:
        if os.path.lexists(p):
            raise Refused("隔离环境里能看到设置或笔记")
    for run in runtime_dirs:
        doc = os.path.join(run, "doc")
        try:
            if os.listdir(doc):
                raise Refused("隔离环境里能看到文档门户里的文件")
        except (FileNotFoundError, NotADirectoryError):
            pass
        except PermissionError:
            pass                           # not readable is as good as absent


# -------------------------------------------------------------------- main
def run_checks(opts: dict, info_path: str = "/.flatpak-info") -> None:
    try:
        with open(info_path, encoding="utf-8", errors="replace") as f:
            info = f.read()
    except OSError:
        raise Refused("不在 Flatpak 沙箱里") from None
    exposed = opts["ro"] + opts["rw"]
    check_info(info, opts["gpu"], exposed)
    check_network()
    check_exposed(opts["ro"], opts["rw"])
    home = os.environ.get("HOME", "")
    if home and os.path.isabs(home):
        check_home(home, exposed)
    runs = {f"/run/user/{os.getuid()}"}
    if os.path.isabs(os.environ.get("XDG_RUNTIME_DIR", "/")):
        runs.add(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    check_hidden(opts["hidden"], sorted(runs))
    # The portal takes paths, not a pinned fd. Check the actual read-only
    # mount before handing control to the model.
    for path, digest in zip(opts["ro"], opts["digests"]):
        with open(path, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise Refused("隔离环境中的模型与记录不一致")


def main(argv: list[str]) -> int:
    try:
        opts = parse(argv)
        run_checks(opts)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        # -I does not add the script directory to sys.path. Load the
        # standalone helper from this app's immutable, read-only bundle.
        helper = runpy.run_path(os.path.join(os.path.dirname(__file__), "landlock.py"))
        try:
            more = {"voice": opts["ro"][1]} if len(opts["ro"]) > 1 else {}
            helper["install"](opts["ro"][0], opts["rw"][0], flatpak=True, **more)
        except OSError as e:
            raise Refused("Landlock 附加隔离失败" + f"（errno {e.errno}）") from None
    except Refused as e:
        print(f"{MARKER} {e}", flush=True)
        return FAIL_EXIT
    except Exception as e:                 # never start the server on a surprise
        print(MARKER, "检查隔离环境时出错" + f"（{type(e).__name__}）", flush=True)
        return FAIL_EXIT
    cmd = opts["cmd"]
    env = {"PATH": "/app/bin:/usr/bin", "HOME": "/tmp", "LANG": "C.UTF-8"}
    try:
        os.execve(cmd[0], cmd, env)
    except OSError as e:
        print(MARKER, "启动不了 llama-server" + f"（{type(e).__name__}）", flush=True)
        return FAIL_EXIT
    return FAIL_EXIT                       # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
