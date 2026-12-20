"""Qt side of the local model: runs the slow steps (sandbox check, hashing,
download, stopping) on worker threads and reports back with signals.

The 本地模型 page (model_page.py) only shows what this object says; the
assistant (assistant.py) uses the same object to reach llama-server.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal

from .. import bundle, flatpak, safelog
from .. import settings as settings_mod
from ..i18n import tr, tr_noop
from ..llm import client, download
from ..llm.models import HashMismatch, ModelFile, ModelStore, UnknownModel, sha256_file
from ..llm.presets import CPU_BACKEND, PRESETS, by_filename, voice_by_filename
from ..llm.server import LaunchOptions, LlamaServer, ServerError, State

TEST_PROMPT = tr_noop("用一句话介绍你自己。")


def permille_step(done: int, total: int) -> int:
    """Which thousandth of the file we are at; -1 when the size is unknown."""
    return done * 1000 // total if total > 0 else -1


def _backend_name(backend: str) -> str:
    return "CPU" if backend == CPU_BACKEND else backend


@dataclass
class Status:
    phase: str          # idle, checking, verifying, loading, ready, stopping, exited, failed
    text: str           # one line for the user
    progress: int = -1  # 0..100 while verifying, else -1
    hint: str = ""      # second line (why it stopped, what to try)


class ModelController(QObject):
    status_changed = Signal(object)            # Status
    models_changed = Signal()
    # Byte counts go through as Python ints: model files are bigger than 2 GiB,
    # and an `int` signal argument is 32-bit and wraps around.
    download_progress = Signal(str, object, object)  # filename, done, total
    download_finished = Signal(str, str)       # filename, error ("" = ok)
    trust_finished = Signal(str, str)          # filename, error
    test_piece = Signal(str)
    test_finished = Signal(str)                # error ("" = ok)
    # internal, emitted from worker threads
    _sandbox_result = Signal(object, object)   # SelfTest, ModelFile
    _started = Signal(str)                     # error
    _verify_progress = Signal(int)

    def __init__(self, settings: settings_mod.Settings, prompter, parent_widget: Callable,
                 store: ModelStore | None = None, server: LlamaServer | None = None,
                 save_settings: Callable[[], None] = lambda: None):
        super().__init__()
        self.settings = settings
        self.prompter = prompter
        self.parent_widget = parent_widget
        self.store = store or ModelStore()
        self.server = server or LlamaServer(self.store)
        self.save_settings = save_settings
        self.extra_ro: tuple[Path, ...] = ()   # tests only
        self.bundle_root: Path = bundle.ROOT    # tests point this at a fake bundle
        self.status = Status("idle", tr("未启动"))
        self.running_ctx = 0          # context length the running server was started with
        # Set when the GPU could not start and forest went on with the CPU:
        # why, and the GPU attempt's output for 复制日志 (memory only).
        self.cpu_reason = ""
        self._gpu_log = ""
        self._downloads: dict[str, threading.Event] = {}
        self._cancel_verify = threading.Event()
        self._test_stop = threading.Event()
        self._timer = QTimer(self)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._poll)
        self._sandbox_result.connect(self._on_sandbox_result)
        self._started.connect(self._on_started)
        self._verify_progress.connect(self._on_verify_progress)
        self.download_finished.connect(self._download_done)
        self.trust_finished.connect(self._trust_done)
        # The last thing that went wrong with each model file, shown in its
        # row on the page until it is tried again (HIG Feedback: status near
        # the item it describes).  Memory only; no names are logged.
        self.errors: dict[str, str] = {}
        # .gguf files put into the models folder by hand show up without a
        # restart: watch the folder, and look again when the page is shown.
        self._folder_seen = self._folder_snapshot()
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _p: self._folder_timer.start())
        self._folder_timer = QTimer(self)
        self._folder_timer.setSingleShot(True)
        self._folder_timer.setInterval(250)
        self._folder_timer.timeout.connect(self.check_folder)
        self._watch_folder()

    # ------------------------------------------------------------- settings
    def current_model(self) -> ModelFile:
        name = self.settings.model or PRESETS[0].filename
        try:
            return self.store.get(name)
        except UnknownModel:
            return self.store.get(PRESETS[0].filename)

    def ctx_for(self, m: ModelFile) -> int:
        if self.settings.ctx:
            return self.settings.ctx
        return m.preset.ctx if m.preset else 8192

    def choose(self, name: str) -> None:
        self.settings.model = name
        self.save_settings()
        self.models_changed.emit()

    def set_option(self, **kw) -> None:
        for k, v in kw.items():
            setattr(self.settings, k, v)
        self.save_settings()

    def voice_part(self) -> ModelFile | None:
        """The current model's voice part (present or not); None when the
        model has none."""
        return self.store.voice(self.current_model())

    def voice_state(self) -> str:
        """What 听写 needs before it can turn speech into text:
        unsupported (this model has no voice part), missing (not downloaded),
        restart (the running model was started without it), or ok (it is
        loaded, or will be at the next start)."""
        v = self.voice_part()
        if v is None:
            return "unsupported"
        if not v.present:
            return "missing"
        if self.running() and not self.server.voice:
            return "restart"
        return "ok"

    def busy(self) -> bool:
        return self.status.phase in ("checking", "verifying", "loading", "stopping")

    def running(self) -> bool:
        return self.status.phase in ("loading", "ready")

    # ---------------------------------------------------------- the folder
    def _folder_snapshot(self) -> frozenset:
        """The .gguf files in the models folder, with their sizes."""
        try:
            return frozenset((e.name, e.stat(follow_symlinks=False).st_size)
                             for e in os.scandir(self.store.dir) if e.name.endswith(".gguf"))
        except OSError:
            return frozenset()

    def _watch_folder(self) -> None:
        d = str(self.store.dir)
        if d not in self._watcher.directories() and os.path.isdir(d):
            self._watcher.addPath(d)

    def check_folder(self) -> bool:
        """Look at the models folder again; tell the page when files came or
        went.  True when something changed."""
        self._watch_folder()
        seen = self._folder_snapshot()
        if seen == self._folder_seen:
            return False
        self._folder_seen = seen
        self.models_changed.emit()
        return True

    def _set(self, status: Status) -> None:
        self.status = status
        self.status_changed.emit(status)

    def server_choice(self) -> bundle.ServerChoice:
        if flatpak.inside():
            # The package has one llama-server, built with Vulkan only, and
            # never runs it outside the Flatpak sub-sandbox.
            return bundle.ServerChoice(flatpak.SERVER, None, True)
        return bundle.resolve_server(self.settings.server_path, self.bundle_root)

    def is_bundle(self) -> bool:
        return flatpak.inside() or bundle.active(self.bundle_root)

    def effective_backend(self) -> str:
        return bundle.backend_for(self.server_choice(), self.settings.backend)

    def log_text(self) -> str:
        """What 复制日志 copies: the settings of the last run and
        llama-server's last lines, from memory.  No notes, no file names."""
        from .. import __version__
        ch = self.server_choice()
        where = tr("Flatpak 隔离环境") if flatpak.inside() else tr("bwrap 沙箱")
        program = tr("内置") if ch.builtin else ch.path
        m = self.current_model()
        header = [f"forest {__version__} · {where}",
                  tr("llama-server：{program} · 后端 {backend}", program=program,
                     backend=_backend_name(self.server.backend or self.effective_backend())),
                  tr("模型：{model} · 上下文 {ctx} · 省显存 {kv}", model=m.label,
                     ctx=self.running_ctx or self.ctx_for(m),
                     kv=tr("开") if self.settings.kv_q8 else tr("关"))]
        if self.status.phase in ("exited", "failed"):
            header.append(tr("状态：{status}", status=self.status.text))
        text = self.server.log_text(header)
        if self._gpu_log:
            text = f"{self._gpu_log}\n" + tr("—— 显卡没能启动，改用 CPU ——") + f"\n{text}"
        return text

    def has_log(self) -> bool:
        return bool(self.server.tail() or self._gpu_log)

    def _options(self) -> LaunchOptions:
        ch = self.server_choice()
        backend = CPU_BACKEND if self.cpu_reason else bundle.backend_for(ch, self.settings.backend)
        return LaunchOptions(server=ch.path, backend=backend, gpu=not self.cpu_reason,
                             ctx=self.ctx_for(self.current_model()), kv_q8=self.settings.kv_q8,
                             extra_ro=self.extra_ro, server_root=ch.root)

    def _cpu_hint(self) -> str:
        return tr("显卡没能用上，现在用 CPU 运行，回答会慢很多。原因：{reason}\n"
                  "「复制日志」里有显卡那次的完整输出。", reason=self.cpu_reason)

    def _fall_back_to_cpu(self, reason: str, m: ModelFile) -> None:
        """The GPU could not start.  Keep the sandbox exactly as it is and
        run on the CPU instead, saying why."""
        self._gpu_log = self.log_text()
        if self.server.proc is not None and self.server.returncode is not None:
            self.server.clear()
        self.cpu_reason = reason.split("\n")[0]
        safelog.event("gpu_fallback_cpu", self.server.log)
        self._set(Status("checking", tr("显卡没能启动，改用 CPU…"), hint=self._cpu_hint()))
        opts = self._options()
        threading.Thread(target=lambda: self._sandbox_result.emit(self.server.self_test(opts, m), m),
                         daemon=True).start()

    # ---------------------------------------------------------------- start
    def start(self) -> None:
        if self.busy() or self.running():
            return
        m = self.current_model()
        if not m.present:
            self._set(Status("failed", tr("还没有模型文件"), hint=tr("先在下面下载一个模型，或者把 .gguf 文件放进模型文件夹。")))
            return
        if m.expected is None:
            self._set(Status("failed", tr("这个模型文件尚未信任"), hint=tr("先点它旁边的「信任…」。")))
            return
        if self.server.proc is not None and self.server.returncode is not None:
            self.server.clear()
        self.cpu_reason = ""
        self._gpu_log = ""
        self._set(Status("checking", tr("正在检查沙箱…")))
        opts = self._options()
        threading.Thread(target=lambda: self._sandbox_result.emit(self.server.self_test(opts, m), m),
                         daemon=True).start()

    def _on_sandbox_result(self, result, m: ModelFile) -> None:
        if result.ok:
            self._launch(m)
            return
        if result.missing and not self.cpu_reason:
            self._fall_back_to_cpu(result.reason, m)
            return
        # The model only ever runs in the sandbox: no sandbox, no model.
        # Notes, reminders and export keep working without it.
        safelog.event("sandbox_check_failed", self.server.log)
        reason = result.reason
        if flatpak.inside():
            self._set(Status("failed", tr("模型的隔离环境建不起来，模型没有启动"),
                             hint=tr("{reason}\nForest 只在隔离环境里运行模型；笔记、提醒和导出照常能用。", reason=reason)))
            return
        self._set(Status("failed", tr("沙箱建不起来，模型没有启动"),
                         hint=tr("{reason}\nForest 只在沙箱里运行模型；笔记、提醒和导出照常能用。", reason=reason)))

    def _launch(self, m: ModelFile) -> None:
        self._cancel_verify.clear()
        self._set(Status("verifying", tr("正在核对模型文件…"), progress=0))
        opts = self._options()
        # A downloaded voice part is loaded with its model, so 听写 works
        # without a restart.  It is hashed like the model itself.
        voice = self.store.voice(m)
        voice = voice if voice is not None and voice.present else None

        self._pending = (m, opts, voice)

        def work():
            # Hashing runs here; the process itself is started on the GUI
            # thread (see LlamaServer.start).
            try:
                self.server.verify(m, progress=lambda d, t: self._verify_progress.emit(int(d * 100 / max(t, 1))),
                                   cancelled=self._cancel_verify.is_set, voice=voice)
                self._started.emit("")
            except HashMismatch:
                self._started.emit("hash")
            except InterruptedError:
                self._started.emit("cancel")
            except (UnknownModel, OSError, ValueError) as e:
                self._started.emit(str(e) or type(e).__name__)
        threading.Thread(target=work, daemon=True).start()

    def _on_verify_progress(self, pct: int) -> None:
        if self.status.phase == "verifying" and pct != self.status.progress:
            self._set(Status("verifying", tr("正在核对模型文件…"), progress=pct))

    def _on_started(self, err: str) -> None:
        if err == "hash":
            self._set(Status("failed", tr("模型文件和记录的不一致，没有加载"),
                             hint=tr("文件可能下载不完整或被改过。删掉它重新下载，或者重新信任。")))
        elif err == "cancel":
            self._set(Status("idle", tr("未启动")))
        elif err:
            self._set(Status("failed", tr("没能启动"), hint=err))
        else:
            m, opts, voice = self._pending
            try:
                self.server.start(m, opts, verify=False, voice=voice)
            except (ServerError, OSError, ValueError) as e:
                self._set(Status("failed", tr("没能启动"), hint=str(e) or type(e).__name__))
                return
            self.running_ctx = opts.ctx
            if self.cpu_reason:
                self._set(Status("loading", tr("正在用 CPU 加载模型…"), hint=self._cpu_hint()))
            else:
                self._set(Status("loading", tr("正在加载模型…")))
            self._timer.start()

    def _poll(self) -> None:
        s = self.server.poll()
        if s is State.READY and self.status.phase != "ready":
            if self.cpu_reason:
                self._set(Status("ready", tr("就绪（用 CPU）"), hint=self._cpu_hint()))
            else:
                self._set(Status("ready", tr("就绪")))
        elif s is State.EXITED:
            self._timer.stop()
            if self.server.gpu_crashed() and not self.cpu_reason:
                self._fall_back_to_cpu(self.server.exit_hint(), self.current_model())
                return
            self._set(Status("exited", tr("模型意外停止了"), hint=self.server.exit_hint()))
        elif s is State.STOPPED:
            self._timer.stop()

    # ----------------------------------------------------------------- stop
    def stop(self, wait: bool = False) -> None:
        if self.status.phase == "verifying":
            self._cancel_verify.set()
            return
        self._test_stop.set()
        if self.server.proc is None or self.server.returncode is not None:
            self._timer.stop()
            self._set(Status("idle", tr("未启动")))
            return
        self._timer.stop()
        self._set(Status("stopping", tr("正在停止…")))
        if wait:
            self.server.stop()
            self._set(Status("idle", tr("未启动")))
            return

        def work():
            self.server.stop()
        t = threading.Thread(target=work, daemon=True)
        t.start()
        QTimer.singleShot(0, lambda: self._wait_stopped(t))

    def _wait_stopped(self, t: threading.Thread) -> None:
        if t.is_alive():
            QTimer.singleShot(100, lambda: self._wait_stopped(t))
        else:
            self._set(Status("idle", tr("未启动")))

    def restart(self) -> None:
        if self.server.proc is not None and self.server.returncode is not None:
            self.server.clear()
        self.start()

    def reload_with_voice(self) -> None:
        """Stop a model that was started before its voice part was there
        and start it again with it."""
        if self.voice_state() != "restart" or self.busy():
            return
        self.stop(wait=True)
        self.start()

    # ---------------------------------------------------------- one test line
    def test_line(self) -> None:
        """A fixed question that contains nothing from the notes."""
        if self.status.phase != "ready":
            return
        self._test_stop.clear()
        sock, key = self.server.socket_path, self.server.key

        def work():
            try:
                for piece in client.stream_chat(sock, key, [{"role": "user", "content": tr(TEST_PROMPT)}],
                                                should_stop=self._test_stop.is_set, max_tokens=80):
                    self.test_piece.emit(piece)
                self.test_finished.emit("")
            except client.ClientError as e:
                self.test_finished.emit(str(e))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------- download
    def downloading(self, filename: str) -> bool:
        return filename in self._downloads

    def download(self, filename: str) -> None:
        preset = by_filename(filename) or voice_by_filename(filename)
        if preset is None or filename in self._downloads:
            return
        if not self.prompter.confirm_download(self.parent_widget(), preset):
            return
        cancel = threading.Event()
        self._downloads[filename] = cancel
        self.errors.pop(filename, None)
        safelog.event("model_download_start", self.server.log, model=preset.key)

        def work():
            try:
                last = [-1]

                def progress(d: int, t: int) -> None:
                    step = permille_step(d, t)
                    if step != last[0]:          # at most ~1000 updates per file
                        last[0] = step
                        self.download_progress.emit(filename, d, t)
                download.download(preset, self.store.dir, progress=progress,
                                  cancelled=cancel.is_set)
                self.download_finished.emit(filename, "")
            except download.DownloadError as e:
                self.download_finished.emit(filename, str(e))
        threading.Thread(target=work, daemon=True).start()
        self.models_changed.emit()

    def _download_done(self, filename: str, err: str) -> None:
        self._downloads.pop(filename, None)
        if err and err != tr("已取消"):
            self.errors[filename] = tr("{reason}。可以再试一次。", reason=err.rstrip("。"))
        else:
            self.errors.pop(filename, None)
        self._folder_seen = self._folder_snapshot()
        p = by_filename(filename) or voice_by_filename(filename)
        safelog.event("model_download_failed" if err else "model_download_done", self.server.log,
                      model=p.key if p else "custom")
        self.models_changed.emit()

    def cancel_download(self, filename: str) -> None:
        ev = self._downloads.get(filename)
        if ev:
            ev.set()

    # --------------------------------------------------------------- delete
    def delete_model(self, filename: str) -> None:
        """Delete one downloaded or added model file after asking.  A model
        that is running is stopped first."""
        try:
            m = self.store.get(filename)
        except UnknownModel:
            return
        if not m.present or self.downloading(filename):
            return
        parent = self.parent_widget()
        if self.busy():
            self.prompter.info(parent, tr("启动中，暂时不能删除"), tr("模型正在检查、启动或停止，等它停下来再删。"))
            return
        voice = voice_by_filename(filename)
        in_use = self.running() and (self.server.model_name == filename or bool(
            voice and self.server.voice and by_filename(self.server.model_name or "")
            and by_filename(self.server.model_name).voice == voice))
        if not self.prompter.delete_model(parent, m.label, m.name, m.size or 0, in_use):
            return
        if in_use:
            self.stop(wait=True)
        try:
            self.store.delete(filename)
        except (OSError, UnknownModel) as e:
            reason = str(e) if isinstance(e, UnknownModel) else type(e).__name__
            self.prompter.info(parent, tr("没能删除 {label}", label=m.label), tr("{name}：{reason}", name=m.name, reason=reason))
            self.models_changed.emit()
            return
        key = m.preset.key if m.preset else (m.voice.key if m.voice else "custom")
        safelog.event("model_deleted", self.server.log, model=key)
        self.errors.pop(filename, None)
        self._folder_seen = self._folder_snapshot()
        if not m.preset and self.settings.model == filename:
            self.settings.model = ""
            self.save_settings()
        self.models_changed.emit()

    # ---------------------------------------------------------------- trust
    def trust(self, filename: str) -> None:
        """Record the hash of a model file you put in the folder yourself,
        optionally checked against an official value you paste."""
        m = self.store.get(filename)
        if m.preset or m.voice or not m.present:
            return
        official = self.prompter.trust_model(self.parent_widget(), m.name, m.size or 0)
        if official is None:
            return
        self.errors.pop(filename, None)

        def work():
            try:
                digest = sha256_file(m.path)
            except OSError as e:
                self.trust_finished.emit(filename, tr("读不了这个文件（{error}），没有信任。", error=type(e).__name__))
                return
            if official and digest != official.strip().lower():
                self.trust_finished.emit(filename, tr("SHA-256 和你贴的不一致，没有信任这个文件。"))
                return
            self.store.record(m.name, digest)
            safelog.event("model_trusted", self.server.log)
            self.trust_finished.emit(filename, "")
        threading.Thread(target=work, daemon=True).start()

    def _trust_done(self, filename: str, err: str) -> None:
        if err:
            self.errors[filename] = err
        else:
            self.errors.pop(filename, None)
        self.models_changed.emit()
