"""Stage 4: llama-server command line, sandbox, lifecycle, models, download.

The lifecycle tests run tests/fake_llama_server.py in place of llama-server.
The sandbox tests need a working bwrap and are skipped without one.
"""

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from forest import safelog
from forest.llm import argv as A
from forest.llm import client, download, landlock, sandbox
from forest.llm.models import HashMismatch, ModelStore, UnknownModel
from forest.llm.presets import PRESETS, Preset
from forest.llm.server import (LaunchOptions, LlamaServer, ServerError, State, parse_devices,
                               prepare_socket_dir)

TESTS = Path(__file__).resolve().parent
FAKE = TESTS / "fake_llama_server.py"
ANSWER = "这是一个测试回答。" * 3


# ------------------------------------------------------------------ fixtures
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


def add_model(store, name, content=b"normal model"):
    (store.dir / name).write_bytes(content)
    store.record(name, hashlib.sha256(content).hexdigest())
    return store.get(name)


@pytest.fixture
def srv(store, tmp_path, stand_in_bwrap):
    root = tmp_path / "rt"
    root.mkdir(mode=0o700)
    s = LlamaServer(store, root=root, log=tmp_path / "forest.log")
    yield s
    s.stop()


def opts(bindir, **kw):
    kw.setdefault("extra_ro", (TESTS, bindir))
    kw.setdefault("gpu", False)
    return LaunchOptions(server=str(bindir / "llama-server"), **kw)


# --------------------------------------------------------------- command line
def cfg(**kw):
    base = dict(model="/models/model.gguf", ctx=8192, socket="/run/app/llama.sock",
                key_file="/run/secrets/api-key", device="ROCm0")
    base.update(kw)
    return A.ServerConfig(**base)


def test_argv_is_fixed():
    assert A.build(cfg()) == [
        "-m", "/models/model.gguf", "--no-mmproj", "-c", "8192",
        "--host", "/run/app/llama.sock", "--api-key-file", "/run/secrets/api-key",
        "--device", "ROCm0", "--no-webui", "-rea", "off",
        "-np", "1", "--no-slots", "--cache-ram", "0"]
    assert A.build(cfg(kv_q8=True))[-4:] == ["-ctk", "q8_0", "-ctv", "q8_0"]


@pytest.mark.parametrize("flag", A.FORBIDDEN)
def test_forbidden_flags_rejected(flag):
    args = A.build(cfg())
    with pytest.raises(A.ArgvError):
        A.check(args + [flag, "x"])
    with pytest.raises(A.ArgvError):
        A.check(args + [flag])


@pytest.mark.parametrize("kw", [dict(device="CUDA0"), dict(device=""), dict(ctx=100),
                                dict(ctx=10**7), dict(socket="127.0.0.1"),
                                dict(socket="relative.sock"), dict(key_file="key")])
def test_bad_values_rejected(kw):
    with pytest.raises(A.ArgvError):
        A.build(cfg(**kw))


def test_check_rejects_duplicates_and_missing():
    args = A.build(cfg())
    with pytest.raises(A.ArgvError):
        A.check(args + ["-c", "4096"])
    for required in ("-m", "--host", "--api-key-file", "--device"):
        i = args.index(required)
        with pytest.raises(A.ArgvError):
            A.check(args[:i] + args[i + 2:])
    assert A.check(A.LIST_DEVICES) is None


