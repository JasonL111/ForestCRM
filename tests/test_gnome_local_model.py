"""Run the GNOME transport against the existing Unix-socket test server."""
import hashlib
from pathlib import Path
from threading import Event, Thread

import pytest

from forest import settings
from forest.gnome import local_model
from forest.llm import prompts
from forest.llm.models import HashMismatch, ModelStore
from forest.llm.server import LaunchOptions


@pytest.fixture
def turn(tmp_path, monkeypatch, stand_in_bwrap):
    tests = Path(__file__).resolve().parent
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    server = bin_dir / "llama-server"
    server.write_text(f'#!/bin/sh\nexec /usr/bin/python3 -I {tests / "fake_llama_server.py"} "$@"\n')
    server.chmod(0o755)
    for var in ("XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path))
    store = ModelStore()
    store.dir.mkdir(parents=True)
    name = "local.gguf"
    (store.dir / name).write_bytes(b"fixture")
    store.record(name, hashlib.sha256(b"fixture").hexdigest())
    monkeypatch.setattr(local_model, "LaunchOptions", lambda **kw: LaunchOptions(
        **kw, extra_ro=(tests, bin_dir)))
    return local_model.LocalTurn(settings.Settings(model=name, server_path=str(server)))


def ask(turn, question="ECHO-NOTES", stop=lambda: False):
    messages = prompts.build_messages(prompts.CHAT, question, [prompts.Note("one.md", "fixture")])
    return "".join(turn(messages, should_stop=stop, max_tokens=1024,
                        temperature=0.2, no_thinking=True))


def test_gnome_local_stream_and_context(turn):
    assert "one.md" in ask(turn)
    assert not ask(turn, "HUGE-PROMPT")
    assert "上下文" in turn.error
    assert ask(turn, "hello") == "这是一个测试回答。" * 3


def test_gnome_refuses_unavailable_sandbox(turn, stand_in_bwrap):
    stand_in_bwrap("missing")
    assert not ask(turn)
    assert "沙箱" in turn.error


def test_gnome_verifies_before_every_launch(turn):
    (ModelStore().dir / turn.saved.model).write_bytes(b"changed")
    with pytest.raises(HashMismatch):
        ask(turn)
    assert "校验" in turn.error


def test_gnome_stop_during_blocking_request(turn, monkeypatch):
    started, stopped = Event(), Event()
    original = local_model.client.stream_chat

    def stream(*args, **kw):
        started.set()
        yield from original(*args, **kw)

    monkeypatch.setattr(local_model.client, "stream_chat", stream)
    thread = Thread(target=ask, args=(turn, "hello", stopped.is_set))
    thread.start()
    try:
        assert started.wait(10)
    finally:
        stopped.set()
        thread.join(10)
    assert not thread.is_alive()


@pytest.fixture
def assistant(turn):
    try:
        yield local_model.LocalTurn(turn.saved, object())
    finally:
        local_model.unload(wait=True)


def test_warm_turn_reuses_process_but_not_previous_notes(assistant, monkeypatch):
    import json
    bodies = []
    original = local_model.client.UnixHTTPConnection.request

    def record(conn, method, url, *args, **kwargs):
        if url == "/v1/chat/completions":
            bodies.append(json.loads(kwargs["body"]))
        return original(conn, method, url, *args, **kwargs)

    monkeypatch.setattr(local_model.client.UnixHTTPConnection, "request", record)
    assert "one.md" in ask(assistant)
    warm = local_model._warm
    process = warm.server.proc
    first_timer = warm.timer
    assert first_timer.interval == 300
    other = local_model.LocalTurn(assistant.saved, assistant.owner)
    messages = prompts.build_messages(prompts.DRAFT, "hello", [], language="French", channel="email")
    assert list(other(messages, should_stop=lambda: False, max_tokens=256))
    assert local_model._warm.server.proc is process and process.poll() is None
    assert not first_timer.is_alive() or first_timer.finished.is_set()
    assert warm.timer is not first_timer
    assert len(bodies) == 2 and all(b["cache_prompt"] is False for b in bodies)
    assert bodies[1]["messages"] == messages and "one.md" not in str(bodies[1])


def test_idle_deadline_terminates_and_next_request_reloads(assistant, monkeypatch):
    monkeypatch.setattr(local_model, "IDLE_SECONDS", 0.5)
    assert ask(assistant)
    process = local_model._warm.server.proc
    process.wait(timeout=10)
    assert ask(assistant)
    assert local_model._warm.server.proc is not process


def test_unload_invalidates_pending_turn_and_kills_process(assistant):
    assert ask(assistant)
    process = local_model._warm.server.proc
    pending = local_model.LocalTurn(assistant.saved, assistant.owner)
    local_model.unload()
    process.wait(timeout=10)
    assert not ask(pending)


def test_warm_model_never_crosses_library_or_context_change(assistant):
    assert ask(assistant)
    process = local_model._warm.server.proc
    other = local_model.LocalTurn(assistant.saved, object())
    assert ask(other)
    assert process.poll() is not None
    process = local_model._warm.server.proc
    other.saved.ctx = 4096
    assert ask(other)
    assert process.poll() is not None


def test_warm_model_replacement_requires_new_verification(assistant):
    assert ask(assistant)
    process = local_model._warm.server.proc
    (ModelStore().dir / assistant.saved.model).write_bytes(b"changed")
    with pytest.raises(HashMismatch):
        ask(assistant)
    assert process.poll() is not None and local_model._warm is None


def test_warm_restart_on_model_change_or_process_exit(assistant):
    assert ask(assistant)
    first = local_model._warm.server.proc
    store = ModelStore()
    (store.dir / "other.gguf").write_bytes(b"other")
    store.record("other.gguf", hashlib.sha256(b"other").hexdigest())
    assistant.saved.model = "other.gguf"
    assert ask(assistant)
    assert first.poll() is not None
    second = local_model._warm.server.proc
    second.terminate()
    second.wait(timeout=10)
    assert ask(assistant)
    assert local_model._warm.server.proc is not second


def test_unload_while_streaming_rejects_partial_draft(assistant):
    assert ask(assistant)
    process = local_model._warm.server.proc
    stream = assistant([{"role": "user", "content": "hello"}],
                       should_stop=lambda: False, max_tokens=256)
    assert next(stream)
    local_model.unload()
    with pytest.raises((InterruptedError, local_model.client.ClientError)):
        list(stream)
    assert process.poll() is not None and local_model._warm is None
