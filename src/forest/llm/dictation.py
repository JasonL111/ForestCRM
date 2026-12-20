"""Speech to text with the running model, for 速记.

The recording is 16 kHz mono 16-bit PCM held in one bytearray (forest.mic).
It is cut into clips of at most 30 seconds, the longest the Gemma models are
trained to hear, at the quietest moment near each limit, so a word is rarely
split.  Each clip goes to llama-server in memory as a WAV body; nothing is
written to disk.

When the last clip is done, forest sends the model one more clip of silence,
as long as the longest clip it heard.  The model keeps each request's
working state (the context cells, the audio encoder's buffers) until the next
request overwrites it; the silent clip, laid out exactly like the real
ones, overwrites the same places.  This is best effort: what the model
process freed is not zeroed, but it is not kept anywhere forest or the model
can read it again, and it is all gone when the model stops.

``Transcriber`` is the only thing the 速记 page uses, so a dedicated speech
model can take Gemma's place later without touching the page.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Protocol

from ..wipe import wipe
from . import client

RATE = 16000
WIDTH = 2                       # bytes per sample
BYTES_PER_SECOND = RATE * WIDTH
CLIP_SECONDS = 30
SEARCH_SECONDS = 5              # look this far back from each limit for a pause
FRAME = BYTES_PER_SECOND // 10  # 100 ms

# English, as Google suggests for Gemma's speech recognition; the reply keeps
# the language that was spoken.
PROMPT = ("Transcribe the following speech segment in its original language. "
          "Follow these specific instructions for formatting the answer:\n"
          "* Only output the transcription, with no newlines.\n"
          "* When transcribing numbers, write the digits, i.e. write 1.7 and not "
          "one point seven, and write 3 instead of three.\n"
          "* Write Chinese in Simplified Chinese characters.")


class Transcriber(Protocol):
    def transcribe(self, pcm: memoryview, should_stop: Callable[[], bool]) -> str: ...


def wav_header(n: int) -> bytes:
    """A 44-byte WAV header for ``n`` bytes of 16 kHz mono 16-bit PCM."""
    def le(v: int, size: int) -> bytes:
        return v.to_bytes(size, "little")
    return (b"RIFF" + le(36 + n, 4) + b"WAVEfmt " + le(16, 4) + le(1, 2) + le(1, 2)
            + le(RATE, 4) + le(BYTES_PER_SECOND, 4) + le(WIDTH, 2) + le(16, 2)
            + b"data" + le(n, 4))


def _energy(pcm: memoryview, start: int, end: int) -> int:
    samples = pcm[start:end].cast("h")
    try:
        return sum(abs(s) for s in samples)
    finally:
        samples.release()


def clips(pcm: memoryview, clip_seconds: int = CLIP_SECONDS,
          search_seconds: int = SEARCH_SECONDS) -> list[tuple[int, int]]:
    """(start, end) byte offsets of clips no longer than ``clip_seconds``,
    each cut at the quietest 100 ms in the last ``search_seconds``."""
    total = len(pcm) - len(pcm) % WIDTH
    limit = clip_seconds * BYTES_PER_SECOND
    out = []
    start = 0
    while total - start > limit:
        hard = start + limit
        lo = max(start + FRAME, hard - search_seconds * BYTES_PER_SECOND)
        best, cut = None, hard
        for pos in range(lo, hard - FRAME + 1, FRAME):
            e = _energy(pcm, pos, pos + FRAME)
            if best is None or e < best:
                best, cut = e, pos + FRAME // 2
        cut -= cut % WIDTH
        out.append((start, cut))
        start = cut
    if total > start:
        out.append((start, total))
    return out


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text: str) -> str:
    """One line of plain text: no control characters, no doubled spaces."""
    text = unicodedata.normalize("NFC", _CONTROL.sub(" ", text))
    return " ".join(text.split())


def _wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def join(parts: list[str]) -> str:
    """Join clips: nothing between Chinese, a space between words."""
    out = ""
    for p in filter(None, parts):
        if out and not (_wide(out[-1]) or _wide(p[0])):
            out += " "
        out += p
    return out


class LlamaTranscriber:
    """Speech to text with the model llama-server is running now."""

    def __init__(self, socket_path: str, key: str, send=None):
        self.socket_path = socket_path
        self.key = key
        self._send = send or client.transcribe

    def _clip(self, pcm: memoryview | None, n: int, should_stop, max_tokens: int) -> str:
        wav = bytearray(44 + n)
        try:
            wav[:44] = wav_header(n)
            if pcm is not None:
                wav[44:] = pcm
            return self._send(self.socket_path, self.key, wav, PROMPT,
                              should_stop=should_stop, max_tokens=max_tokens)
        finally:
            wipe(wav)

    def transcribe(self, pcm: memoryview, should_stop: Callable[[], bool] = lambda: False) -> str:
        texts = []
        longest = 0
        try:
            for start, end in clips(pcm):
                if should_stop():
                    break
                longest = max(longest, end - start)
                texts.append(clean(self._clip(pcm[start:end], end - start, should_stop, 400)))
        finally:
            if longest:
                self.overwrite(longest)
        return join(texts)

    def overwrite(self, n: int) -> None:
        """Send ``n`` bytes of silence the same way, so that what the model
        last heard is replaced by silence.  Never raises: a model that went
        away kept nothing."""
        try:
            self._clip(None, n, lambda: False, 1)
        except client.ClientError:
            pass
