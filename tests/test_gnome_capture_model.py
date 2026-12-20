"""Exercise the real socket and verification paths with disposable model files."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest

from forest import settings
from forest.gnome import capture_model, local_model
from forest.llm.models import HashMismatch, ModelFile, ModelStore
from forest.llm.presets import PRESETS, Preset
from forest.llm.server import LaunchOptions


@pytest.fixture
def speech(tmp_path, monkeypatch, stand_in_bwrap):
    tests = Path(__file__).resolve().parent
    binary = tmp_path / "bin"
    binary.mkdir()
    server = binary / "llama-server"
    server.write_text(f'#!/bin/sh\nexec /usr/bin/python3 -I {tests / "fake_llama_server.py"} "$@"\n')
    server.chmod(0o755)
    for variable in ("XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_STATE_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    store = ModelStore()
    store.dir.mkdir(parents=True)
    preset = next(p for p in PRESETS if p.voice)

    def file(part, data):
        path = store.dir / part.filename
        path.write_bytes(data)
        part = replace(part, size=len(data), sha256=sha256(data).hexdigest())
        return ModelFile(path.name, path, part if isinstance(part, Preset) else None,
                         part.sha256, part.size, voice=None if isinstance(part, Preset) else part)

    model = file(preset, b"fixture")
    part = file(preset.voice, b"speech")
    monkeypatch.setattr(store, "get", lambda _: model)
    monkeypatch.setattr(store, "voice", lambda _: part)
    monkeypatch.setattr(capture_model, "ModelStore", lambda: store)
    monkeypatch.setattr(capture_model, "LaunchOptions", lambda **kw: LaunchOptions(
        **kw, extra_ro=(tests, binary)))
    return settings.Settings(model=model.name, server_path=str(server)), part


def test_verified_speech_session_owns_slot_and_transcribes(speech):
    saved, _ = speech
    stop = Event()
    result = []

    def ready(provider):
        assert local_model._slot.locked()
        with memoryview(bytearray(b"ab" * 16000)) as pcm:
            result.append(provider.transcribe(pcm, stop.is_set))
        stop.set()

    capture_model.serve(saved, stop, ready)
    assert result == ["你好世界"]
    assert not local_model._slot.locked()


def test_changed_voice_part_and_absent_sandbox_never_enable_recording(speech, stand_in_bwrap):
    saved, part = speech
    part.path.write_bytes(b"broken")
    with pytest.raises(HashMismatch):
        capture_model.serve(saved, Event(), pytest.fail)
    assert not local_model._slot.locked()
    stand_in_bwrap("missing")
    capture_model.serve(saved, Event(), pytest.fail)


def test_no_audio_capability_or_cancelled_wait_never_enables_recording(speech, monkeypatch):
    saved, _ = speech
    monkeypatch.setattr(capture_model.client, "audio_input", lambda *_: False)
    capture_model.serve(saved, Event(), pytest.fail)
    with local_model._slot:
        stop = Event()
        stop.set()
        capture_model.serve(saved, stop, pytest.fail)
