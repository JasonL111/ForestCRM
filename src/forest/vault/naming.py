"""File names for person files.

Decision 11 in the design notes: there is no pinyin library, so for Chinese
names the user types the file name.  For Latin names we suggest one.
"""

from __future__ import annotations

import re
import unicodedata

_STEM_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_LEN = 64


def is_valid_stem(stem: str) -> bool:
    """Lowercase ASCII letters and digits, words joined by single hyphens."""
    return len(stem) <= MAX_LEN and bool(_STEM_RE.match(stem))


def suggest_stem(name: str) -> str:
    """Suggest ``alex-morgan`` for ``Alex Morgan``; ``""`` if nothing Latin is left.

    A name with any CJK character gets no suggestion, because dropping the
    characters would give a misleading file name.
    """
    if any(_is_cjk(c) for c in name):
        return ""
    folded = unicodedata.normalize("NFKD", name)
    ascii_only = folded.encode("ascii", "ignore").decode("ascii").lower()
    stem = re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")
    stem = stem[:MAX_LEN].rstrip("-")
    return stem if is_valid_stem(stem) else ""


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        0x4E00 <= o <= 0x9FFF
        or 0x3400 <= o <= 0x4DBF
        or 0xF900 <= o <= 0xFAFF
        or 0x20000 <= o <= 0x2FA1F
        or 0x3040 <= o <= 0x30FF   # kana
        or 0xAC00 <= o <= 0xD7AF   # hangul
    )
