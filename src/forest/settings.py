"""Settings in ~/.config/forest/settings.json.

Only paths, numbers and a language name are stored; never names, file names
of people or note text.  The file is written atomically with mode 0600.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import paths
from .bundle import BUILTIN
from .vault.library import atomic_replace

MAX_RECENT = 8
DEFAULT_CHINESE_FONT = "sourcehan"
CHINESE_FONTS = ("sourcehan",)             # the keys of gui.theme.CHINESE_FONTS
FILE_NAME = "settings.json"
UI_LANGUAGES = ("", "zh", "en")             # "" = follow the system (forest.i18n)


@dataclass
class Settings:
    library: str = ""
    recent_libraries: list[str] = field(default_factory=list)
    due_days: int = 7
    # local model (stage 4): file name in the models folder and how to run it
    model: str = ""
    backend: str = "ROCm0"
    ctx: int = 0                      # 0 = the preset's default
    kv_q8: bool = False
    server_path: str = "builtin"     # the bundle's own llama-server (outside a bundle: /usr/bin/llama-server), or a path
    # assistant (stage 5): the language drafts are written in
    draft_language: str = "English"
    # Chinese font: "sourcehan" (思源黑体); an older "wenkai" falls back to it
    chinese_font: str = DEFAULT_CHINESE_FONT
    # 设置 › 界面语言: "" follows the system, or "zh" / "en" (applies on restart)
    ui_language: str = ""

    def remember_library(self, path: str | os.PathLike) -> None:
        p = str(Path(path).expanduser().resolve())
        self.library = p
        self.recent_libraries = [p] + [r for r in self.recent_libraries if r != p]
        del self.recent_libraries[MAX_RECENT:]

    def forget_library(self, path: str) -> None:
        self.recent_libraries = [r for r in self.recent_libraries if r != path]
        if self.library == path:
            self.library = ""


def settings_path() -> Path:
    return paths.config_dir() / FILE_NAME


def load(path: Path | None = None) -> Settings:
    path = path or settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    s = Settings()
    if isinstance(raw.get("library"), str):
        s.library = raw["library"]
    rec = raw.get("recent_libraries")
    if isinstance(rec, list):
        s.recent_libraries = [r for r in rec if isinstance(r, str)][:MAX_RECENT]
    v = raw.get("due_days")
    if isinstance(v, int) and 0 < v < 10000:
        s.due_days = v
    from .llm.presets import BACKENDS
    m = raw.get("model")
    if isinstance(m, str) and m.endswith(".gguf") and "/" not in m and not m.startswith("."):
        s.model = m
    if raw.get("backend") in BACKENDS:
        s.backend = raw["backend"]
    ctx = raw.get("ctx")
    if isinstance(ctx, int) and not isinstance(ctx, bool) and (ctx == 0 or 512 <= ctx <= 262144):
        s.ctx = ctx
    if isinstance(raw.get("kv_q8"), bool):
        s.kv_q8 = raw["kv_q8"]
    sp = raw.get("server_path")
    if isinstance(sp, str) and (sp == BUILTIN or sp.startswith("/") and sp.endswith("llama-server")):
        s.server_path = sp
    from .llm.prompts import clean_language
    lang = raw.get("draft_language")
    if isinstance(lang, str) and clean_language(lang):
        s.draft_language = clean_language(lang)
    if raw.get("chinese_font") in CHINESE_FONTS:
        s.chinese_font = raw["chinese_font"]
    if raw.get("ui_language") in UI_LANGUAGES:
        s.ui_language = raw["ui_language"]
    return s


def save(s: Settings, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = (json.dumps(asdict(s), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if path.exists():
        atomic_replace(path, data, 0o600)
    else:
        from .vault.library import atomic_create
        atomic_create(path, data, 0o600)
