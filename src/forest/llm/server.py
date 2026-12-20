"""Starting, watching and stopping llama-server.

* The model file (and its voice part, when one is loaded) is hashed in full
  right before every start.
* The API key is fresh for each start and reaches llama-server through a
  pipe: inside bwrap it becomes a read-only file at /run/secrets/api-key,
  inside Flatpak it is read from /dev/fd/N.  It never touches the disk.
* llama-server's output is kept in memory only (the last 200 lines), for the
  "已退出" message.  It is never written to a file or the log.
* The socket lives in $XDG_RUNTIME_DIR/forest/run, a 0700 directory that
  only this user owns.
"""

from __future__ import annotations

import collections
import enum
import os
import re
import secrets
import signal
import stat
import subprocess
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from .. import flatpak, safelog
from ..i18n import tr, tr_noop
from . import argv as argvmod
from . import client, flatpak_sandbox, landlock, sandbox
from .models import ModelFile, ModelStore, identity, open_model
from .presets import CPU_BACKEND
from .syscalls import policy

TAIL_LINES = 200
STOP_GRACE = 5.0
OOM_WORDS = ("out of memory", "failed to allocate", "ErrorOutOfDeviceMemory",
             "hipErrorOutOfMemory", "cudaMalloc failed", "unable to allocate")
# Lines in llama-server's output that say what went wrong, for the 已退出 hint.
ERROR_WORDS = ("error", "failed", "failure", "assert", "abort", "exception", "terminate called",
               "what():", "segmentation", "fault", "devicelost", "invalid device", "no kernel image",
               "not supported", "unsupported", "unknown model architecture", "cannot", "unable to")
LOADING_WORDS = ("loading model", "load_model:", "llama_model_load", "load_tensors")
LOADED_WORDS = ("model loaded", "server is listening", "all slots are idle")
# llama.cpp prefixes each line with "0.00.047.326 I srv    load_model: ".
_STAMP = re.compile(r"^\d+\.\d+\.\d+\.\d+ [A-Z] ")


def plain_line(line: str, width: int = 160) -> str:
    """One output line without llama.cpp's time stamp, cut to ``width``."""
    text = " ".join(_STAMP.sub("", line).split())
    return text if len(text) <= width else text[:width - 1] + "…"


def last_error(lines: list[str]) -> str:
    """The last line that reads like an error, else the last line at all.
    Lines from forest's own helpers (Landlock status) are skipped."""
    useful = [l for l in lines if l.strip() and not l.startswith(landlock.STATUS)]
    for line in reversed(useful):
        low = line.lower()
        if any(w in low for w in ERROR_WORDS):
            return plain_line(line)
    return plain_line(useful[-1]) if useful else ""


def crash_stage(lines: list[str]) -> str:
    """When it stopped: "" (no output), 启动时, 加载模型时 or 加载完以后."""
    low = [l.lower() for l in lines]
    if any(w in l for l in low for w in LOADED_WORDS):
        return tr_noop("加载完以后")
    if any(w in l for l in low for w in LOADING_WORDS):
        return tr_noop("加载模型时")
    return tr_noop("启动时") if any(l.strip() for l in lines) else ""


class State(enum.Enum):
    STOPPED = "stopped"
    LOADING = "loading"
    READY = "ready"
    EXITED = "exited"        # stopped by itself (crash, bad options, OOM)


class ServerError(RuntimeError):
    pass


@dataclass
class LaunchOptions:
    server: str                       # absolute path to llama-server
    backend: str = "ROCm0"
    ctx: int = 8192
    kv_q8: bool = False
    gpu: bool = True                  # bind GPU devices into the sandbox
    extra_ro: tuple[Path, ...] = ()   # tests only
    server_root: Path | None = None   # the bundle's llama folder, bound at /opt/llama
    check_argv: bool = True           # tests with a CPU-only build turn this off


@dataclass
class SelfTest:
    ok: bool
    reason: str = ""                  # shown to the user when not ok
    devices: list[str] = field(default_factory=list)
    missing: bool = False             # only the chosen GPU backend was not there


def runtime_dir() -> Path:
    if flatpak.inside():
        root = flatpak.runtime_root()
        if root is None:
            raise ServerError(tr("没有 XDG_RUNTIME_DIR，无法建立私有的 socket 目录"))
        return root
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not base or not os.path.isabs(base):
        raise ServerError(tr("没有 XDG_RUNTIME_DIR，无法建立私有的 socket 目录"))
    return Path(base) / "forest"


