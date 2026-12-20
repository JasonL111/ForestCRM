"""Toolkit-independent request boundary for real and sample Assistant turns.

A frontend owns this session and polls drain() on its UI thread. The supplied
transport is trusted to cooperate with cancellation; this module deliberately
does not configure, launch or contact the real backend. It holds no history.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from typing import Literal, Protocol

from ..llm import prompts


class Transport(Protocol):
    def __call__(self, messages: list[dict[str, str]], *,
                 should_stop: Callable[[], bool], max_tokens: int,
                 temperature: float, no_thinking: bool) -> Iterator[str]: ...


@dataclass(frozen=True)
class ReplyEvent:
    kind: Literal["piece", "done", "stopped", "error"]
    text: str = ""


@dataclass
class _Turn:
    stop: Event = field(default_factory=Event)
    pieces: list[str] = field(default_factory=list)
    done: bool = False
    failed: bool = False


class AssistantSession:
    """One in-memory turn at a time; lock is terminal for this session."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._guard = Lock()
        self._turn: _Turn | None = None
        self._locked = False

    def start(self, task: str, question: str, *,
              selected_notes: Sequence[prompts.Note] = (),
              language: str = prompts.DEFAULT_LANGUAGE,
              channel: str = "wechat") -> bool:
        """Snapshot only the explicitly supplied notes; return false if unavailable."""
        with self._guard:
            if self._locked or self._turn is not None:
                return False
            if task == prompts.DRAFT and channel == "email":
                if not question.strip():
                    return False
                messages = prompts.email_from_details(question, list(selected_notes))
                temperature = 0.2
            else:
                messages = prompts.build_messages(task, question, list(selected_notes),
                                                  language=language, channel=channel)
                temperature = prompts.TEMPERATURE[task]
            turn = self._turn = _Turn()
        worker = Thread(target=self._run, args=(turn, messages, task, temperature), daemon=True)
        try:
            worker.start()
        except RuntimeError:
            with self._guard:
                if self._turn is turn:
                    turn.failed = turn.done = True
        return True

    def _run(self, turn: _Turn, messages: list[dict[str, str]], task: str, temperature: float) -> None:
        failed = False
        try:
            if turn.stop.is_set():
                return
            for piece in self._transport(messages, should_stop=turn.stop.is_set,
                                         max_tokens=prompts.MAX_ANSWER_TOKENS[task],
                                         temperature=temperature, no_thinking=True):
                with self._guard:
                    if self._turn is not turn or turn.stop.is_set():
                        break
                    turn.pieces.append(piece)
        except Exception:
            # A transport error may contain request data. Never emit or log it.
            failed = True
        finally:
            with self._guard:
                if self._turn is turn:
                    turn.failed, turn.done = failed, True

    def stop(self) -> None:
        """Drop undelivered pieces immediately, keeping the worker's slot until it exits."""
        with self._guard:
            if turn := self._turn:
                turn.stop.set()
                turn.pieces.clear()

    def lock(self) -> None:
        """Drop pending output and reject all future turns in this session."""
        with self._guard:
            self._locked = True
            if turn := self._turn:
                turn.stop.set()
                turn.pieces.clear()
                self._turn = None

    def drain(self) -> tuple[ReplyEvent, ...]:
        """Read pending events on the UI thread; caller clears displayed text on lock."""
        with self._guard:
            if (turn := self._turn) is None:
                return ()
            events = [ReplyEvent("piece", piece) for piece in turn.pieces]
            turn.pieces.clear()
            if turn.done:
                kind: Literal["done", "stopped", "error"] = (
                    "stopped" if turn.stop.is_set() else "error" if turn.failed else "done"
                )
                events.append(ReplyEvent(kind))
                self._turn = None
            return tuple(events)
