"""Sending one question to the model and streaming the answer back.

The question, the notes and the answer live only in this request and in
the 助手 page's widgets.  Nothing is written to disk; the log gets the
event name, the task and how many notes went with it.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from .. import safelog
from ..i18n import tr
from ..llm import client, prompts
from .llm_control import ModelController


class AssistantController(QObject):
    piece = Signal(str)
    finished = Signal(str, bool)        # error ("" = ok), stopped by the user
    _piece = Signal(int, str)
    _finished = Signal(int, str, bool)

    def __init__(self, models: ModelController):
        super().__init__()
        self.models = models
        self._id = 0
        self._busy = False
        self._stop = threading.Event()
        self._piece.connect(self._on_piece)
        self._finished.connect(self._on_finished)

    def busy(self) -> bool:
        return self._busy

    def ready(self) -> bool:
        return self.models.status.phase == "ready"

    def send(self, task: str, question: str, notes: list[prompts.Note], people: list[str] = (),
             language: str = prompts.DEFAULT_LANGUAGE, channel: str = "wechat", *, history: tuple[tuple[str, str], ...] = ()) -> str:
        """Start a request.  Returns an error message, or "" once it has started."""
        if self._busy:
            return tr("上一个回答还没结束")
        if not self.ready():
            return tr("模型还没就绪")
        messages = prompts.build_messages(task, question, notes, list(people), language, channel, history)
        max_tokens = prompts.MAX_ANSWER_TOKENS[task]
        temperature = prompts.TEMPERATURE[task]
        ctx = self.models.running_ctx
        sock, key = self.models.server.socket_path, self.models.server.key
        self._id += 1
        rid = self._id
        self._busy = True
        stop = self._stop = threading.Event()
        safelog.event("assistant_request", task=task, notes=len(notes))

        def work():
            try:
                try:
                    n = client.prompt_tokens(sock, key, messages, no_thinking=True)
                except client.AuthError:
                    raise
                except client.ClientError:
                    n = None            # counting failed; the server will refuse if it is too long
                if n is not None and ctx and n + max_tokens > ctx:
                    self._finished.emit(rid, tr("这次的笔记和问题有 {n} 个 token，再留出回答的 {max_tokens} 个，超过了上下文长度 {ctx}。去掉几篇笔记再试。", n=n, max_tokens=max_tokens, ctx=ctx), False)
                    return
                for p in client.stream_chat(sock, key, messages, should_stop=stop.is_set,
                                            max_tokens=max_tokens, temperature=temperature,
                                            no_thinking=True):
                    if stop.is_set():
                        break
                    self._piece.emit(rid, p)
                self._finished.emit(rid, "", stop.is_set())
            except client.ClientError as e:
                self._finished.emit(rid, str(e), stop.is_set())
        threading.Thread(target=work, daemon=True).start()
        return ""

    def stop(self) -> None:
        self._stop.set()

    def _on_piece(self, rid: int, text: str) -> None:
        if rid == self._id and not self._stop.is_set():
            self.piece.emit(text)

    def _on_finished(self, rid: int, err: str, stopped: bool) -> None:
        if rid != self._id:
            return
        self._busy = False
        if stopped:
            safelog.event("assistant_stopped")
        elif err:
            safelog.event("assistant_error", kind="too_long" if tr("上下文长度") in err else "server")
        else:
            safelog.event("assistant_done")
        self.finished.emit("" if stopped else err, stopped)
