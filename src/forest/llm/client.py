"""HTTP client for llama-server over its Unix socket.

Only the standard library: ``http.client`` with an AF_UNIX socket.  There is
no TCP code here; the server never listens on a port (spec 4.1).
"""

from __future__ import annotations

import binascii
import http.client
import json
import socket
from typing import Callable, Iterator
from ..i18n import tr
from ..wipe import wipe


NO_THINKING = {"enable_thinking": False}


class ClientError(RuntimeError):
    pass


class AuthError(ClientError):
    pass


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float | None = 10):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            s.settimeout(self.timeout)
        try:
            s.connect(self._socket_path)
        except OSError:
            s.close()
            raise
        self.sock = s


def health(socket_path: str, timeout: float = 2) -> int | None:
    """HTTP status of /health (200 ready, 503 loading), or None if unreachable."""
    conn = UnixHTTPConnection(socket_path, timeout)
    try:
        conn.request("GET", "/health")
        r = conn.getresponse()
        r.read()
        return r.status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def stream_chat(socket_path: str, key: str, messages: list[dict],
                should_stop: Callable[[], bool] = lambda: False,
                max_tokens: int | None = None, temperature: float | None = None,
                timeout: float = 120, no_thinking: bool = False, json_object: bool = False,
                cache_prompt: bool | None = None) -> Iterator[str]:
    """Yield text pieces of the answer as they arrive.

    Stopping (``should_stop`` returning True, or the caller abandoning the
    generator) closes the connection, which makes llama-server stop
    generating straight away.
    """
    body: dict = {"messages": messages, "stream": True}
    if cache_prompt is not None:
        body["cache_prompt"] = cache_prompt
    if json_object:
        body["response_format"] = {"type": "json_object"}
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if temperature is not None:
        body["temperature"] = temperature
    if no_thinking:
        body["chat_template_kwargs"] = NO_THINKING
    data = json.dumps(body).encode("utf-8")
    conn = UnixHTTPConnection(socket_path, timeout)
    try:
        conn.request("POST", "/v1/chat/completions", body=data, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        r = conn.getresponse()
        if r.status == 401:
            raise AuthError(tr("推理进程拒绝了密钥"))
        if r.status != 200:
            msg = _error_message(r.read())
            raise ClientError(tr("推理进程返回 {status}", status=r.status) + (tr("：{msg}", msg=msg) if msg else ""))
        # Ending without [DONE] means the server went away mid-answer.
        yield from _stream(r, should_stop)
    except (OSError, http.client.HTTPException) as e:
        raise ClientError(tr("和推理进程的连接断了（{error}）", error=type(e).__name__)) from None
    finally:
        conn.close()


def audio_input(socket_path: str, key: str, timeout: float = 5) -> bool:
    """Does the running llama-server take audio (its /props modalities)?"""
    conn = UnixHTTPConnection(socket_path, timeout)
    try:
        conn.request("GET", "/props", headers={"Authorization": f"Bearer {key}"})
        r = conn.getresponse()
        raw = r.read()
        if r.status != 200:
            return False
        modalities = json.loads(raw).get("modalities") or {}
        return modalities.get("audio") is True
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return False
    finally:
        conn.close()


# How much audio is turned into base64 at a time (a multiple of 3 bytes).
_B64_STEP = 3 * 16 * 1024


def _base64_into(wav: memoryview) -> bytearray:
    """Base64 of ``wav`` in one bytearray made to size, which the caller can
    wipe.  Only small pieces ever exist as bytes objects."""
    out = bytearray(4 * ((len(wav) + 2) // 3))
    pos = 0
    for i in range(0, len(wav), _B64_STEP):
        piece = binascii.b2a_base64(wav[i:i + _B64_STEP], newline=False)
        out[pos:pos + len(piece)] = piece
        pos += len(piece)
    return out


def transcribe(socket_path: str, key: str, wav: bytearray, prompt: str,
               should_stop: Callable[[], bool] = lambda: False,
               max_tokens: int = 400, timeout: float = 300) -> str:
    """Send one WAV clip, held in memory only, and return what the model
    heard.  The clip goes in the request body as it is read from ``wav``; the
    base64 copy made for it is wiped before this returns.  Nothing of the
    clip is kept or logged."""
    head = (b'{"messages":[{"role":"user","content":[{"type":"input_audio","input_audio":'
            b'{"format":"wav","data":"')
    tail = ('"}},{"type":"text","text":' + json.dumps(prompt)
            + '}]}],"stream":true,"temperature":0,"max_tokens":' + str(int(max_tokens))
            + ',"chat_template_kwargs":{"enable_thinking":false}}').encode("utf-8")
    data = _base64_into(memoryview(wav))
    conn = UnixHTTPConnection(socket_path, timeout)
    pieces: list[str] = []
    try:
        conn.request("POST", "/v1/chat/completions", body=[head, memoryview(data), tail], headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}",
            "Content-Length": str(len(head) + len(data) + len(tail))})
        r = conn.getresponse()
        if r.status == 401:
            raise AuthError(tr("推理进程拒绝了密钥"))
        if r.status != 200:
            msg = _error_message(r.read())
            raise ClientError(tr("推理进程返回 {status}", status=r.status) + (tr("：{msg}", msg=msg) if msg else ""))
        pieces.extend(_stream(r, should_stop))
        return "".join(pieces)
    except (OSError, http.client.HTTPException) as e:
        raise ClientError(tr("和推理进程的连接断了（{error}）", error=type(e).__name__)) from None
    finally:
        conn.close()
        wipe(data)


def _stream(r, should_stop: Callable[[], bool]) -> Iterator[str]:
    """Text pieces of a streamed answer; stops quietly when asked to."""
    while True:
        if should_stop():
            return
        line = r.readline()
        if not line:
            raise ClientError(tr("推理进程中途断开了，回答不完整"))
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            return
        try:
            chunk = json.loads(payload)
        except ValueError:
            continue
        if "error" in chunk:
            raise ClientError(_error_message(payload) or tr("推理出错"))
        for choice in chunk.get("choices") or ():
            piece = (choice.get("delta") or {}).get("content")
            if piece:
                yield piece


def _post_json(socket_path: str, key: str, path: str, body: dict, timeout: float) -> dict:
    conn = UnixHTTPConnection(socket_path, timeout)
    try:
        conn.request("POST", path, body=json.dumps(body).encode("utf-8"), headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        r = conn.getresponse()
        raw = r.read()
        if r.status == 401:
            raise AuthError(tr("推理进程拒绝了密钥"))
        if r.status != 200:
            raise ClientError(tr("推理进程返回 {status}", status=r.status))
        try:
            out = json.loads(raw)
        except ValueError:
            raise ClientError(tr("推理进程的回复看不懂")) from None
        if not isinstance(out, dict):
            raise ClientError(tr("推理进程的回复看不懂"))
        return out
    except (OSError, http.client.HTTPException) as e:
        raise ClientError(tr("和推理进程的连接断了（{error}）", error=type(e).__name__)) from None
    finally:
        conn.close()


def prompt_tokens(socket_path: str, key: str, messages: list[dict],
                  no_thinking: bool = False, timeout: float = 30) -> int:
    """Exact prompt length in tokens, using the model's own chat template
    (/apply-template) and tokenizer (/tokenize)."""
    body: dict = {"messages": messages}
    if no_thinking:
        body["chat_template_kwargs"] = NO_THINKING
    prompt = _post_json(socket_path, key, "/apply-template", body, timeout).get("prompt")
    if not isinstance(prompt, str):
        raise ClientError(tr("推理进程没有给出套好模板的提示词"))
    toks = _post_json(socket_path, key, "/tokenize", {"content": prompt, "add_special": True},
                      timeout).get("tokens")
    if not isinstance(toks, list):
        raise ClientError(tr("推理进程没有给出分词结果"))
    return len(toks)


def _error_message(raw: bytes) -> str:
    """Pull a short message out of an error body.  Only the server's own
    message is kept; it never contains the prompt."""
    try:
        err = json.loads(raw).get("error")
    except (ValueError, AttributeError):
        return ""
    if isinstance(err, dict):
        return str(err.get("message", ""))[:200]
    return str(err)[:200] if err else ""