def prepare_socket_dir(root: Path) -> Path:
    """Create root/run with mode 0700, refuse it if someone else owns it or it
    is a symlink, and remove a stale socket."""
    run = root / "run"
    for d in (root, run):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise ServerError(tr("{path} 不是本用户的目录，拒绝使用", path=d))
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(d, 0o700)
    sock = run / "llama.sock"
    try:
        if stat.S_ISSOCK(os.lstat(sock).st_mode):
            sock.unlink()
        else:
            raise ServerError(tr("{path} 不是 socket，拒绝覆盖", path=sock))
    except FileNotFoundError:
        pass
    return run


def parse_devices(text: str) -> list[str]:
    """Device names from ``llama-server --list-devices`` ("  ROCm0: ...")."""
    out = []
    for line in text.splitlines():
        name = line.strip().split(":", 1)[0]
        if line.startswith((" ", "\t")) and name and " " not in name:
            out.append(name)
    return out


def bwrap_failure(text: str) -> str:
    """What to tell the user when bwrap itself failed.  The text is bwrap's
    own message, never llama-server output or anything from the notes."""
    line = next((l for l in text.splitlines() if l.startswith("bwrap:")), "bwrap:")
    msg = line[len("bwrap:"):].strip()[:200]
    why = tr("沙箱没能建起来（bwrap 说：{msg}）。", msg=msg) if msg else tr("沙箱没能建起来。")
    low = msg.lower()
    if any(w in low for w in ("namespace", "uid map", "operation not permitted", "permission denied")):
        why += (tr("这台电脑不让普通用户建沙箱（user namespace 被系统关掉或被 AppArmor 限制）。"
                "比如 Ubuntu 24.04 起默认这样，要在系统里给 bwrap 放行才行。"))
    return why


