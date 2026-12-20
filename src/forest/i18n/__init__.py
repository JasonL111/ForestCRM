"""The language of forest's own text: Chinese (the source) or English.

Every user-facing string in the code is written in Chinese and wrapped in
``tr()``; with English selected ``tr()`` looks it up in ``en.EN``.  Placeholders
use ``str.format`` names, and the values are passed to ``tr()`` itself::

    tr("已导出 {n} 人", n=5)

``tr_noop()`` marks a string that is kept untranslated where it is defined (a
constant, a dict of labels) and translated with ``tr()`` where it is shown.
``trn()`` picks the English singular or plural form by a count.

Only forest's own wording is translated.  What is stored in person files
(field keys, section headings like 往来记录, dates) never changes with the
language, and neither does the language the assistant writes drafts in.

The language is process-wide and set once at start-up from the settings; a
change in the Settings menu takes effect on the next start (forest offers to
restart, see relaunch.py).
"""

from __future__ import annotations

import os
from contextlib import contextmanager

ZH, EN_ = "zh", "en"
LANGUAGES = (ZH, EN_)
AUTO = ""                       # follow the system

_current = ZH


def system_language(environ=None) -> str:
    """"zh" if the desktop's language is Chinese, otherwise "en".

    Reads the same variables as gettext, in its order: LANGUAGE (a colon list,
    only honoured when a locale is set), LC_ALL, LC_MESSAGES, LANG.
    """
    env = os.environ if environ is None else environ
    locale = env.get("LC_ALL") or env.get("LC_MESSAGES") or env.get("LANG") or ""
    candidates = []
    if locale and locale not in ("C", "POSIX") and not locale.startswith("C."):
        candidates += [p for p in env.get("LANGUAGE", "").split(":") if p]
    candidates.append(locale)
    for c in candidates:
        if not c or c in ("C", "POSIX") or c.startswith("C."):
            continue
        return ZH if c.lower().startswith("zh") else EN_
    return EN_


def resolve(setting: str, environ=None) -> str:
    """The language to use for a settings value ("" = follow the system)."""
    return setting if setting in LANGUAGES else system_language(environ)


def set_language(lang: str) -> None:
    global _current
    _current = lang if lang in LANGUAGES else ZH


@contextmanager
def language_as(lang: str):
    """Build text in ``lang`` for a moment: the restart question after a
    language change is asked in the language just chosen.  Only for
    building one dialog's strings; the window around it stays as it is."""
    before = _current
    set_language(lang)
    try:
        yield
    finally:
        set_language(before)


def use_saved_setting() -> str:
    """Pick the language from 设置 › 界面语言 (or the system), for the app
    and the command-line tools alike. Never fails: unreadable settings
    mean "follow the system"."""
    try:
        from ..settings import load
        setting = load().ui_language
    except Exception:
        setting = AUTO
    set_language(resolve(setting))
    return language()


def language() -> str:
    return _current


def tr(msg: str, /, **values) -> str:
    """``msg`` in the current language, with ``{name}`` placeholders filled."""
    if _current == EN_:
        from .en import EN
        t = EN.get(msg, msg)
        if isinstance(t, tuple):
            t = t[0]
    else:
        t = msg
    return t.format(**values) if values else t


def trn(msg: str, n: int, /, **values) -> str:
    """Like ``tr()``, for a message about ``n`` things: the English entry is a
    (singular, plural) pair.  ``n`` is available as ``{n}``."""
    t = msg
    if _current == EN_:
        from .en import EN
        t = EN.get(msg, msg)
        if isinstance(t, tuple):
            t = t[0] if n == 1 else t[1]
    return t.format(n=n, **values)


def tr_noop(msg: str, /) -> str:
    """Mark ``msg`` as translatable without translating it here."""
    return msg