# ------------------------------------------------------------------- sandbox
def test_bwrap_argv_contents(tmp_path):
    model = tmp_path / "m.gguf"
    a = sandbox.bwrap_argv("/usr/bin/bwrap", "/usr/bin/llama-server", model, tmp_path / "run", 7,
                           A.build(cfg()))
    for must in ("--unshare-all", "--unshare-net", "--unshare-user", "--disable-userns",
                 "--die-with-parent", "--new-session", "--clearenv"):
        assert must in a
    i = a.index("--cap-drop")
    assert a[i + 1] == "ALL"
    assert a[a.index(str(model)) - 1] == "--ro-bind" and a[a.index(str(model)) + 1] == sandbox.MODEL_IN
    assert a[a.index("--ro-bind-data") - 2:a.index("--ro-bind-data") + 3] == [
        "--perms", "0400", "--ro-bind-data", "7", sandbox.KEY_IN]
    assert not {"/dev/dri", "/sys/devices", "/sys/class", "/sys/bus", "/sys/dev"}.intersection(a)
    sep = a.index("--")
    assert a[sep + 2:sep + 6] == ["-I", "-B", "-S", "-c"]
    assert a[sep + 6] == Path(sandbox.__file__).with_name("landlock.py").read_text(encoding="utf-8")
    cmd = a.index("--", sep + 1)
    assert a[cmd + 1] == "/usr/bin/llama-server" and a[cmd + 2:] == A.build(cfg())
    home = str(Path.home())
    bound = [a[i + 1] for i, x in enumerate(a[:sep]) if x in ("--bind", "--ro-bind", "--dev-bind",
                                                               "--ro-bind-try", "--dev-bind-try")]
    assert all(not b.startswith(home) or b.startswith(str(tmp_path)) for b in bound)
    assert "/" not in bound and "/home" not in bound and "/etc" not in bound
    no_gpu = sandbox.bwrap_argv("/usr/bin/bwrap", "/usr/bin/llama-server", model, tmp_path, None, [],
                                gpu=False)
    assert "/dev/dri" not in no_gpu and "/sys/class" not in no_gpu and "--ro-bind-data" not in no_gpu


def test_landlock_helper_in_home_checkout_is_not_mounted(tmp_path, monkeypatch):
    home = tmp_path / "home"
    source = home / "Forest" / "src" / "forest" / "llm"
    source.mkdir(parents=True)
    helper = Path(sandbox.__file__).with_name("landlock.py").read_text(encoding="utf-8")
    (source / "landlock.py").write_text(helper, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox, "__file__", str(source / "sandbox.py"))
    a = sandbox.bwrap_argv("/usr/bin/bwrap", "/usr/bin/llama-server", tmp_path / "model",
                           tmp_path / "run", None, [], gpu=False)
    sep = a.index("--")
    assert not any(str(home) in arg for arg in a[:sep])
    assert a[sep + 5:sep + 7] == ["-c", helper]


def test_bwrap_refuses_server_outside_usr(tmp_path):
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv("/usr/bin/bwrap", "/home/x/llama-server", tmp_path / "m", tmp_path, None, [])
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv("/usr/bin/bwrap", "llama-server", tmp_path / "m", tmp_path, None, [])


def test_parse_devices():
    text = "ggml_vulkan: Found 1 Vulkan devices:\nAvailable devices:\n  ROCm0: AMD Radeon (8176 MiB, 8000 MiB free)\n  Vulkan0: AMD Radeon RX\n"
    assert parse_devices(text) == ["ROCm0", "Vulkan0"]


# ------------------------------------------------------------ socket directory
def test_socket_dir_is_private(tmp_path):
    root = tmp_path / "forest"
    run = prepare_socket_dir(root)
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(run).st_mode) == 0o700
    os.chmod(run, 0o755)
    prepare_socket_dir(root)
    assert stat.S_IMODE(os.stat(run).st_mode) == 0o700


def test_socket_dir_refuses_symlink_and_stray_file(tmp_path):
    root = tmp_path / "forest"
    root.mkdir(mode=0o700)
    (tmp_path / "elsewhere").mkdir()
    (root / "run").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ServerError):
        prepare_socket_dir(root)
    (root / "run").unlink()
    (root / "run").mkdir(mode=0o700)
    (root / "run" / "llama.sock").write_text("not a socket")
    with pytest.raises(ServerError):
        prepare_socket_dir(root)


def test_stale_socket_removed(tmp_path):
    import socket
    root = tmp_path / "forest"
    run = prepare_socket_dir(root)
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(run / "llama.sock"))
    s.close()
    prepare_socket_dir(root)
    assert not (run / "llama.sock").exists()


