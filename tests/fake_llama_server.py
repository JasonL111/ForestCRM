"""A stand-in for llama-server used by the tests.

It understands the same options forest passes, serves /health and a
streaming /v1/chat/completions on the Unix socket, and checks the bearer
key.  Because forest clears the environment, its behaviour is chosen by the
content of the "model" file:

    crash-on-load   prints an out-of-memory line and exits 1
    segv-on-load    prints llama.cpp-style loading lines, then dies of SIGSEGV
                    (on a GPU; with --device none it runs normally)
    slow-load       answers /health with 503 for one second first
    answers\n<json> normal, and answers with the first [keyword, text] pair
                    of the JSON list whose keyword is in the last message
                    (used for screenshots)
    anything else   normal
A chat whose last message is "CRASH" makes it kill itself with SIGSEGV.
A question that mentions 生日 gets 笔记里没有; one containing ECHO-NOTES gets
back the file names of the notes it was sent.  /apply-template joins the
messages, and /tokenize counts one token per two characters, or 100000 when
the text contains HUGE-PROMPT.

With --mmproj it reads the voice part, says so, and reports
modalities.audio in /props.  A message with input_audio gets back
你好世界 when the WAV holds any sound; silence (forest's overwrite) gets
nothing, and both are printed as "audio <bytes> silent|sound".
"""

import base64

import json
import re
import os
import signal
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler

PIECES = ["这", "是", "一", "个", "测", "试", "回", "答", "。"] * 3


def opt(args, name):
    return args[args.index(name) + 1] if name in args else None


def main():
    args = sys.argv[1:]
    if args == ["--list-devices"]:
        print("Available devices:")
        print("  ROCm0: Fake GPU (8192 MiB, 8000 MiB free)")
        try:
            # Stands in for a driver that Landlock blinds: bwrap's /run can be
            # listed, but not under forest's Landlock rules.
            if os.path.isdir("/run/app") and os.listdir("/run") is not None:
                print("  Vulkan1: Fake GPU that Landlock hides (8192 MiB, 8000 MiB free)")
        except PermissionError:
            pass
        return 0
    print("fake llama-server " + " ".join(a for a in args), flush=True)
    model, sock, keyfile = opt(args, "-m"), opt(args, "--host"), opt(args, "--api-key-file")
    with open(model, "rb") as f:
        whole = f.read(1 << 20)
    kind = whole[:32]
    scripted = json.loads(whole[8:].decode()) if kind.startswith(b"answers\n") else []
    with open(keyfile) as f:
        key = f.read().strip()
    print(f"key length {len(key)}", flush=True)
    voice = opt(args, "--mmproj")
    if voice:
        with open(voice, "rb") as f:
            print(f"voice part {len(f.read())} bytes", flush=True)
    if kind.startswith(b"crash-on-load"):
        print("ggml_backend_cuda_buffer_type_alloc_buffer: allocating 9000 MiB failed: out of memory", flush=True)
        return 1
    if kind.startswith(b"segv-on-load") and opt(args, "--device") != "none":
        print("0.00.047.326 I srv    load_model: loading model '/models/model.gguf'", flush=True)
        print("0.00.061.473 E ggml_cuda_init: failed to initialize ROCm: invalid device ordinal", flush=True)
        print("0.00.065.861 I load_tensors: offloading 48 repeating layers to GPU", flush=True)
        os.kill(os.getpid(), signal.SIGSEGV)
    ready_at = time.monotonic() + (1.0 if kind.startswith(b"slow-load") else 0.0)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def address_string(self):
            return "unix"

        def _send(self, code, body=b"", ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/props":
                self._send(200, json.dumps({"modalities": {"vision": False, "audio": bool(voice)}}).encode())
            elif self.path == "/health":
                if time.monotonic() < ready_at:
                    self._send(503, b'{"error":{"message":"Loading model"}}')
                else:
                    self._send(200, b'{"status":"ok"}')
            else:
                self._send(404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.headers.get("Authorization") != f"Bearer {key}":
                self._send(401, b'{"error":{"message":"Invalid API Key"}}')
                return
            if self.path == "/apply-template":
                text = "".join(f"<{m.get('role')}>{m.get('content')}" for m in body.get("messages", []))
                self._send(200, json.dumps({"prompt": text}, ensure_ascii=False).encode())
                return
            if self.path == "/tokenize":
                content = body.get("content", "")
                n = 100000 if "HUGE-PROMPT" in content else (len(content) + 1) // 2
                self._send(200, json.dumps({"tokens": list(range(n))}).encode())
                return
            msgs = body.get("messages", [])
            last = msgs[-1].get("content", "") if msgs else ""
            pieces = PIECES
            if isinstance(last, list):
                audio = next((p["input_audio"] for p in last if p.get("type") == "input_audio"), None)
                if audio is None or not voice:
                    self._send(400, b'{"error":{"message":"audio input is not supported"}}')
                    return
                pcm = base64.b64decode(audio["data"])[44:]
                silent = not any(pcm)
                print(f"audio {len(pcm)} {'silent' if silent else 'sound'}", flush=True)
                pieces = [] if silent else ["你好", "世界"]
                last = ""
            hit = next((text for k, text in scripted if k in last), None)
            if hit is not None:
                pieces = [hit[i:i + 2] for i in range(0, len(hit), 2)]
            elif "ECHO-NOTES" in last:
                pieces = [" ".join(re.findall(r'<笔记 文件="([^"]+)">', last)) or "none"]
            elif "生日" in last:
                pieces = ["笔记", "里", "没有", "。"]
            if msgs and msgs[-1].get("content") == "CRASH":
                os.kill(os.getpid(), signal.SIGSEGV)
                time.sleep(10)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            def chunk(data):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.flush()

            try:
                for p in pieces[: body.get("max_tokens") or len(pieces)]:
                    d = {"choices": [{"delta": {"content": p}}]}
                    chunk(b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n\n")
                    time.sleep(0.03)
                chunk(b"data: [DONE]\n\n")
                chunk(b"")
            except (BrokenPipeError, ConnectionResetError):
                print("client went away, generation stopped", flush=True)
            self.close_connection = True

    class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    srv = S(sock, H)
    signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(SystemExit(0)))
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
