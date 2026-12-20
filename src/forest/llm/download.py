"""Model download: the only module in forest that opens a network connection.

It runs only when you click 下载, only for the preset files and their pinned
voice parts, and only
follows redirects to Hugging Face's own hosts.  The file is written to
``<name>.part``, checked against the pinned size and SHA-256, and only then
renamed into place.  Any failure, expected or not, deletes the partial file.
The size always comes from the pinned value, so a server that sends no
Content-Length still gets a real progress bar.
"""

from __future__ import annotations

import hashlib
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from ..i18n import tr
from .presets import Preset, VoicePart

ALLOWED_HOSTS = ("huggingface.co", "us.aws.cdn.hf.co")
CHUNK = 1024 * 1024
TIMEOUT = 30


class DownloadError(RuntimeError):
    pass


def host_allowed(url: str) -> bool:
    u = urlsplit(url)
    return u.scheme == "https" and u.hostname in ALLOWED_HOSTS and u.port in (None, 443) \
        and not u.username and not u.password


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_allowed(newurl):
            raise DownloadError(tr("下载被转到了不在白名单里的地址（{host}），已停止", host=urlsplit(newurl).hostname))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    # No proxy handler from the environment, no cookies, https only.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirects(),
                                       urllib.request.HTTPSHandler())


def download(preset: Preset | VoicePart, models_dir: Path,
             progress: Callable[[int, int], None] | None = None,
             cancelled: Callable[[], bool] | None = None,
             opener=None) -> Path:
    if not host_allowed(preset.url):
        raise DownloadError(tr("下载地址不在白名单里"))
    models_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    final = models_dir / preset.filename
    part = models_dir / (preset.filename + ".part")
    part.unlink(missing_ok=True)
    req = urllib.request.Request(preset.url, headers={"User-Agent": "forest"})
    h = hashlib.sha256()
    done = 0
    try:
        with (opener or _opener()).open(req, timeout=TIMEOUT) as resp:
            if not host_allowed(resp.geturl()):
                raise DownloadError(tr("下载地址不在白名单里"))
            length = resp.headers.get("Content-Length")
            if length is not None and length.isdigit() and int(length) != preset.size:
                raise DownloadError(tr("服务器给出的文件大小和记录的不一致，已停止"))
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                while True:
                    if cancelled and cancelled():
                        raise DownloadError(tr("已取消"))
                    b = resp.read(CHUNK)
                    if not b:
                        break
                    done += len(b)
                    if done > preset.size:
                        raise DownloadError(tr("下载的内容比记录的大，已停止"))
                    h.update(b)
                    out.write(b)
                    if progress:
                        try:
                            progress(done, preset.size)
                        except Exception:
                            progress = None      # a broken progress display never stops the download
                out.flush()
                os.fsync(out.fileno())
        if done != preset.size:
            raise DownloadError(tr("下载的文件大小不对，已删除"))
        if h.hexdigest() != preset.sha256:
            raise DownloadError(tr("下载的文件 SHA-256 不对，已删除"))
        os.replace(part, final)
        return final
    except DownloadError:
        part.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        part.unlink(missing_ok=True)
        raise DownloadError(tr("下载失败（{error}）", error=type(e).__name__)) from None
    except BaseException:
        part.unlink(missing_ok=True)             # nothing unexpected leaves a partial file
        raise