# ----------------------------------------------------------------- lifecycle
def test_start_stream_stop(srv, store, bindir, tmp_path):
    m = add_model(store, "my.gguf")
    srv.start(m, opts(bindir))
    assert srv.wait_ready(20) is State.READY
    sock = srv.socket_path
    assert stat.S_ISSOCK(os.stat(sock).st_mode)
    assert "".join(client.stream_chat(sock, srv.key, [{"role": "user", "content": "你好"}])) == ANSWER
    with pytest.raises(client.AuthError):
        list(client.stream_chat(sock, "wrong", [{"role": "user", "content": "你好"}]))
    tail = "\n".join(srv.tail())
    assert "key length 43" in tail and srv.key not in tail
    # the paths as llama-server sees them: inside the real sandbox, or mapped
    # back by the stand-in where bwrap can't run
    assert ("--host " + sock in tail or "--host /run/app/llama.sock" in tail)
    assert "--api-key-file " in tail
    srv.stop()
    assert srv.poll() is State.STOPPED and not os.path.exists(sock) and srv.key is None
    log = (tmp_path / "forest.log").read_text()
    assert "server_start" in log and "server_ready" in log and "server_stop" in log
    assert "my.gguf" not in log and "你好" not in log
    assert stat.S_IMODE(os.stat(tmp_path / "forest.log").st_mode) == 0o600


def test_new_key_each_start(srv, store, bindir):
    m = add_model(store, "my.gguf")
    srv.start(m, opts(bindir))
    srv.wait_ready(20)
    first = srv.key
    srv.stop()
    srv.start(m, opts(bindir))
    srv.wait_ready(20)
    assert srv.key and srv.key != first


def test_loading_then_ready(srv, store, bindir):
    m = add_model(store, "slow.gguf", b"slow-load")
    srv.start(m, opts(bindir))
    deadline = time.monotonic() + 0.8
    seen = set()
    while time.monotonic() < deadline:
        seen.add(srv.poll())
        time.sleep(0.05)
    assert State.LOADING in seen
    assert srv.wait_ready(20) is State.READY


def test_crash_on_load_reports_memory(srv, store, bindir):
    m = add_model(store, "big.gguf", b"crash-on-load")
    srv.start(m, opts(bindir))
    assert srv.wait_ready(20) is State.EXITED
    assert srv.returncode == 1
    assert "显存" in srv.exit_hint() and "省显存" in srv.exit_hint()
    srv.clear()
    assert srv.poll() is State.STOPPED and srv.tail() == []


def test_crash_while_answering(srv, store, bindir, tmp_path):
    m = add_model(store, "my.gguf")
    srv.start(m, opts(bindir))
    srv.wait_ready(20)
    with pytest.raises(client.ClientError):
        list(client.stream_chat(srv.socket_path, srv.key, [{"role": "user", "content": "CRASH"}]))
    for _ in range(50):
        if srv.poll() is State.EXITED:
            break
        time.sleep(0.05)
    assert srv.poll() is State.EXITED
    assert "SIGSEGV" in srv.exit_hint()
    log = (tmp_path / "forest.log").read_text()     # -11 directly, 139 through the real bwrap
    assert "server_exit code=-11" in log or "server_exit code=139" in log


def test_stop_mid_stream_closes_connection(srv, store, bindir):
    m = add_model(store, "my.gguf")
    srv.start(m, opts(bindir))
    srv.wait_ready(20)
    got = []
    for piece in client.stream_chat(srv.socket_path, srv.key, [{"role": "user", "content": "hi"}],
                                    should_stop=lambda: len(got) >= 3):
        got.append(piece)
    assert got == ["这", "是", "一"]
    for _ in range(40):
        if any("generation stopped" in l for l in srv.tail()):
            break
        time.sleep(0.05)
    assert any("generation stopped" in l for l in srv.tail())


def test_tampered_model_is_refused(srv, store, bindir):
    m = add_model(store, "my.gguf")
    (store.dir / "my.gguf").write_bytes(b"normal modeL")
    with pytest.raises(HashMismatch):
        srv.start(store.get("my.gguf"), opts(bindir))
    assert srv.proc is None


def test_untrusted_model_is_refused(srv, store, bindir):
    (store.dir / "new.gguf").write_bytes(b"x")
    with pytest.raises(UnknownModel):
        srv.start(store.get("new.gguf"), opts(bindir))
    assert srv.proc is None


