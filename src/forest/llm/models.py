"""Model files on disk and their SHA-256 values.

Presets have pinned hashes.  A model file you copy into the models folder
yourself is trusted on first use: its hash is recorded when you confirm it
(or you type the official value), and every later start re-checks the whole
file against that record (spec 4.4, decision 8).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import paths
from ..i18n import tr
from ..vault.library import atomic_create, atomic_replace
from .presets import PRESETS, Preset, VoicePart, by_filename, voice_by_filename

HASH_FILE = "model-hashes.json"
CHUNK = 4 * 1024 * 1024
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class HashMismatch(RuntimeError):
    def __init__(self, expected: str, actual: str):
        super().__init__(tr("模型文件的 SHA-256 和记录的不一致，拒绝加载"))
        self.expected = expected
        self.actual = actual


class UnknownModel(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelFile:
    name: str               # file name in the models folder
    path: Path
    preset: Preset | None
    expected: str | None    # pinned or recorded SHA-256, None = not trusted yet
    size: int | None        # None when the file is missing
    voice: VoicePart | None = None   # set when this file is a preset's voice part

    @property
    def present(self) -> bool:
        return self.size is not None

    @property
    def label(self) -> str:
        if self.voice:
            return tr("{model} 语音组件", model=self.voice.label)
        return self.preset.label if self.preset else self.name


def is_sha256(s: str) -> bool:
    return bool(_HEX64.match(s.strip().lower()))


def open_model(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(tr("模型不是普通文件"))
    return os.fdopen(fd, "rb")


def identity(stream):
    st = os.fstat(stream.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def sha256_file(path: Path, progress: Callable[[int, int], None] | None = None,
                cancelled: Callable[[], bool] | None = None) -> str:
    with open_model(path) as stream:
        return _digest(stream, progress, cancelled)


def _digest(f, progress, cancelled):
    h = hashlib.sha256()
    total = os.fstat(f.fileno()).st_size
    done = 0
    while True:
        if cancelled and cancelled():
            raise InterruptedError
        b = f.read(CHUNK)
        if not b:
            break
        h.update(b)
        done += len(b)
        if progress:
            progress(done, total)
    return h.hexdigest()


class ModelStore:
    def __init__(self, models_dir: Path | None = None, hash_file: Path | None = None):
        self.dir = models_dir or paths.models_dir()
        self.hash_file = hash_file or (paths.data_dir() / HASH_FILE)

    # ------------------------------------------------------- recorded hashes
    def recorded(self) -> dict[str, str]:
        try:
            raw = json.loads(self.hash_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, OSError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items()
                if isinstance(k, str) and isinstance(v, str) and is_sha256(v)}

    def record(self, name: str, digest: str) -> None:
        if by_filename(name) or voice_by_filename(name):
            raise ValueError(tr("预设模型的哈希写在程序里，不能改"))
        if not is_sha256(digest) or "/" in name or name.startswith("."):
            raise ValueError(tr("哈希要是 64 位十六进制"))
        data = self.recorded()
        data[name] = digest.strip().lower()
        blob = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()
        self.hash_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.hash_file.exists():
            atomic_replace(self.hash_file, blob, 0o600)
        else:
            atomic_create(self.hash_file, blob, 0o600)

    def forget(self, name: str) -> None:
        data = self.recorded()
        if data.pop(name, None) is not None:
            atomic_replace(self.hash_file, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode(), 0o600)

    # ----------------------------------------------------------------- files
    def _file(self, name: str, recorded: dict[str, str]) -> ModelFile:
        path = self.dir / name
        preset = by_filename(name)
        voice = voice_by_filename(name)
        try:
            st = path.lstat()
            size = st.st_size if os.path.isfile(path) and not path.is_symlink() else None
        except OSError:
            size = None
        if voice:
            return ModelFile(name, path, None, voice.sha256, size, voice)
        expected = preset.sha256 if preset else recorded.get(name)
        return ModelFile(name, path, preset, expected, size)

    def voice(self, model: ModelFile) -> ModelFile | None:
        """The voice part of a preset model (present or not), or None when
        the model has none."""
        if model.preset is None or model.preset.voice is None:
            return None
        return self._file(model.preset.voice.filename, {})

    def list(self) -> list[ModelFile]:
        """Presets first (present or not), then other .gguf files in the folder."""
        rec = self.recorded()
        out = [self._file(p.filename, rec) for p in PRESETS]
        try:
            others = sorted(e.name for e in os.scandir(self.dir)
                            if e.name.endswith(".gguf") and not by_filename(e.name)
                            and e.is_file(follow_symlinks=False))
        except OSError:
            others = []
        out += [self._file(n, rec) for n in others]
        return out

    def get(self, name: str) -> ModelFile:
        if "/" in name or name.startswith("."):
            raise UnknownModel(name)
        return self._file(name, self.recorded())

    def delete(self, name: str) -> int:
        """Remove one model file from the models folder and return its size.

        Only a plain ``.gguf`` file directly inside the folder is removed: a
        link, a folder, a path with a slash or a hidden name is refused, and a
        link is never followed.  A file you added yourself also loses its
        recorded hash, so a different file put there later under the same
        name is not trusted by mistake.
        """
        if (not name or "/" in name or "\0" in name or name.startswith(".")
                or not (name.endswith(".gguf") or voice_by_filename(name))):
            raise UnknownModel(tr("只能删模型文件夹里的 .gguf 文件"))
        path = self.dir / name
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise UnknownModel(tr("这不是一个普通文件，不删"))
        if os.path.realpath(path) != os.path.join(os.path.realpath(self.dir), name):
            raise UnknownModel(tr("这个文件不在模型文件夹里，不删"))
        os.unlink(path)
        if not by_filename(name) and not voice_by_filename(name):
            self.forget(name)
        return st.st_size

    def verify(self, m: ModelFile, progress=None, cancelled=None) -> tuple[int, ...]:
        """Hash the whole file; raise unless it matches the pinned/recorded value."""
        if not m.present:
            raise UnknownModel(tr("模型文件不存在"))
        if m.expected is None:
            raise UnknownModel(tr("这个模型文件还没有记录哈希"))
        pinned = m.preset.size if m.preset else (m.voice.size if m.voice else None)
        if pinned is not None and m.size != pinned:
            raise HashMismatch(m.expected, tr("大小不对：{size} 字节", size=m.size))
        with open_model(m.path) as stream:
            before = identity(stream)
            actual = _digest(stream, progress, cancelled)
            if actual != m.expected or identity(stream) != before:
                raise HashMismatch(m.expected, actual)
            return before
