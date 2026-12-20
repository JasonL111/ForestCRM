"""Extra filesystem containment, applied only inside the model's sandbox.

This standalone helper makes no network calls, and never runs in preexec_fn
or installs a ruleset on the GUI. See Linux's userspace-api/landlock.html.
"""

from __future__ import annotations

import ctypes as C
import errno
import os
import stat
import sys
from pathlib import Path

STATUS = "forest-landlock:"
FAILURE = "forest-landlock-error:"
# __NR_landlock_* in Linux's x86-64 and asm-generic syscall tables.
CREATE, ADD, RESTRICT = 444, 445, 446
UNAVAILABLE = {errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM, errno.EACCES}
EXECUTE, WRITE, READ, LIST = (1 << i for i in range(4))
REMOVE_DIR, REMOVE_FILE, MAKE_DIR, MAKE_REG, MAKE_SOCK = 1 << 4, 1 << 5, 1 << 7, 1 << 8, 1 << 9
REFER, TRUNCATE = 1 << 13, 1 << 14
READ_TREE = READ | LIST
# Scratch space: read, write, make and remove files and folders; never run them.
SCRATCH = READ | WRITE | LIST | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_REG | TRUNCATE


class PathRule(C.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", C.c_uint64), ("parent_fd", C.c_int32)]


def _call(function, *args):
    n = function(*args)
    if n < 0:
        code = C.get_errno()
        raise OSError(code, os.strerror(code))
    return n


def abi_version() -> int:
    """Zero if the running Linux platform cannot provide Landlock here."""
    if (not sys.platform.startswith("linux") or C.sizeof(C.c_void_p) != 8
            or os.uname().machine not in {"x86_64", "aarch64"}):
        return 0
    libc = C.CDLL(None, use_errno=True)
    libc.syscall.restype = C.c_long
    try:
        return _call(libc.syscall, C.c_long(CREATE), C.c_void_p(), C.c_size_t(0), C.c_uint(1))
    except OSError as e:
        if e.errno in UNAVAILABLE:
            return 0
        raise


def restrict(rules: list[tuple[str, int]], abi: int) -> None:
    """Restrict this (single-threaded) launcher and everything it execs."""
    libc = C.CDLL(None, use_errno=True)
    libc.syscall.restype = C.c_long
    mask = (1 << 13) - 1
    if abi >= 2:
        mask |= REFER
    if abi >= 3:
        mask |= TRUNCATE
    handled = C.c_uint64(mask)
    fd = _call(libc.syscall, C.c_long(CREATE), C.byref(handled), C.c_size_t(C.sizeof(handled)), C.c_uint(0))
    try:
        for path, rights in rules:
            parent = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                mode = os.fstat(parent).st_mode
                if not stat.S_ISDIR(mode):
                    rights &= EXECUTE | WRITE | READ | TRUNCATE
                rule = PathRule(rights & mask, parent)
                _call(libc.syscall, C.c_long(ADD), C.c_int(fd), C.c_uint(1), C.byref(rule), C.c_uint(0))
            finally:
                os.close(parent)
        # PR_SET_NO_NEW_PRIVS; required when not privileged in this namespace.
        # Landlock applies at a specific point, not in a forked GUI thread.
        _call(libc.prctl, C.c_int(38), C.c_ulong(1), C.c_ulong(0), C.c_ulong(0), C.c_ulong(0))
        _call(libc.syscall, C.c_long(RESTRICT), C.c_int(fd), C.c_uint(0))
    finally:
        os.close(fd)


def install(model: str, socket_dir: str, *,
            key: str | None = None, extra: tuple[str, ...] = (),
            flatpak: bool = False, voice: str | None = None) -> int:
    abi = abi_version()
    if not abi:
        print(f"{STATUS} unavailable; primary sandbox retained", file=sys.stderr, flush=True)
        return 0
    rules = [("/usr", READ_TREE | EXECUTE), (model, READ),
             (socket_dir, LIST | MAKE_SOCK | REMOVE_FILE)]
    if voice is not None:
        rules.append((voice, READ))         # the model's voice part: read only
    rules.extend((p, READ_TREE | EXECUTE) for p in extra)
    if flatpak:
        rules.append(("/app", READ_TREE | EXECUTE))
    elif os.path.isdir("/opt/llama"):
        rules.append(("/opt/llama", READ_TREE | EXECUTE))
    if key is not None:
        # Flatpak passes a pipe on an existing fd. The stand-in bwrap also
        # uses a pipe here; the kernel cannot create a path rule for pipefs.
        if stat.S_ISREG(os.stat(key).st_mode):
            rules.append((key, READ))
    # Landlock's job here is to keep the model away from the home folder and
    # the notes, not to list every file a driver might touch.  So system
    # locations that never hold user data are readable as whole trees: GPU
    # drivers (Mesa, ROCm, NVIDIA) read different files in each release, and
    # a per-file list breaks with every new card or driver.  Home, /run (apart
    # from the socket and key) and /var stay closed.
    system = ("/etc", "/sys", "/proc", "/run/opengl-driver")
    if flatpak:
        system += ("/.flatpak-info",)
    rules.extend((p, READ_TREE) for p in system if os.path.exists(p))
    # Device nodes: the usual character devices, and every GPU node.  /dev/dri
    # must also be listable: libdrm finds the GPU by listing it (Mesa's
    # Vulkan driver then sees no device without it, and ROCm crashes while
    # loading).
    devices = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/kfd",
               *map(str, Path("/dev").glob("nvidia*")))
    for p in devices:
        try:
            mode = os.stat(p).st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISCHR(mode):
            rules.append((p, READ | WRITE))
    if os.path.isdir("/dev/dri"):
        rules.append(("/dev/dri", READ_TREE | WRITE))
    if not flatpak:
        # bwrap's /tmp (HOME is /tmp/home, so ~/.cache is in it) and /dev/shm
        # are fresh in-memory folders of this sandbox alone.  Driver shader
        # and kernel caches go there and vanish with the sandbox.  Nothing in
        # them can be run.
        for p in ("/tmp", "/dev/shm"):
            if os.path.isdir(p) and not os.path.islink(p):
                rules.append((p, SCRATCH))
    restrict(rules, abi)
    print(f"{STATUS} active (ABI {abi})", file=sys.stderr, flush=True)
    return abi


def main(argv: list[str]) -> int:
    # The caller constructs these paths and the command, after setting up
    # bubblewrap. Positional strings are never interpreted by a shell.
    try:
        voice = None
        if argv[:1] == ["--voice"]:
            voice, argv = argv[1], argv[2:]
            if not os.path.isabs(voice):
                raise ValueError
        marker = argv.index("--")
        model, run, key, *extra = argv[:marker]
        command = argv[marker + 1:]
        if not command or not all(os.path.isabs(p) for p in (model, run, command[0], *extra)):
            raise ValueError
        install(model, run, key=key or None, extra=tuple(extra), voice=voice)
        os.execve(command[0], command, os.environ)
    except OSError as e:
        print(f"{FAILURE} errno {e.errno}", file=sys.stderr, flush=True)
    except Exception as e:
        print(f"{FAILURE} {type(e).__name__}", file=sys.stderr, flush=True)
    return 121


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
