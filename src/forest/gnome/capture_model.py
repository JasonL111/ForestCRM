"""One verified speech session, sharing G11's exclusive runtime socket."""
from dataclasses import replace
from time import monotonic

from .. import bundle, flatpak
from ..llm import client
from ..llm.dictation import LlamaTranscriber
from ..llm.models import ModelStore
from ..llm.presets import CPU_BACKEND
from ..llm.server import LaunchOptions, LlamaServer, State
from .local_model import _slot, current_name


def serve(saved, stop, ready):
    """Run on a worker that outlives the sandbox. Never open a mic here.

    A cancelled transcription may be blocked in a socket read. Stopping the
    server interrupts it. Keep the shared slot until the old socket is gone.
    """
    store = ModelStore()
    model = store.get(current_name(saved))
    part = store.voice(model)
    if not (model.present and model.expected and part and part.present and part.expected):
        return
    choice = (bundle.ServerChoice(flatpak.SERVER, None, True) if flatpak.inside()
              else bundle.resolve_server(saved.server_path))
    opts = LaunchOptions(server=choice.path, server_root=choice.root,
                         backend=bundle.backend_for(choice, saved.backend),
                         ctx=saved.ctx or model.preset.ctx, kv_q8=saved.kv_q8)
    while not _slot.acquire(timeout=0.1):
        if stop.is_set():
            return
    try:
        if stop.is_set():
            return
        server = LlamaServer(store)
        try:
            check = server.self_test(opts, model)
            if not check.ok and check.missing and not stop.is_set():
                opts = replace(opts, gpu=False, backend=CPU_BACKEND)
                check = server.self_test(opts, model)
            if not check.ok or stop.is_set():
                return
            # start verifies both files and their identities before launch.
            server.start(model, opts, voice=part, cancelled=stop.is_set)
            deadline = monotonic() + 120
            while not stop.is_set():
                state = server.poll()
                if state == State.READY:
                    if (server.voice and server.socket_path and server.key and not stop.is_set()
                            and client.audio_input(server.socket_path, server.key) and not stop.is_set()):
                        ready(LlamaTranscriber(server.socket_path, server.key))
                        while not stop.wait(0.1):
                            if server.poll() != State.READY:
                                break
                    return
                if state != State.LOADING or monotonic() >= deadline:
                    return
                stop.wait(0.15)
        finally:
            server.stop()
            server.clear()
    finally:
        _slot.release()