def test_tail_is_bounded(srv):
    srv.proc = subprocess.Popen([sys.executable, "-c", "for i in range(500): print(i)"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    srv._drain(srv.proc)
    srv.proc.wait()
    assert len(srv.tail()) == 200 and srv.tail()[-1] == "499"


def test_runtime_dir_needs_xdg(monkeypatch, store):
    from forest.llm.server import runtime_dir
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    with pytest.raises(ServerError):
        runtime_dir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert runtime_dir() == Path("/run/user/1000/forest")


# --------------------------------------------------------------------- models
def test_model_list_and_trust(store):
    names = [m.name for m in store.list()]
    assert names[:3] == [p.filename for p in PRESETS]
    assert not any(m.present for m in store.list())
    (store.dir / "mine.gguf").write_bytes(b"abc")
    (store.dir / "notes.txt").write_bytes(b"abc")
    mine = store.list()[3]
    assert mine.name == "mine.gguf" and mine.present and mine.expected is None
    digest = hashlib.sha256(b"abc").hexdigest()
    store.record("mine.gguf", digest.upper())
    assert store.get("mine.gguf").expected == digest
    assert stat.S_IMODE(os.stat(store.hash_file).st_mode) == 0o600
    store.verify(store.get("mine.gguf"))
    store.forget("mine.gguf")
    assert store.get("mine.gguf").expected is None


def test_record_rejects_presets_and_bad_values(store):
    with pytest.raises(ValueError):
        store.record(PRESETS[0].filename, "0" * 64)
    for bad in ("abc", "g" * 64, "0" * 63):
        with pytest.raises(ValueError):
            store.record("mine.gguf", bad)
    with pytest.raises(ValueError):
        store.record("../x.gguf", "0" * 64)


def test_preset_with_wrong_size_fails_fast(store):
    p = PRESETS[0]
    (store.dir / p.filename).write_bytes(b"too small")
    with pytest.raises(HashMismatch):
        store.verify(store.get(p.filename))


def test_corrupt_hash_file_is_ignored(store):
    store.hash_file.parent.mkdir(parents=True)
    store.hash_file.write_text("{not json")
    assert store.recorded() == {}
    store.hash_file.write_text(json.dumps({"a.gguf": "nope", "b.gguf": "0" * 64}))
    assert store.recorded() == {"b.gguf": "0" * 64}


def test_symlinked_model_is_not_present(store, tmp_path):
    (tmp_path / "real.gguf").write_bytes(b"x")
    (store.dir / "link.gguf").symlink_to(tmp_path / "real.gguf")
    assert not store.get("link.gguf").present
    assert "link.gguf" not in [m.name for m in store.list()]


def test_delete_model(store, tmp_path):
    (store.dir / "mine.gguf").write_bytes(b"abc")
    (store.dir / "other.gguf").write_bytes(b"keep")
    store.record("mine.gguf", hashlib.sha256(b"abc").hexdigest())
    assert store.delete("mine.gguf") == 3
    assert not (store.dir / "mine.gguf").exists() and (store.dir / "other.gguf").exists()
    assert "mine.gguf" not in store.recorded()             # a new file with that name isn't trusted
    p = PRESETS[0]
    (store.dir / p.filename).write_bytes(b"preset")
    store.delete(p.filename)
    assert not store.get(p.filename).present


def test_delete_model_refuses_links_and_odd_names(store, tmp_path):
    outside = tmp_path / "outside.gguf"
    outside.write_bytes(b"x")
    (store.dir / "link.gguf").symlink_to(outside)
    with pytest.raises(UnknownModel):
        store.delete("link.gguf")
    assert outside.exists() and (store.dir / "link.gguf").is_symlink()
    (store.dir / "dir.gguf").mkdir()
    (store.dir / "notes.txt").write_bytes(b"x")
    for bad in ("dir.gguf", "notes.txt", "../outside.gguf", ".hidden.gguf", "", "a/b.gguf"):
        with pytest.raises(UnknownModel):
            store.delete(bad)
    assert outside.exists() and (store.dir / "dir.gguf").is_dir() and (store.dir / "notes.txt").exists()
    with pytest.raises(FileNotFoundError):
        store.delete("missing.gguf")


# ------------------------------------------------------------------- download
@pytest.mark.parametrize("url, ok", [
    ("https://huggingface.co/a/b/resolve/main/c.gguf", True),
    ("https://us.aws.cdn.hf.co/x", True),
    ("http://huggingface.co/a", False),
    ("https://huggingface.co.evil.net/a", False),
    ("https://evil.net/huggingface.co", False),
    ("https://user@huggingface.co/a", False),
    ("https://huggingface.co:8443/a", False),
])
def test_host_allowlist(url, ok):
    assert download.host_allowed(url) is ok


def test_presets_point_at_huggingface():
    for p in PRESETS:
        assert download.host_allowed(p.url) and len(p.sha256) == 64 and p.size > 10**9


def test_redirect_off_allowlist_stops():
    import urllib.request
    h = download._Redirects()
    req = urllib.request.Request("https://huggingface.co/a")
    with pytest.raises(download.DownloadError):
        h.redirect_request(req, None, 302, "Found", {}, "https://evil.net/file")


class FakeResp(io.BytesIO):
    def __init__(self, data, url="https://us.aws.cdn.hf.co/f", length=True):
        super().__init__(data)
        self._url = url
        self.headers = {"Content-Length": str(len(data))} if length else {}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeOpener:
    def __init__(self, resp):
        self.resp = resp

    def open(self, req, timeout):
        assert req.full_url.startswith("https://huggingface.co/")
        return self.resp


def small_preset(data):
    return Preset("t", "测试", "", "org/repo", "t.gguf", len(data), hashlib.sha256(data).hexdigest(), 512)


def test_download_ok(tmp_path):
    data = b"model bytes" * 1000
    seen = []
    out = download.download(small_preset(data), tmp_path, progress=lambda d, t: seen.append(d),
                            opener=FakeOpener(FakeResp(data)))
    assert out.read_bytes() == data and seen[-1] == len(data)
    assert not (tmp_path / "t.gguf.part").exists()
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600


@pytest.mark.parametrize("data, resp_data, url", [
    (b"abc", b"abd", "https://us.aws.cdn.hf.co/f"),       # wrong hash
    (b"abc", b"abcd", "https://us.aws.cdn.hf.co/f"),      # too big
    (b"abc", b"ab", "https://us.aws.cdn.hf.co/f"),        # too small
    (b"abc", b"abc", "https://evil.net/f"),               # ended up elsewhere
])
def test_download_rejects(tmp_path, data, resp_data, url):
    with pytest.raises(download.DownloadError):
        download.download(small_preset(data), tmp_path,
                          opener=FakeOpener(FakeResp(resp_data, url, length=False)))
    assert list(tmp_path.iterdir()) == []


def test_download_cancel(tmp_path):
    data = b"x" * (3 * download.CHUNK)
    with pytest.raises(download.DownloadError):
        download.download(small_preset(data), tmp_path, cancelled=lambda: True,
                          opener=FakeOpener(FakeResp(data)))
    assert list(tmp_path.iterdir()) == []


def test_download_without_content_length(tmp_path):
    # The CDN may send no Content-Length; progress still uses the pinned size.
    data = b"y" * (2 * download.CHUNK + 5)
    seen = []
    out = download.download(small_preset(data), tmp_path, progress=lambda d, t: seen.append((d, t)),
                            opener=FakeOpener(FakeResp(data, length=False)))
    assert out.read_bytes() == data
    assert [t for _, t in seen] == [len(data)] * 3 and seen[-1][0] == len(data)


def test_download_survives_broken_progress(tmp_path):
    data = b"z" * (2 * download.CHUNK)
    calls = []

    def bad(d, t):
        calls.append(d)
        raise OverflowError("display broke")
    out = download.download(small_preset(data), tmp_path, progress=bad,
                            opener=FakeOpener(FakeResp(data)))
    assert out.read_bytes() == data and len(calls) == 1


def test_download_unexpected_error_cleans_up(tmp_path):
    data = b"w" * (2 * download.CHUNK)

    class Boom(FakeResp):
        def read(self, n=-1):
            if self.tell():
                raise RuntimeError("boom")
            return super().read(n)
    with pytest.raises(RuntimeError):
        download.download(small_preset(data), tmp_path, opener=FakeOpener(Boom(data)))
    assert list(tmp_path.iterdir()) == []


# -------------------------------------------------------------------- logging
def test_safelog(tmp_path):
    p = tmp_path / "s" / "forest.log"
    safelog.event("server_exit", p, code=-11, backend="ROCm0")
    line = p.read_text()
    assert line.endswith("server_exit backend=ROCm0 code=-11\n")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    with pytest.raises(ValueError):
        safelog.event("anything", p)
    for bad in ("陈雨", "two words", "a\nb", "x" * 65):
        with pytest.raises(ValueError):
            safelog.event("server_exit", p, code=bad)


# --------------------------------------------------------- real bubblewrap
def _bwrap_works(tmp_path):
    bw = sandbox.bwrap_path()
    if not bw:
        return False
    try:
        r = subprocess.run([bw, "--unshare-all", "--unshare-user", "--disable-userns",
                            "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib64", "/lib64",
                            "--symlink", "usr/lib", "/lib", "--symlink", "usr/bin", "/bin",
                            "--", "/usr/bin/true"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


needs_bwrap = pytest.mark.skipif(not _bwrap_works(Path("/tmp")), reason="bwrap can't make a sandbox here")

PROBE = r'''
import json, os, socket, stat, sys
r = {}
r["filtered"] = any(line.split() == ["Seccomp:", "2"] for line in open("/proc/self/status"))
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("1.1.1.1", 53)); s.send(b"x")
    r["net"] = "open"
except OSError as e:
    r["net"] = "blocked"
r["ifaces"] = sorted(n for _, n in socket.if_nameindex())
r["notes"] = os.path.exists(sys.argv[1])
r["home"] = os.path.exists(sys.argv[2])
r["key_mode"] = oct(stat.S_IMODE(os.stat("/run/secrets/api-key").st_mode))
r["key_len"] = len(open("/run/secrets/api-key").read())
try:
    open("/models/model.gguf", "ab"); r["model_writable"] = True
except OSError:
    r["model_writable"] = False
r["env"] = sorted(os.environ)
r["uid"] = os.getuid()
print(json.dumps(r))
'''


@needs_bwrap
def test_sandbox_blocks_network_and_notes(tmp_path, lib_dir):
    probe = tmp_path / "tools" / "probe.py"
    probe.parent.mkdir()
    probe.write_text(PROBE)
    wrapper = tmp_path / "tools" / "probe"
    wrapper.write_text(f"#!/bin/sh\nexec /usr/bin/python3 -I {probe} \"$@\"\n")
    wrapper.chmod(0o755)
    model = tmp_path / "m.gguf"
    model.write_bytes(b"model")
    run = prepare_socket_dir(tmp_path / "rt")
    rfd, wfd = os.pipe()
    os.write(wfd, b"k" * 43)
    os.close(wfd)
    home = os.environ.get("HOME", "/root")
    from forest.llm.syscalls import policy
    with policy() as sec:
        a = sandbox.bwrap_argv(sandbox.bwrap_path(), str(wrapper), model, run, rfd,
                               [str(lib_dir), home], gpu=True, extra_ro=(probe.parent,),
                               policy_fd=sec, digest=hashlib.sha256(b"model").hexdigest())
        r = subprocess.run(a, capture_output=True, env={}, pass_fds=(rfd, sec), timeout=30)
    os.close(rfd)
    assert r.returncode == 0, r.stderr.decode()
    assert b"forest-landlock: " in r.stderr
    out = json.loads(r.stdout)
    assert out["filtered"]
    assert out["net"] == "blocked" and out["ifaces"] in ([], ["lo"])
    assert out["notes"] is False and out["home"] is False
    assert out["key_mode"] == "0o400" and out["key_len"] == 43
    assert out["model_writable"] is False
    # PWD (and with bash as sh, SHLVL) come from the sh wrapper
    assert set(out["env"]) - {"PWD", "SHLVL"} == {"HOME", "LANG", "PATH"}


GPU_PROBE = r'''
import json, os, subprocess
r = {}
def attempt(name, fn):
    try:
        fn(); r[name] = "ok"
    except OSError as e:
        r[name] = e.errno
attempt("list_dri", lambda: os.listdir("/dev/dri"))
attempt("open_node", lambda: open("/dev/dri/renderD128", "rb").close())
attempt("write_home", lambda: open("/tmp/home/cache", "w").write("x"))
attempt("mkdir_home", lambda: os.makedirs("/tmp/home/.cache/mesa"))
attempt("write_shm", lambda: open("/dev/shm/x", "w").write("x"))
def run_tmp():
    with open("/tmp/home/run.sh", "w") as f:
        f.write("#!/bin/sh\n")
    os.chmod("/tmp/home/run.sh", 0o755)
    subprocess.run(["/tmp/home/run.sh"], check=True)
attempt("exec_tmp", run_tmp)
attempt("write_run", lambda: open("/run/app/file", "w").write("x"))
print(json.dumps(r))
'''


@needs_bwrap
def test_gpu_drivers_can_find_the_render_node(tmp_path):
    """libdrm lists /dev/dri to find the GPU (Mesa's Vulkan driver and ROCm);
    Landlock used to deny that, so Vulkan0 vanished and ROCm crashed."""
    import errno
    probe = tmp_path / "tools" / "probe.py"
    probe.parent.mkdir()
    probe.write_text(GPU_PROBE)
    wrapper = tmp_path / "tools" / "probe"
    wrapper.write_text(f"#!/bin/sh\nexec /usr/bin/python3 -I {probe}\n")
    wrapper.chmod(0o755)
    model = tmp_path / "m.gguf"
    model.write_bytes(b"model")
    run = prepare_socket_dir(tmp_path / "rt")
    from forest.llm.syscalls import policy
    with policy() as sec:
        a = sandbox.bwrap_argv(sandbox.bwrap_path(), str(wrapper), model, run, None, [],
                               gpu=False, extra_ro=(probe.parent,), policy_fd=sec)
        # a stand-in render node: /dev/null under the name the driver looks for
        i = a.index("--tmpfs")
        a[i:i] = ["--dir", "/dev/dri", "--dev-bind", "/dev/null", "/dev/dri/renderD128"]
        r = subprocess.run(a, capture_output=True, env={}, pass_fds=(sec,), timeout=30)
    assert r.returncode == 0, r.stderr.decode()
    assert b"forest-landlock: active" in r.stderr
    out = json.loads(r.stdout)
    assert out["list_dri"] == "ok" and out["open_node"] == "ok"
    assert out["write_home"] == out["mkdir_home"] == out["write_shm"] == "ok"
    assert out["exec_tmp"] == errno.EACCES          # scratch files can't be run
    assert out["write_run"] == errno.EACCES          # the socket folder takes only the socket


@needs_bwrap
def test_fake_server_in_sandbox(store, bindir, tmp_path):
    m = add_model(store, "my.gguf")
    root = tmp_path / "rt"
    srv = LlamaServer(store, root=root, log=tmp_path / "forest.log")
    o = opts(bindir, gpu=True)
    assert srv.self_test(o, m).ok
    bad = srv.self_test(opts(bindir, gpu=True, backend="Vulkan0"), m)
    assert not bad.ok and "Vulkan0" in bad.reason and bad.devices == ["ROCm0"] and bad.missing
    assert "Landlock" not in bad.reason
    if landlock.abi_version():
        hidden = srv.self_test(opts(bindir, gpu=True, backend="Vulkan1"), m)
        assert not hidden.ok and hidden.missing and hidden.devices == ["ROCm0"]
        assert "Landlock" in hidden.reason and "Vulkan1" in hidden.reason
    cpu = srv.self_test(opts(bindir, gpu=False, backend="none"), m)
    assert cpu.ok
    with pytest.raises(sandbox.SandboxError):     # only --list-devices runs without Landlock
        sandbox.bwrap_argv("/usr/bin/bwrap", "/usr/bin/llama-server", m.path, root, None,
                           ["-m", "x"], landlock=False)
    try:
        srv.start(m, o)
        assert srv.wait_ready(20) is State.READY
        tail = "\n".join(srv.tail())
        assert "-m /models/model.gguf" in tail and "--host /run/app/llama.sock" in tail
        assert "--api-key-file /run/secrets/api-key" in tail
        text = "".join(client.stream_chat(srv.socket_path, srv.key, [{"role": "user", "content": "hi"}]))
        assert text == ANSWER
    finally:
        srv.stop()
    assert srv.poll() is State.STOPPED


# ------------------------------------------------- no sandbox, no llama-server
def test_no_bwrap_blocks_start(srv, store, bindir, stand_in_bwrap):
    m = add_model(store, "my.gguf")
    stand_in_bwrap("missing")
    t = srv.self_test(opts(bindir), m)
    assert not t.ok and "bwrap" in t.reason
    with pytest.raises(ServerError, match="沙箱"):
        srv.start(m, opts(bindir))
    assert srv.proc is None


def test_broken_sandbox_blocks_start(srv, store, bindir, stand_in_bwrap, tmp_path):
    m = add_model(store, "my.gguf")
    stand_in_bwrap("broken")
    t = srv.self_test(opts(bindir), m)
    assert not t.ok
    assert "沙箱没能建起来" in t.reason and "uid map" in t.reason and "user namespace" in t.reason
    # even if a caller skips the check, start() goes through bwrap, which
    # fails, and nothing ever ran outside it
    srv.start(m, opts(bindir))
    assert srv.wait_ready(10) is State.EXITED
    assert "沙箱没能建起来" in srv.exit_hint()
    assert not any("fake llama-server" in l for l in srv.tail())


def test_there_is_no_unsandboxed_option():
    import dataclasses
    assert "sandbox" not in {f.name for f in dataclasses.fields(LaunchOptions)}
    assert not hasattr(sandbox, "clean_env")
    assert {"sandbox_declined", "sandbox_off_accepted"}.isdisjoint(safelog.EVENTS)


def test_crash_through_bwrap_is_named(srv):
    # bwrap exits with 128 + the signal that killed llama-server
    srv.proc = subprocess.Popen(["sh", "-c", "exit 139"])
    srv.proc.wait()
    assert srv.exit_hint() == "推理进程崩溃了（信号 SIGSEGV），llama-server 没有留下输出。"
    srv.proc = subprocess.Popen(["sh", "-c", "exit 2"])
    srv.proc.wait()
    assert srv.exit_hint() == "推理进程退出了（退出码 2），llama-server 没有留下输出。"
    srv.proc = None


def test_segfault_while_loading_says_where_and_what(srv, store, bindir):
    m = add_model(store, "my.gguf", b"segv-on-load")
    srv.start(m, opts(bindir, backend="ROCm0"))
    assert srv.wait_ready(20) is State.EXITED
    hint = srv.exit_hint()
    assert "信号 SIGSEGV，在加载模型时" in hint
    # the last line that reads like an error, without llama.cpp's time stamp
    assert "最后说：ggml_cuda_init: failed to initialize ROCm: invalid device ordinal" in hint
    assert "Vulkan" in hint and "复制日志" in hint
    log = srv.log_text(["forest test"])
    assert log.startswith("forest test\n退出：信号 SIGSEGV")
    assert "load_tensors: offloading 48 repeating layers" in log
    assert srv.key is None or srv.key not in log


def test_crash_summary_helpers():
    from forest.llm.server import crash_stage, last_error, plain_line
    assert plain_line("0.00.047.326 I srv    load_model: x") == "srv load_model: x"
    assert last_error(["forest-landlock: active (ABI 7)"]) == ""
    assert last_error(["a", "b"]) == "b"
    assert last_error(["x failed", "ok"]) == "x failed"
    assert crash_stage([]) == ""
    assert crash_stage(["init"]) == "启动时"
    assert crash_stage(["load_model: loading model"]) == "加载模型时"
    assert crash_stage(["load_model: loading model", "main: model loaded"]) == "加载完以后"


def test_model_replacement_after_verification_is_refused(srv, store, bindir, tmp_path):
    model = add_model(store, "my.gguf")
    srv.verify(model)
    other = tmp_path / "replacement"
    other.write_bytes(b"other")
    other.replace(model.path)
    with pytest.raises(ServerError):
        srv.start(model, opts(bindir), verify=False)
    assert srv.proc is None


def test_filter_failure_blocks_launch(srv, store, bindir, monkeypatch):
    from forest.llm import syscalls
    def fail(fd):
        raise OSError("unavailable")
    monkeypatch.setattr(syscalls, "_compile", fail)
    m = add_model(store, "my.gguf")
    assert not srv.self_test(opts(bindir), m).ok
    with pytest.raises(OSError, match="libseccomp"):
        srv.start(m, opts(bindir))
    assert srv.proc is None