class LlamaServer:
    def __init__(self, store: ModelStore, root: Path | None = None, log: Path | None = None):
        self.store = store
        self.root = root
        self.log = log
        self.proc: subprocess.Popen | None = None
        self.key: str | None = None
        self.socket_path: str | None = None
        self.backend = ""
        self.model_name = ""
        self.voice = False           # this run loaded the model's voice part
        self._tail: collections.deque[str] = collections.deque(maxlen=TAIL_LINES)
        self._stopping = False
        self._ready = False
        self._lock = threading.Lock()
        self._verified = None
        self._verified_voice = None

    # ------------------------------------------------------------- self-test
    def self_test(self, opts: LaunchOptions, model: ModelFile) -> SelfTest:
        """Run ``llama-server --list-devices`` inside the sandbox and check
        that the chosen backend is visible there."""
        if flatpak.inside():
            run = prepare_socket_dir(self.root or runtime_dir())
            ok, reason, devices = flatpak_sandbox.self_test(opts.server, model.path, run,
                                                            opts.backend, gpu=opts.gpu)
            return SelfTest(ok, reason, devices, missing=reason == flatpak_sandbox.missing_reason(opts.backend))
        bw = sandbox.bwrap_path()
        if bw is None:
            return SelfTest(False, tr("没有找到 bwrap（bubblewrap），建不了沙箱。"))
        run = prepare_socket_dir(self.root or runtime_dir())
        try:
            with policy() as sec:
                argv = sandbox.bwrap_argv(bw, opts.server, model.path, run, None, argvmod.LIST_DEVICES,
                                          gpu=opts.gpu, extra_ro=opts.extra_ro, policy_fd=sec,
                                          server_root=opts.server_root)
                r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, env={}, timeout=60, close_fds=True,
                                   pass_fds=(sec,))
        except sandbox.SandboxError as e:
            return SelfTest(False, str(e))
        except (OSError, subprocess.TimeoutExpired) as e:
            return SelfTest(False, tr("沙箱没能启动（{error}）", error=type(e).__name__))
        text = r.stdout.decode("utf-8", "replace")
        self._keep(["$ llama-server --list-devices", *text.splitlines()])
        if text.startswith("bwrap:") or "\nbwrap:" in text:
            return SelfTest(False, bwrap_failure(text))
        if any(line.startswith(landlock.FAILURE) for line in text.splitlines()):
            return SelfTest(False, tr("Landlock 附加隔离失败，没有启动"))
        devices = parse_devices(text)
        if r.returncode != 0:
            why = last_error(text.splitlines())
            return SelfTest(False, tr("沙箱里的 llama-server 没能列出设备（{code}）", code=_code_text(r.returncode))
                                   + (tr("。它最后说：{why}", why=why) if why else ""), devices)
        if opts.backend == CPU_BACKEND or opts.backend in devices:
            return SelfTest(True, devices=devices)
        if opts.backend in self._devices_without_landlock(bw, opts, model, run):
            return SelfTest(False, tr("沙箱里的附加隔离（Landlock）挡住了 {backend}，去掉它就能看到。",
                                      backend=opts.backend), devices, missing=True)
        return SelfTest(False, tr("沙箱里没找到 {backend}。可能是沙箱挡住了显卡，也可能这台机器本来就没有这个后端。",
                                  backend=opts.backend), devices, missing=True)

    def _devices_without_landlock(self, bw: str, opts: LaunchOptions, model: ModelFile,
                                  run: Path) -> list[str]:
        """Only to name the cause: list the devices once more without
        Landlock.  Nothing but --list-devices ever runs that way."""
        try:
            with policy() as sec:
                argv = sandbox.bwrap_argv(bw, opts.server, model.path, run, None, argvmod.LIST_DEVICES,
                                          gpu=opts.gpu, extra_ro=opts.extra_ro, policy_fd=sec,
                                          server_root=opts.server_root, landlock=False)
                r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, env={}, timeout=60, close_fds=True,
                                   pass_fds=(sec,))
        except (sandbox.SandboxError, OSError, subprocess.TimeoutExpired):
            return []
        return parse_devices(r.stdout.decode("utf-8", "replace"))

    # ----------------------------------------------------------------- start
    def verify(self, model: ModelFile, progress=None, cancelled=None,
               voice: ModelFile | None = None) -> None:
        """Hash the model, then its voice part if one is to be loaded."""
        try:
            self._verified = None
            self._verified_voice = None
            stamp = self.store.verify(model, progress, cancelled)
            if voice is not None:
                self._verified_voice = (voice.path, voice.expected,
                                        self.store.verify(voice, None, cancelled))
            self._verified = (model.path, model.expected, stamp)
        except InterruptedError:
            raise
        except Exception:
            safelog.event("model_verify_failed", self.log)
            raise
        safelog.event("model_verify_ok", self.log)

    def start(self, model: ModelFile, opts: LaunchOptions, progress=None, cancelled=None,
              verify: bool = True, voice: ModelFile | None = None) -> None:
        """Verify the model and its voice part (unless the caller just did),
        then start llama-server.  Returns once the process is running; poll() reports
        LOADING until /health answers 200.

        Call this from a thread that outlives the process (the GUI thread):
        bwrap's --die-with-parent kills the sandbox when the thread that
        started it ends."""
        if self.proc is not None and self.proc.poll() is None:
            raise ServerError(tr("推理进程已经在运行"))
        if verify:
            self.verify(model, progress, cancelled, voice=voice)
        verified, self._verified = self._verified, None
        verified_voice, self._verified_voice = self._verified_voice, None
        if voice is not None and (not voice.expected or verified_voice is None
                                  or verified_voice[:2] != (voice.path, voice.expected)):
            raise ServerError(tr("语音组件尚未校验"))
        run = prepare_socket_dir(self.root or runtime_dir())
        key = secrets.token_urlsafe(32)
        rfd, wfd = os.pipe()
        try:
            os.write(wfd, key.encode())
        finally:
            os.close(wfd)
        with ExitStack() as stack:
            stack.callback(os.close, rfd)
            passed = (rfd,)
            # Always in a sandbox; there is no way to run it outside.
            env: dict[str, str] = {}
            if flatpak.inside():
                spawn = flatpak_sandbox.spawn_path()
                if spawn is None:
                    raise ServerError(tr("没有找到 flatpak-spawn，建不起模型的隔离环境，所以没有启动"))
                if not verified or verified[:2] != (model.path, model.expected) or not model.expected:
                    raise ServerError(tr("模型文件尚未校验"))
                cfg = flatpak_sandbox.server_config(model.path, run, rfd, opts.ctx, opts.backend,
                                                    opts.kv_q8, voice.path if voice else None)
                inner = argvmod.build(cfg) if opts.check_argv else _build_unchecked(cfg)
                try:
                    full = flatpak_sandbox.spawn_argv(
                        spawn, opts.server, model.path, run, rfd, inner, gpu=opts.gpu,
                        digest=model.expected, voice=voice.path if voice else None,
                        voice_digest=voice.expected if voice else None)
                except flatpak_sandbox.SubSandboxError as e:
                    raise ServerError(str(e)) from None
                env = flatpak_sandbox.env()
            else:
                bw = sandbox.bwrap_path()
                if bw is None:
                    raise ServerError(tr("没有找到 bwrap（bubblewrap），建不了沙箱，所以没有启动"))
                stream = stack.enter_context(open_model(model.path))
                if verified != (model.path, model.expected, identity(stream)):
                    raise ServerError(tr("校验后模型文件发生变化，拒绝启动"))
                if voice is not None:
                    vstream = stack.enter_context(open_model(voice.path))
                    if verified_voice != (voice.path, voice.expected, identity(vstream)):
                        raise ServerError(tr("校验后模型文件发生变化，拒绝启动"))
                sec = stack.enter_context(policy())
                passed += (sec,)
                cfg = argvmod.ServerConfig(sandbox.MODEL_IN, opts.ctx, sandbox.SOCKET_IN,
                                           sandbox.KEY_IN, opts.backend, opts.kv_q8,
                                           sandbox.VOICE_IN if voice else None)
                inner = argvmod.build(cfg) if opts.check_argv else _build_unchecked(cfg)
                try:
                    full = sandbox.bwrap_argv(bw, opts.server, model.path, run, rfd, inner,
                                              policy_fd=sec, digest=model.expected,
                                              gpu=opts.gpu, extra_ro=opts.extra_ro,
                                              server_root=opts.server_root,
                                              voice=voice.path if voice else None,
                                              voice_digest=voice.expected if voice else None)
                except sandbox.SandboxError as e:
                    raise ServerError(str(e)) from None
            self._tail.clear()
            self._stopping = False
            self._ready = False
            self.proc = subprocess.Popen(full, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, env=env, pass_fds=passed,
                                         start_new_session=True, close_fds=True)
        self.key = key
        self.socket_path = str(run / "llama.sock")
        self.backend = opts.backend
        self.model_name = model.name
        self.voice = voice is not None
        threading.Thread(target=self._drain, args=(self.proc,), daemon=True).start()
        safelog.event("server_start", self.log, backend=opts.backend, ctx=opts.ctx,
                      kv_q8="yes" if opts.kv_q8 else "no", voice="yes" if voice else "no")

    def _drain(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            with self._lock:
                self._tail.append(line)
        proc.stdout.close()

    # ------------------------------------------------------------------ state
    def poll(self) -> State:
        if self.proc is None:
            return State.STOPPED
        code = self.proc.poll()
        if code is not None:
            if not self._stopping and self.key is not None:
                safelog.event("server_exit", self.log, code=code)
                self.key = None
            return State.STOPPED if self._stopping else State.EXITED
        if self._ready:
            return State.READY
        if self.socket_path and client.health(self.socket_path, timeout=1) == 200:
            self._ready = True
            safelog.event("server_ready", self.log)
            return State.READY
        return State.LOADING

    def wait_ready(self, timeout: float = 120, interval: float = 0.2) -> State:
        end = time.monotonic() + timeout
        while True:
            s = self.poll()
            if s is not State.LOADING or time.monotonic() > end:
                return s
            time.sleep(interval)

    @property
    def returncode(self) -> int | None:
        return None if self.proc is None else self.proc.poll()

    def tail(self) -> list[str]:
        with self._lock:
            return list(self._tail)

    def _keep(self, lines: list[str]) -> None:
        with self._lock:
            self._tail.clear()
            self._tail.extend(lines[-TAIL_LINES:])

    def log_text(self, header: list[str] = ()) -> str:
        """The kept output, for 复制日志: what forest knows about the run
        (``header``), then llama-server's last lines.  Memory only."""
        lines = list(header)
        code = self.returncode
        if code is not None:
            lines.append(tr("退出：{code}", code=_code_text(code)))
        lines += ["", *self.tail()]
        return "\n".join(lines).rstrip() + "\n"

    def gpu_crashed(self) -> bool:
        """Did the GPU run crash before the model was ready?  Then forest
        tries the CPU (a crash while running, OOM or a stop is not that)."""
        if self.backend in ("", CPU_BACKEND) or self._ready or self._stopping:
            return False
        if any(w.lower() in "\n".join(self.tail()).lower() for w in OOM_WORDS):
            return False
        return _signal_name(self.returncode) in CRASH_SIGNALS

    def exit_hint(self) -> str:
        """One plain sentence about why it stopped, from memory only."""
        code = self.returncode
        text = "\n".join(self.tail())
        if text.startswith("bwrap:") or "\nbwrap:" in text:
            return bwrap_failure(text)
        if any(line.startswith(landlock.FAILURE) for line in text.splitlines()):
            return tr("Landlock 附加隔离失败，没有启动。")
        guard = flatpak_sandbox.guard_failure(text)
        if guard:
            return tr("模型的隔离环境不合格，没有启动：{why}", why=guard)
        if any(w.lower() in text.lower() for w in OOM_WORDS):
            return tr("显存或内存不够。可以把上下文长度调小，或者打开「省显存」再试。")
        lines = self.tail()
        stage = crash_stage(lines)
        why = last_error(lines)
        if code == 121 and not stage:
            return tr("沙箱里的启动检查没通过（模型文件核对或附加隔离），没有启动。")
        name = _signal_name(code)
        if not name and not code:
            return ""
        plain = (tr("推理进程崩溃了（信号 {name}）", name=name) if name
                 else tr("推理进程退出了（退出码 {code}）", code=code))
        if not why:
            return tr("{head}，llama-server 没有留下输出。", head=plain)
        if stage:
            head = (tr("推理进程崩溃了（信号 {name}，在{stage}）", name=name, stage=tr(stage)) if name
                    else tr("推理进程退出了（退出码 {code}，在{stage}）", code=code, stage=tr(stage)))
        else:
            head = plain
        out = tr("{head}。llama-server 最后说：{why}", head=head, why=why)
        if name and self.backend == "ROCm0":
            out += "\n" + tr("可以先换成 Vulkan 试试。「复制日志」能把完整输出交给别人看。")
        else:
            out += "\n" + tr("「复制日志」能把完整输出交给别人看。")
        return out

    # ------------------------------------------------------------------- stop
    def stop(self) -> None:
        p = self.proc
        if p is None:
            return
        self._stopping = True
        self.key = None
        if p.poll() is None:
            try:
                p.send_signal(signal.SIGTERM)
                p.wait(STOP_GRACE)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            except ProcessLookupError:
                pass
            safelog.event("server_stop", self.log)
        if self.socket_path:
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

    def clear(self) -> None:
        """Forget an exited process (and its in-memory output)."""
        if self.proc is not None and self.proc.poll() is None:
            raise ServerError(tr("推理进程还在运行"))
        self.proc = None
        self.key = None
        with self._lock:
            self._tail.clear()


# Signals of a driver crashing, not of someone stopping the process.
CRASH_SIGNALS = {"SIGSEGV", "SIGABRT", "SIGBUS", "SIGILL", "SIGFPE", "SIGTRAP"}


def _signal_name(code: int | None) -> str:
    """A signal shows as a negative code, or, through bwrap (which exits
    with 128 + the signal of the program it ran), as a code above 128."""
    sig = -code if code is not None and code < 0 else (code - 128 if code and 128 < code < 160 else 0)
    if not sig:
        return ""
    try:
        return signal.Signals(sig).name
    except ValueError:
        return str(sig)


def _code_text(code: int) -> str:
    name = _signal_name(code)
    return tr("信号 {name}", name=name) if name else tr("退出码 {code}", code=code)


def _build_unchecked(cfg: argvmod.ServerConfig) -> list[str]:
    """Same as argv.build but without the backend whitelist, for tests that
    run a CPU-only build.  Forbidden flags still cannot appear."""
    args = argvmod.build(argvmod.ServerConfig(cfg.model, cfg.ctx, cfg.socket, cfg.key_file,
                                              "ROCm0", cfg.kv_q8, cfg.voice))
    i = args.index("--device")
    del args[i:i + 2]
    return args
