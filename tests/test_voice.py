"""Voice 速记: the voice part in the sandbox, speech to text over the socket,
the microphone buffer, and the 听写 button.

Nothing here touches a real microphone or the network: the recorder reads
from a fake source and the model is tests/fake_llama_server.py.
"""

import hashlib
import re
import threading
import time
from pathlib import Path

import pytest

from forest import mic
from forest.llm import argv as A
from forest.llm import client, dictation, sandbox
from forest.llm import flatpak_sandbox as fs
from forest.llm import subsandbox_guard as guard
from forest.llm.models import ModelFile, ModelStore
from forest.llm.presets import PRESETS, by_filename, voice_by_filename
from forest.llm.server import LaunchOptions, LlamaServer, ServerError, State
from forest.wipe import wipe

TESTS = Path(__file__).resolve().parent
FAKE = TESTS / "fake_llama_server.py"
SECOND = dictation.BYTES_PER_SECOND


def cfg(**kw):
    base = dict(model="/models/model.gguf", ctx=8192, socket="/run/app/llama.sock",
                key_file="/run/secrets/api-key", device="ROCm0")
    base.update(kw)
    return A.ServerConfig(**base)


def tone(seconds, quiet_at=()):
    """16 kHz 16-bit PCM: a loud square wave, silent around ``quiet_at``."""
    out = bytearray()
    for i in range(int(seconds * 10)):
        t = i / 10
        frame = b"\x00\x00" if any(abs(t - q) < 0.05 for q in quiet_at) else b"\x00\x40\x00\xc0"
        out += frame * (dictation.FRAME // len(frame))
    return out


# ------------------------------------------------------------ presets, models
def test_only_gemma_has_a_pinned_voice_part():
    with_voice = [p.key for p in PRESETS if p.voice]
    assert with_voice == ["gemma-4-12b", "gemma-4-e4b"]
    for p in PRESETS:
        if p.voice:
            v = p.voice
            assert v.url.startswith("https://huggingface.co/" + p.repo + "/resolve/main/")
            assert len(v.sha256) == 64 and v.size > 0
            # not a .gguf, so it is never listed (or chosen) as a model
            assert v.filename.endswith(".mmproj") and voice_by_filename(v.filename) is v
            assert by_filename(v.filename) is None


def test_store_handles_voice_parts(tmp_path):
    store = ModelStore(tmp_path / "m", tmp_path / "h.json")
    store.dir.mkdir()
    v = PRESETS[0].voice
    (store.dir / v.filename).write_bytes(b"x")
    assert [m.name for m in store.list()] == [p.filename for p in PRESETS]
    model = store.get(PRESETS[0].filename)
    part = store.voice(model)
    assert part.voice is v and part.expected == v.sha256 and part.present
    assert part.label == "Gemma 4 12B QAT 语音组件"
    assert store.voice(store.get(PRESETS[2].filename)) is None
    with pytest.raises(ValueError):
        store.record(v.filename, "0" * 64)
    with pytest.raises(Exception):          # pinned size: a 1-byte file is refused
        store.verify(part)
    assert store.delete(v.filename) == 1 and not (store.dir / v.filename).exists()
    assert store.recorded() == {}


# ----------------------------------------------------------------- command line
def test_argv_with_voice():
    a = A.build(cfg(voice="/models/voice.gguf"))
    assert a[:6] == ["-m", "/models/model.gguf", "--mmproj", "/models/voice.gguf",
                     "--ctx-checkpoints", "0"]
    assert "--no-mmproj" not in a
    A.check(a)


@pytest.mark.parametrize("change", [
    lambda a: a + ["--no-mmproj"],                                    # both
    lambda a: [x for x in a if x not in ("--ctx-checkpoints", "0")],  # checkpoints kept
    lambda a: [("4" if x == "0" else x) for x in a],                  # some checkpoints
    lambda a: [("relative.gguf" if x == "/models/voice.gguf" else x) for x in a],
    lambda a: [("/models/voice.bin" if x == "/models/voice.gguf" else x) for x in a],
    lambda a: a + ["-mm", "/x.gguf"],
    lambda a: a + ["--mmproj-url", "https://example.com/x"],
])
def test_argv_voice_rejected(change):
    with pytest.raises(A.ArgvError):
        A.check(change(A.build(cfg(voice="/models/voice.gguf"))))


def test_argv_needs_mmproj_decision():
    a = A.build(cfg())
    with pytest.raises(A.ArgvError):
        A.check([x for x in a if x != "--no-mmproj"])


# --------------------------------------------------------------------- sandbox
def test_bwrap_binds_and_checks_the_voice_part(tmp_path):
    model, voice = tmp_path / "m.gguf", tmp_path / "v.mmproj"
    a = sandbox.bwrap_argv("/usr/bin/bwrap", "/usr/bin/llama-server", model, tmp_path / "run", None,
                           A.build(cfg(voice=sandbox.VOICE_IN)), gpu=False,
                           digest="a" * 64, voice=voice, voice_digest="b" * 64)
    i = a.index(str(voice))
    assert a[i - 1:i + 2] == ["--ro-bind", str(voice), sandbox.VOICE_IN]
    sep = a.index("--")
    # both files are hashed inside the sandbox before llama-server starts
    script = next(x for x in a[sep:] if "sha256sum" in x)
    j = a.index(script)
    assert a[j + 2:j + 7] == [sandbox.MODEL_IN, "a" * 64, sandbox.VOICE_IN, "b" * 64, "--"]
    # Landlock lets it read the voice part, and nothing more
    assert a[a.index("--voice") + 1] == sandbox.VOICE_IN
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv("/usr/bin/bwrap", "/usr/bin/llama-server", model, tmp_path, None, [],
                           gpu=False, digest="a" * 64, voice=voice)


def test_flatpak_exposes_the_voice_part_read_only(tmp_path):
    model, voice = tmp_path / "m.gguf", tmp_path / "v.mmproj"
    a = fs.spawn_argv("/usr/bin/flatpak-spawn", "/app/bin/llama-server", model, tmp_path / "run",
                      None, [], gpu=False, digest="a" * 64, voice=voice, voice_digest="b" * 64)
    head = a[:a.index("--")]
    exposed = [x for x in head if x.startswith("--sandbox-expose")]
    assert exposed == [f"--sandbox-expose-path-ro={model}", f"--sandbox-expose-path-ro={voice}",
                       f"--sandbox-expose-path={tmp_path / 'run'}"]
    opts = guard.parse(a[a.index(fs.flatpak.GUARD) + 1:])
    assert opts["ro"] == [str(model), str(voice)] and opts["digests"] == ["a" * 64, "b" * 64]


@pytest.mark.parametrize("argv", [
    ["--ro", "/a", "--ro", "/b", "--ro", "/c", "--rw", "/r", "--", "/app/bin/x"],
    ["--ro", "/a", "--ro", "/b", "--rw", "/r", "--sha256", "a" * 64, "--", "/app/bin/x"],
    ["--ro", "/a", "--rw", "/r", "--rw", "/s", "--", "/app/bin/x"],
])
def test_guard_refuses_extra_files(argv):
    with pytest.raises(guard.Refused):
        guard.parse(argv)


# ------------------------------------------------------------------ dictation
def test_clips_cut_at_a_pause():
    pcm = tone(75, quiet_at=(27.0, 55.0))
    cuts = dictation.clips(memoryview(pcm))
    assert len(cuts) == 3 and cuts[0][0] == 0 and cuts[-1][1] == len(pcm)
    assert all(e - s <= 30 * SECOND for s, e in cuts)
    assert abs(cuts[0][1] - 27.05 * SECOND) < 0.1 * SECOND
    assert all(s % 2 == 0 for s, _ in cuts)
    assert dictation.clips(memoryview(tone(3))) == [(0, 3 * SECOND)]
    assert dictation.clips(memoryview(bytearray())) == []


def test_join_and_clean():
    assert dictation.join(["你好", "world", "again", "。好"]) == "你好world again。好"
    assert dictation.clean("a\nb\x00  c ") == "a b c"


def test_wav_header():
    h = dictation.wav_header(32000)
    assert len(h) == 44 and h[:4] == b"RIFF" and h[8:16] == b"WAVEfmt " and h[36:40] == b"data"
    assert int.from_bytes(h[24:28], "little") == 16000 and int.from_bytes(h[40:44], "little") == 32000


def test_transcriber_overwrites_with_silence_and_wipes():
    sent = []

    def send(sock, key, wav, prompt, should_stop, max_tokens):
        sent.append((bytes(wav), max_tokens))
        assert prompt == dictation.PROMPT
        return "" if max_tokens == 1 else f"第{len(sent)}段"
        # the clip is wiped once send returns

    t = dictation.LlamaTranscriber("/s", "k", send=send)
    pcm = tone(40, quiet_at=(28.0,))
    assert t.transcribe(memoryview(pcm)) == "第1段第2段"
    assert [m for _, m in sent] == [400, 400, 1]
    longest = max(len(w) for w, _ in sent[:2])
    silence = sent[-1][0]
    assert len(silence) == longest and not any(silence[44:])


def test_transcriber_overwrites_even_when_it_fails():
    sent = []

    def send(sock, key, wav, prompt, should_stop, max_tokens):
        sent.append(max_tokens)
        if max_tokens != 1:
            raise client.ClientError("gone")
        raise client.ClientError("still gone")      # the overwrite never raises

    t = dictation.LlamaTranscriber("/s", "k", send=send)
    with pytest.raises(client.ClientError):
        t.transcribe(memoryview(tone(2)))
    assert sent == [400, 1]


def test_wipe():
    b = bytearray(b"secret" * 100)
    wipe(b)
    assert b == bytearray(600)
    wipe(bytearray())


# ---------------------------------------------------------------- microphone
class FakeSource:
    def __init__(self, sample=b"\x00\x20", fail_after=None):
        self.sample = sample
        self.fail_after = fail_after
        self.reads = 0
        self.opened = self.closed = False

    def open(self):
        self.opened = True

    def read_into(self, view):
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            raise mic.MicError("麦克风中途断开了。")
        n = len(view)
        view[:] = (self.sample * (n // len(self.sample)))[:n]
        time.sleep(0.002)

    def close(self):
        self.closed = True


def wait(pred, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_recording_fills_one_buffer_and_wipes_it():
    ended = []
    src = FakeSource()
    rec = mic.Recording(src, max_seconds=60, on_end=ended.append)
    size = len(rec.buffer)
    rec.start()
    assert wait(lambda: rec.seconds >= 0.5)
    rec.stop()
    assert ended == [""] and src.closed
    assert len(rec.buffer) == size                     # never grew, never copied
    audio = rec.audio()
    assert len(audio) == rec.length and bytes(audio[:2]) == b"\x00\x20"
    assert 0.2 < rec.level < 0.3
    audio.release()
    rec.wipe()
    assert rec.length == 0 and not any(rec.buffer)


def test_recording_stops_when_full():
    ended = []
    rec = mic.Recording(FakeSource(), max_seconds=1, on_end=ended.append)
    rec.start()
    assert wait(lambda: ended)
    assert rec.full and rec.length == len(rec.buffer) and ended == [""]


def test_recording_reports_a_lost_microphone():
    ended = []
    rec = mic.Recording(FakeSource(fail_after=3), max_seconds=10, on_end=ended.append)
    rec.start()
    assert wait(lambda: ended)
    assert ended == ["麦克风中途断开了。"] and rec.length == 3 * mic.CHUNK
    rec.cancel()
    assert not any(rec.buffer)


def test_no_microphone():
    class NoMic(FakeSource):
        def open(self):
            raise mic.MicError("打不开麦克风。")
    rec = mic.Recording(NoMic(), max_seconds=1)
    with pytest.raises(mic.MicError):
        rec.start()


def test_pulse_source_reports_missing_library(monkeypatch):
    def refuse(name):
        raise OSError(name)
    monkeypatch.setattr(mic.ctypes, "CDLL", refuse)
    with pytest.raises(mic.MicError):
        mic.PulseSource()


# ---------------------------------------------------------- with the model
@pytest.fixture
def bindir(tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    w = d / "llama-server"
    w.write_text(f'#!/bin/sh\nexec /usr/bin/python3 -I {FAKE} "$@"\n')
    w.chmod(0o755)
    return d


@pytest.fixture
def store(tmp_path):
    s = ModelStore(tmp_path / "models", tmp_path / "data" / "model-hashes.json")
    s.dir.mkdir()
    return s


@pytest.fixture
def srv(store, tmp_path, stand_in_bwrap):
    root = tmp_path / "rt"
    root.mkdir(mode=0o700)
    s = LlamaServer(store, root=root, log=tmp_path / "forest.log")
    yield s
    s.stop()


def model_and_voice(store):
    (store.dir / "my.gguf").write_bytes(b"normal model")
    store.record("my.gguf", hashlib.sha256(b"normal model").hexdigest())
    path = store.dir / "my-voice.mmproj"
    path.write_bytes(b"voice part")
    voice = ModelFile(path.name, path, None, hashlib.sha256(b"voice part").hexdigest(), 10)
    return store.get("my.gguf"), voice


def opts(bindir):
    return LaunchOptions(server=str(bindir / "llama-server"), gpu=False, extra_ro=(TESTS, bindir))


def test_transcribe_through_the_sandbox(srv, store, bindir, tmp_path):
    m, voice = model_and_voice(store)
    srv.start(m, opts(bindir), voice=voice)
    assert srv.wait_ready(20) is State.READY and srv.voice
    assert client.audio_input(srv.socket_path, srv.key)
    pcm = tone(35, quiet_at=(28.0,))
    t = dictation.LlamaTranscriber(srv.socket_path, srv.key)
    assert t.transcribe(memoryview(pcm)) == "你好世界你好世界"
    tail = "\n".join(srv.tail())
    assert "voice part 10 bytes" in tail
    heard = [l for l in srv.tail() if l.startswith("audio ")]
    assert [l.split()[2] for l in heard] == ["sound", "sound", "silent"]
    assert int(heard[-1].split()[1]) == max(int(l.split()[1]) for l in heard[:2])
    log = (tmp_path / "forest.log").read_text()
    assert "voice=yes" in log and "你好" not in log and "audio" not in log


def test_model_without_voice_cannot_hear(srv, store, bindir):
    m, _ = model_and_voice(store)
    srv.start(m, opts(bindir))
    assert srv.wait_ready(20) is State.READY and not srv.voice
    assert not client.audio_input(srv.socket_path, srv.key)
    wav = bytearray(dictation.wav_header(3200)) + tone(0.1)
    with pytest.raises(client.ClientError):
        client.transcribe(srv.socket_path, srv.key, wav, dictation.PROMPT)


def test_voice_part_must_be_verified(srv, store, bindir):
    m, voice = model_and_voice(store)
    with pytest.raises(ServerError):
        srv.start(m, opts(bindir), verify=False, voice=voice)
    voice.path.write_bytes(b"voice parT")
    with pytest.raises(Exception):
        srv.start(m, opts(bindir), voice=voice)
    assert srv.proc is None


def test_no_audio_code_writes_files():
    """The recording never meets a file API: the modules that hold it use
    no open(), tempfile, wave or os.write."""
    for name in ("mic.py", "wipe.py", "llm/dictation.py"):
        text = (Path(mic.__file__).parent / name).read_text(encoding="utf-8")
        assert not re.search(r"(?<!def )(?<![.\w])open\(", text), name
        for bad in ("tempfile", "import wave", "os.write", "NamedTemporaryFile", "mmap"):
            assert bad not in text, (name, bad)
