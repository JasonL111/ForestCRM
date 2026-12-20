"""Compile a native libseccomp policy for bubblewrap, never the GUI itself."""
import ctypes as C
import errno
import tempfile
from contextlib import contextmanager
from ..i18n import tr

# Retain the GPU ioctl and thread primitives used by Vulkan and ROCm.
_DENY = """
bpf perf_event_open keyctl add_key request_key io_uring_setup io_uring_enter
io_uring_register userfaultfd ptrace process_vm_readv process_vm_writev
kexec_load init_module finit_module delete_module unshare setns mount umount2
open_by_handle_at pidfd_getfd
""".split()


def _compile(fd: int) -> None:
    lib = C.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [C.c_uint32]
    lib.seccomp_init.restype = C.c_void_p
    lib.seccomp_release.argtypes = [C.c_void_p]
    lib.seccomp_release.restype = None
    lib.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    lib.seccomp_rule_add.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint]
    lib.seccomp_export_bpf.argtypes = [C.c_void_p, C.c_int]
    ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise OSError("seccomp_init")
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
        for name in _DENY:
            number = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
            if number == -1 or lib.seccomp_rule_add(ctx, deny, number, 0) != 0:
                raise OSError("seccomp_rule_add")
        if lib.seccomp_export_bpf(ctx, fd) != 0:
            raise OSError("seccomp_export_bpf")
    finally:
        lib.seccomp_release(ctx)


@contextmanager
def policy():
    with tempfile.TemporaryFile() as stream:
        try:
            _compile(stream.fileno())
        except (AttributeError, OSError) as exc:
            raise OSError(tr("无法建立系统调用过滤器，请检查 libseccomp.so.2")) from exc
        stream.seek(0)
        yield stream.fileno()
