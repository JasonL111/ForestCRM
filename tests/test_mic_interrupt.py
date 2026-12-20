"""Exercise libpulse state handling without connecting to a real device."""
import ctypes
from threading import Event
from unittest.mock import Mock

import pytest

from forest import mic


def pulse(monkeypatch):
    lib = Mock()
    lib.pa_context_connect.return_value = lib.pa_stream_connect_record.return_value = 0
    lib.pa_context_get_state.return_value = mic.PA_CONTEXT_READY
    lib.pa_stream_get_state.return_value = mic.PA_STREAM_READY
    lib.pa_mainloop_iterate.return_value = lib.pa_stream_drop.return_value = 0
    monkeypatch.setattr(mic.ctypes, "CDLL", lambda _: lib)
    return lib


def test_stop_without_a_single_audio_fragment(monkeypatch):
    lib = pulse(monkeypatch)
    waiting = Event()

    def empty(stream, data, length):
        waiting.set()
        return 0

    lib.pa_stream_peek.side_effect = empty
    ended = []
    rec = mic.Recording(max_seconds=1, on_end=ended.append)
    rec.start()
    try:
        assert waiting.wait(2)
        rec.stop(wait=False)
        rec._thread.join(0.5)
        assert ended == [""] and not rec.length
        lib.pa_stream_disconnect.assert_called_once()
        lib.pa_context_disconnect.assert_called_once()
        lib.pa_mainloop_free.assert_called_once()
        assert all(call.args[1] == 0 for call in lib.pa_mainloop_iterate.call_args_list)
    finally:
        rec.wipe()


def test_fragment_crossing_chunks_and_silence(monkeypatch):
    lib = pulse(monkeypatch)
    samples = ctypes.create_string_buffer(b"abcdef")
    fragments = iter([(ctypes.addressof(samples), 6), (None, 2)])

    def peek(stream, data, length):
        address, size = next(fragments)
        ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0] = address
        ctypes.cast(length, ctypes.POINTER(ctypes.c_size_t))[0] = size
        return 0

    lib.pa_stream_peek.side_effect = peek
    src = mic.PulseSource()
    src.open()
    try:
        chunk = (ctypes.c_char * 4)()
        src.read_into(chunk)
        assert bytes(chunk) == b"abcd" and not lib.pa_stream_drop.called
        src.read_into(chunk)
        assert bytes(chunk) == b"ef\0\0" and lib.pa_stream_drop.call_count == 2
    finally:
        src.close()


def test_failed_stream_setup_releases_context(monkeypatch):
    lib = pulse(monkeypatch)
    lib.pa_stream_connect_record.return_value = -1
    with pytest.raises(mic.MicError):
        mic.Recording().start()
    lib.pa_stream_unref.assert_called_once()
    lib.pa_context_unref.assert_called_once()
    lib.pa_mainloop_free.assert_called_once()
