"""Microphone input for 速记, kept in memory only.

The sound is read from PulseAudio (or PipeWire's PulseAudio service) through
libpulse, straight into one bytearray that is made at full size before
recording starts, so it is never copied while it grows.  It is never written
to a file, a pipe or the log.  ``Recording.wipe()`` overwrites it with zeros;
the 速记 page calls it as soon as the text is back, and on cancel, lock,
library switch and close.

The desktop shows its own "microphone in use" indicator while the stream is
open.  The stream is open only between 听写 and 完成 or 取消.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading
from time import monotonic
from typing import Callable

from .i18n import tr
from .wipe import wipe

RATE = 16000
WIDTH = 2
MAX_SECONDS = 120
CHUNK = RATE * WIDTH // 10           # 100 ms per read
PA_SAMPLE_S16LE = 3
PA_CONTEXT_READY = 4
PA_STREAM_READY = 2


class MicError(RuntimeError):
    pass


class _SampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class _BufferAttr(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in
                ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


def _bind(lib):
    """Subset of libpulse's asynchronous API, using opaque handles."""
    ptr, string, integer = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
    ref = ctypes.POINTER

    def bind(name, result, *args):
        fn = getattr(lib, "pa_" + name)
        fn.restype = result
        fn.argtypes = args

    bind("mainloop_new", ptr)
    bind("mainloop_get_api", ptr, ptr)
    bind("mainloop_iterate", integer, ptr, integer, ref(integer))
    bind("mainloop_free", None, ptr)
    bind("context_new", ptr, ptr, string)
    bind("context_connect", integer, ptr, string, integer, ptr)
    bind("context_get_state", integer, ptr)
    bind("context_disconnect", None, ptr)
    bind("context_unref", None, ptr)
    bind("stream_new", ptr, ptr, string, ref(_SampleSpec), ptr)
    bind("stream_connect_record", integer, ptr, string, ref(_BufferAttr), integer)
    bind("stream_get_state", integer, ptr)
    bind("stream_peek", integer, ptr, ref(ptr), ref(ctypes.c_size_t))
    bind("stream_drop", integer, ptr)
    bind("stream_disconnect", integer, ptr)
    bind("stream_unref", None, ptr)


class PulseSource:
    """One stream. Only the reader touches libpulse after open returns."""

    def __init__(self, lib=None, *, stop=None):
        if lib is None:
            try:
                lib = ctypes.CDLL("libpulse.so.0")
            except OSError:
                raise MicError(tr("找不到 PulseAudio（libpulse），用不了麦克风。")) from None
        _bind(lib)
        self.lib = lib
        self.stop = stop if stop is not None else threading.Event()
        self.loop = self.context = self.stream = None
        self.data = ctypes.c_void_p()
        self.size = ctypes.c_size_t()
        self.offset = 0

    def _connect(self, status, get_state, handle, ready, deadline):
        while status >= 0 and monotonic() < deadline:
            state = get_state(handle)
            if state == ready:
                return
            if state > ready or self.stop.is_set():  # failed or terminated
                break
            status = self.lib.pa_mainloop_iterate(self.loop, 0, None)
            if status == 0:
                self.stop.wait(0.01)
        raise MicError(tr("打不开麦克风。请检查系统的声音设置里有没有可用的输入设备。"))

    def open(self) -> None:
        lib = self.lib
        deadline = monotonic() + 5
        spec = _SampleSpec(PA_SAMPLE_S16LE, RATE, 1)
        none = 0xFFFFFFFF
        attr = _BufferAttr(none, none, none, none, CHUNK)
        try:
            self.loop = lib.pa_mainloop_new()
            if self.loop:
                self.context = lib.pa_context_new(lib.pa_mainloop_get_api(self.loop), b"Forest")
            if not self.context:
                raise MicError(tr("打不开麦克风。请检查系统的声音设置里有没有可用的输入设备。"))
            self._connect(lib.pa_context_connect(self.context, None, 0, None),
                          lib.pa_context_get_state, self.context, PA_CONTEXT_READY, deadline)
            self.stream = lib.pa_stream_new(self.context, b"Dictation", ctypes.byref(spec), None)
            if not self.stream:
                raise MicError(tr("打不开麦克风。请检查系统的声音设置里有没有可用的输入设备。"))
            self._connect(lib.pa_stream_connect_record(self.stream, None, ctypes.byref(attr), 0),
                          lib.pa_stream_get_state, self.stream, PA_STREAM_READY, deadline)
        except BaseException:
            self.close()
            raise

    def read_into(self, view) -> None:
        lib = self.lib
        written = 0
        while written < ctypes.sizeof(view) and not self.stop.is_set():
            if not self.size.value:
                # Never block in the native loop. Event.wait wakes on stop even
                # when a suspended device delivers neither audio nor errors.
                status = lib.pa_mainloop_iterate(self.loop, 0, None)
                if (status < 0 or lib.pa_stream_get_state(self.stream) != PA_STREAM_READY
                        or lib.pa_stream_peek(self.stream, ctypes.byref(self.data),
                                              ctypes.byref(self.size)) < 0):
                    raise MicError(tr("麦克风中途断开了。"))
                if not self.size.value:
                    if status == 0:
                        self.stop.wait(0.01)
                    continue
            # A borrowed fragment can cross chunk boundaries. A null pointer
            # with a nonzero length represents a hole (silence).
            count = min(self.size.value - self.offset, ctypes.sizeof(view) - written)
            dest = ctypes.addressof(view) + written
            if self.data.value:
                ctypes.memmove(dest, self.data.value + self.offset, count)
            else:
                ctypes.memset(dest, 0, count)
            written += count
            self.offset += count
            if self.offset == self.size.value:
                if lib.pa_stream_drop(self.stream) < 0:
                    raise MicError(tr("麦克风中途断开了。"))
                self.offset = self.size.value = 0

    def close(self) -> None:
        if self.stream:
            self.lib.pa_stream_disconnect(self.stream)
            self.lib.pa_stream_unref(self.stream)
            self.stream = None
        if self.context:
            self.lib.pa_context_disconnect(self.context)
            self.lib.pa_context_unref(self.context)
            self.context = None
        if self.loop:
            self.lib.pa_mainloop_free(self.loop)
            self.loop = None
        self.data.value = None
        self.offset = self.size.value = 0


