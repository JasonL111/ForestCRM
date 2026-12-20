"""One exclusive sandbox. Only successful assistant turns may keep it warm."""
from concurrent.futures import Future
from dataclasses import replace
from threading import Event, Lock, Thread, Timer
from time import monotonic, sleep

from .. import bundle, flatpak
from ..i18n import tr_noop
from ..llm import client
from ..llm.models import HashMismatch, ModelStore, UnknownModel, identity, open_model
from ..llm.presets import CPU_BACKEND, PRESETS
from ..llm.server import LaunchOptions, LlamaServer, State

# The server owns one runtime socket. A cancelled worker must finish cleanup
# before a later worker can prepare that socket, even across library changes.
_slot = Lock()
IDLE_SECONDS = 300
_generation = object()
_warm = None  # Only accessed under _slot.


class _Process:
    def __init__(self, store, generation, signature):
        self.generation = generation
        self.server = LlamaServer(store)
        self.signature = signature
        self.release = Event()
        self.timer = None
        self.deadline = 0

    def launch(self, model, opts, cancelled):
        # bwrap --die-with-parent tracks the launching *thread*. Keep it alive
        # without retaining the request, its notes or its cancellation callback.
        ready = Future()

        def run():
            nonlocal cancelled
            try:
                self.server.start(model, opts, cancelled=cancelled)
            except Exception as exc:
                ready.set_exception(exc)
                return
            cancelled = None
            ready.set_result(None)
            self.release.wait()

        Thread(target=run, daemon=True).start()
        ready.result()

    def idle(self):
        self.deadline = monotonic() + IDLE_SECONDS

        def expire():
            with _slot:
                if _warm is self and self.timer is timer:
                    _discard()

        timer = self.timer = Timer(IDLE_SECONDS, expire)
        timer.daemon = True
        timer.start()


def _discard():
    global _warm
    if _warm is not None:
        process, _warm = _warm, None
        if process.timer:
            process.timer.cancel()
        try:
            process.server.stop()
            process.server.clear()
        finally:
            process.release.set()


def unload(*, wait=False):
    """Invalidate even queued turns immediately. Never block GTK on process exit."""
    global _generation
    _generation = object()

    def cleanup():
        with _slot:
            if _warm and _warm.generation is not _generation:
                _discard()

    if wait:
        cleanup()
    else:
        Thread(target=cleanup, daemon=True).start()


def current_name(saved):
    return saved.model or PRESETS[0].filename


class LocalTurn:
    def __init__(self, saved, owner=None):
        self.owner = owner
        self.generation = _generation
        self.phase = "preparing"
        self.saved = saved
        self.error = tr_noop("本地模型未能完成回答。请检查模型和上下文长度。")

    def __call__(self, messages, *, should_stop, **options):
        self.phase = "preparing"

        def cancelled():
            return self.generation is not _generation or should_stop()

        while not _slot.acquire(timeout=0.1):
            if cancelled():
                return
        try:
            if cancelled():
                return
            keep = False
            try:
                yield from self._run(messages, cancelled, options)
                if self.generation is not _generation:
                    # A settings change must not turn a partial answer into a draft.
                    self.error = tr_noop("已停止生成。")
                    raise InterruptedError
                if self.phase == "complete" and self.owner is not None and not cancelled():
                    _warm.idle()
                    keep = True
            finally:
                if not keep:
                    _discard()
        finally:
            _slot.release()

    def _run(self, messages, should_stop, options):
        global _warm
        store = ModelStore()
        saved = self.saved
        model = store.get(current_name(saved))
        if not model.present:
            self.error = tr_noop("请在设置的模型页下载或选择本地模型。")
            return
        if not model.expected:
            self.error = tr_noop("请先在设置的隐私页核对并信任这个文件。")
            return
        choice = (bundle.ServerChoice(flatpak.SERVER, None, True) if flatpak.inside()
                  else bundle.resolve_server(saved.server_path))
        opts = LaunchOptions(server=choice.path, server_root=choice.root,
                             backend=bundle.backend_for(choice, saved.backend),
                             ctx=saved.ctx or (model.preset.ctx if model.preset else 8192),
                             kv_q8=saved.kv_q8)
        with open_model(model.path) as stream:
            signature = (self.owner, model, identity(stream), opts)
        if (_warm and _warm.generation is self.generation and self.owner is not None
                and _warm.signature == signature
                and monotonic() < _warm.deadline and _warm.server.poll() == State.READY):
            _warm.timer.cancel()
            _warm.timer = None
            reuse = True
        else:
            _discard()
            _warm = _Process(store, self.generation, signature)
            reuse = False
        server = _warm.server
        finished = Event()
        watcher = None

        def interrupt():
            # Closing a blocked socket read cannot wait for another token.
            while not finished.wait(0.1):
                if should_stop():
                    server.stop()
                    return

        try:
            if not reuse:
                self.phase = "checking"
                self.error = tr_noop("模型沙箱不可用。请检查 bubblewrap 或 Flatpak 子沙箱和 llama-server。")
                check = server.self_test(opts, model)
                if not check.ok and check.missing and not should_stop():
                    opts = replace(opts, gpu=False, backend=CPU_BACKEND)
                    check = server.self_test(opts, model)
                if not check.ok or should_stop():
                    return
                self.error = tr_noop("无法在沙箱内启动模型。请检查模型文件和可用内存。")
                self.phase = "loading"
                _warm.launch(model, opts, should_stop)
                deadline = monotonic() + 120
                while not should_stop():
                    state = server.poll()
                    if state == State.READY:
                        break
                    if state != State.LOADING or monotonic() >= deadline:
                        return
                    sleep(0.15)
                if should_stop():
                    return
            self.phase = "generating"
            self.error = tr_noop("本地模型未能完成回答。请检查模型和上下文长度。")
            watcher = Thread(target=interrupt, daemon=True)
            watcher.start()
            sock, key = server.socket_path, server.key
            try:
                count = client.prompt_tokens(sock, key, messages, no_thinking=True)
            except client.AuthError:
                raise
            except client.ClientError:
                # Older servers enforce the context limit themselves.
                count = None
            if count is not None and count + options["max_tokens"] > opts.ctx:
                self.error = tr_noop("超出上下文长度。请减少引用或在设置中调大上下文。")
                return
            if not should_stop():
                yield from client.stream_chat(sock, key, messages, should_stop=should_stop,
                                              cache_prompt=False, **options)
                self.phase = "complete"
        except (HashMismatch, UnknownModel):
            self.error = tr_noop("模型校验失败。请重新下载或核对文件。")
            raise
        finally:
            finished.set()
            if watcher is not None:
                watcher.join()
