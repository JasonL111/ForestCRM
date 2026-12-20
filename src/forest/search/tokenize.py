"""Tokenizing for keyword retrieval.

Chinese runs are split into overlapping two-character groups (a run of a
single character is kept as that character).  Latin text is NFKC-normalized,
case-folded and split into words of letters and digits.  Stopwords from the
two lists next to this file are removed.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from importlib import resources

_CJK = "㐀-䶿一-鿿豈-﫿\U00020000-\U0002fa1f"
_RUN_RE = re.compile(f"[{_CJK}]+|[^\\W_{_CJK}]+")


@lru_cache(maxsize=1)
def stopwords() -> frozenset[str]:
    words: set[str] = set()
    for name in ("stopwords_zh.txt", "stopwords_en.txt"):
        text = resources.files(__package__).joinpath(name).read_text(encoding="utf-8")
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                words.add(line.casefold())
    return frozenset(words)


def is_cjk(ch: str) -> bool:
    return bool(re.match(f"[{_CJK}]", ch))


def tokens(text: str) -> list[str]:
    """All tokens in order, stopwords removed."""
    text = unicodedata.normalize("NFKC", text).casefold()
    stop = stopwords()
    out: list[str] = []
    for run in _RUN_RE.findall(text):
        if is_cjk(run[0]):
            if len(run) == 1:
                grams = [run]
            else:
                grams = [run[i:i + 2] for i in range(len(run) - 1)]
            out.extend(g for g in grams if g not in stop)
        else:
            if (len(run) >= 2 or run.isdigit()) and run not in stop:
                out.append(run)
    return out


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: 1 per CJK character, 1 per 3 other characters."""
    cjk = sum(1 for c in text if is_cjk(c))
    other = len(text) - cjk
    return cjk + (other + 2) // 3