class Recording:
    """Records on its own thread until stop(), cancel() or MAX_SECONDS."""

    def __init__(self, source=None, max_seconds: int = MAX_SECONDS,
                 on_end: Callable[[str], None] = lambda error: None):
        self._stop = source.stop if isinstance(source, PulseSource) else threading.Event()
        self.source = source if source is not None else PulseSource(stop=self._stop)
        self.buffer = bytearray(max_seconds * RATE * WIDTH)
        self.length = 0
        self.level = 0.0                  # 0..1, loudness of the last 100 ms
        self.error = ""
        self.full = False                 # stopped because MAX_SECONDS was reached
        self._on_end = on_end
        self._thread: threading.Thread | None = None

    @property
    def seconds(self) -> float:
        return self.length / (RATE * WIDTH)

    def start(self) -> None:
        self.source.open()                # raises MicError before any thread starts
        self._thread = threading.Thread(target=self._run, daemon=True)
        try:
            self._thread.start()
        except BaseException:
            self._thread = None
            self.source.close()
            raise

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                if self.length + CHUNK > len(self.buffer):
                    self.full = True
                    break
                view = (ctypes.c_char * CHUNK).from_buffer(self.buffer, self.length)
                try:
                    self.source.read_into(view)
                finally:
                    del view
                if self._stop.is_set():
                    break                 # cancelled while reading: keep nothing more
                samples = memoryview(self.buffer)[self.length:self.length + CHUNK].cast("h")
                try:
                    peak = max(abs(min(samples)), abs(max(samples)))
                finally:
                    samples.release()
                self.level = min(1.0, peak / 32768)
                self.length += CHUNK
        except MicError as e:
            self.error = str(e)
        except Exception:
            self.error = tr("麦克风中途断开了。")
        finally:
            try:
                self.source.close()
            finally:
                self._on_end(self.error)

    def stop(self, wait: bool = True) -> None:
        self._stop.set()
        if wait and self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(2)

    def audio(self) -> memoryview:
        """The recorded part, without copying.  Release it before wipe()."""
        return memoryview(self.buffer)[:self.length]

    def wipe(self) -> None:
        self.stop()
        wipe(self.buffer)
        self.length = 0
        self.level = 0.0

    def cancel(self) -> None:
        self.wipe()


def available() -> bool:
    """Is libpulse there at all (not whether a microphone is)?"""
    return bool(ctypes.util.find_library("pulse"))
