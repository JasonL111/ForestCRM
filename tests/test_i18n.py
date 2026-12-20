"""The English UI: every string has a translation, and the language choice.

The static checks read the source with ``ast``, so they need no Qt:

* every string literal given to ``tr()``, ``trn()`` or ``tr_noop()`` has an
  English entry with the same ``{placeholders}``; pairs only for ``trn()``;
* no Chinese string literal is left outside those calls, apart from the
  ones that are data (what is stored in person files, the model's prompt,
  search patterns), listed in ``DATA`` below with the reason;
* the catalogue has no entries that nothing uses.
"""

from __future__ import annotations

import ast
import re
import string
from pathlib import Path

import pytest

from forest import i18n
from forest.i18n import en

SRC = Path(__file__).resolve().parent.parent / "src" / "forest"
CJK = re.compile(r"[　-〿㐀-鿿＀-￯]")
CALLS = {"tr", "trn", "tr_noop"}
# Runs without forest's code, so its reasons are translated where forest
# reads them (flatpak_sandbox.guard_failure): every literal must be in EN.
GUARD = SRC / "llm" / "subsandbox_guard.py"

# Chinese literals that are not forest's wording, by file.
DATA: dict[str, str] = {
    "capture.py": "Markdown section names and natural-language input patterns",
    "llm/prompts.py": "the model's instructions; the draft language is a separate setting",
    "vault/body.py": "section headings and table columns stored in person files",
    "search/retrieve.py": "section headings stored in person files",
    "search/tokenize.py": "character ranges",
    "llm/subsandbox_guard.py": "checked against EN by test_guard_reasons_are_in_the_catalogue",
    "i18n/en.py": "the catalogue",
    "mail.py": "words and separators the model may write in a draft",
    "contacts_import.py": "column names other apps write in CSV exports, and separators in their values",
}
DATA_LITERALS = {
    ("gui/widgets.py", "[,，、]"), ("gui/widgets.py", "[,，、]$"),     # separators the user may type
    ("vault/body.py", "[ \t\u3000（(]"),
    ("llm/flatpak_sandbox.py", "（"), ("llm/flatpak_sandbox.py", "）"),   # around the guard's detail
    ("gui/main_window.py", "中文"),   # a language's own name, the same in every UI
    ("gui/settings_window.py", "中文"),   # the same, in 设置 › 通用
    ("important_dates.py", r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日"),  # input format
    ("vault/person.py", r"^(\d+)\s*(?:天|d|days?)?$"),   # contact_every as people write it
    ("gnome/profile.py", "生日"),   # recognizes an existing birthday record, not UI text
    ("today.py", "生日"),   # a birthday's name in dates_done / dates_skipped
}
# English text that keeps some Chinese on purpose.
EN_KEEPS_CHINESE = re.compile(r"中文|日本語|往来记录|人情往来|答应过的事")


def _docstrings(tree) -> set[int]:
    ids = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            b = n.body[0]
            if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant):
                ids.add(id(b.value))
    return ids


def _sources():
    for f in sorted(SRC.rglob("*.py")):
        yield f.relative_to(SRC).as_posix(), ast.parse(f.read_text(encoding="utf-8"))


def _calls():
    """(file, line, function, message) for every tr/trn/tr_noop with a literal."""
    found = []
    for rel, tree in _sources():
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in CALLS and n.args:
                a = n.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    found.append((rel, n.lineno, n.func.id, a.value))
    return found


def _placeholders(s: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(s) if name}


def _guard_reasons() -> list[str]:
    tree = ast.parse(GUARD.read_text(encoding="utf-8"))
    skip = _docstrings(tree)
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip
            and CJK.search(n.value.strip("（）"))]


def test_every_message_has_an_english_entry():
    missing = [f"{f}:{line}: {msg!r}" for f, line, _, msg in _calls() if msg not in en.EN]
    assert not missing, "no English for:\n" + "\n".join(missing)


def test_placeholders_match():
    wrong = []
    for f, line, fn, msg in _calls():
        t = en.EN.get(msg)
        if t is None:
            continue
        forms = t if isinstance(t, tuple) else (t,)
        want = _placeholders(msg) - ({"n"} if fn == "trn" else set())
        for form in forms:
            if _placeholders(form) - ({"n"} if fn == "trn" else set()) != want:
                wrong.append(f"{f}:{line}: {msg!r} -> {form!r}")
        if fn == "trn" and "{n}" not in msg:
            wrong.append(f"{f}:{line}: trn() message without {{n}}: {msg!r}")
    assert not wrong, "\n".join(wrong)


def test_plural_pairs_only_for_trn():
    wrong = []
    for f, line, fn, msg in _calls():
        t = en.EN.get(msg)
        if t is None:
            continue
        if (fn == "trn") != isinstance(t, tuple):
            wrong.append(f"{f}:{line}: {fn}({msg!r}) but the entry is {type(t).__name__}")
    assert not wrong, "\n".join(wrong)


def test_no_untranslated_chinese_literal():
    left = []
    for rel, tree in _sources():
        if rel in DATA:
            continue
        skip = _docstrings(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in CALLS:
                for v in ast.walk(n):
                    skip.add(id(v))
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip \
                    and CJK.search(n.value) and (rel, n.value) not in DATA_LITERALS:
                left.append(f"{rel}:{n.lineno}: {n.value[:60]!r}")
    assert not left, "Chinese text outside tr():\n" + "\n".join(left)


def test_guard_reasons_are_in_the_catalogue():
    missing = [r for r in _guard_reasons() if r not in en.EN]
    assert not missing, missing


def test_no_unused_entries():
    used = {msg for *_, msg in _calls()} | set(_guard_reasons())
    unused = sorted(set(en.EN) - used)
    assert not unused, "entries nothing uses:\n" + "\n".join(map(repr, unused))


def test_english_has_no_chinese_left():
    bad = []
    for k, t in en.EN.items():
        for form in (t if isinstance(t, tuple) else (t,)):
            if CJK.search(EN_KEEPS_CHINESE.sub("", form)):
                bad.append(f"{k!r} -> {form!r}")
    assert not bad, "\n".join(bad)


# ------------------------------------------------------------- behaviour
@pytest.fixture
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("zh")


def test_tr_formats_and_falls_back(english):
    assert i18n.tr("{name}（{kind}）", name="a", kind="b") == "a (b)"
    assert i18n.tr("not in the catalogue {x}", x=1) == "not in the catalogue 1"
    assert i18n.trn("{n} 人", 1) == "1 person"
    assert i18n.trn("{n} 人", 3) == "3 people"
    assert i18n.tr_noop("保存") == "保存"
    i18n.set_language("zh")
    assert i18n.tr("{name}（{kind}）", name="a", kind="b") == "a（b）"
    assert i18n.trn("{n} 人", 3) == "3 人"


_SYSTEM_LANGUAGE = i18n.system_language   # conftest pins it to Chinese per test


@pytest.fixture()
def real_system_language(monkeypatch):
    monkeypatch.setattr(i18n, "system_language", _SYSTEM_LANGUAGE)


@pytest.mark.usefixtures("real_system_language")
@pytest.mark.parametrize("env, lang", [
    ({"LANG": "zh_CN.UTF-8"}, "zh"),
    ({"LANG": "zh_TW.UTF-8"}, "zh"),
    ({"LANG": "en_US.UTF-8"}, "en"),
    ({"LANG": "de_DE.UTF-8"}, "en"),
    ({}, "en"),
    ({"LANG": "C.UTF-8"}, "en"),
    ({"LC_ALL": "zh_CN.UTF-8", "LANG": "en_US.UTF-8"}, "zh"),
    ({"LC_MESSAGES": "en_GB.UTF-8", "LANG": "zh_CN.UTF-8"}, "en"),
    ({"LANGUAGE": "zh_CN:en", "LANG": "en_US.UTF-8"}, "zh"),
    ({"LANGUAGE": "en_US:zh_CN", "LANG": "zh_CN.UTF-8"}, "en"),
    ({"LANGUAGE": "zh_CN", "LANG": "C"}, "en"),       # LANGUAGE is ignored without a locale
])
def test_system_language(env, lang):
    assert i18n.system_language(env) == lang


@pytest.mark.usefixtures("real_system_language")
def test_resolve_prefers_the_setting():
    assert i18n.resolve("en", {"LANG": "zh_CN.UTF-8"}) == "en"
    assert i18n.resolve("zh", {"LANG": "en_US.UTF-8"}) == "zh"
    assert i18n.resolve("", {"LANG": "zh_CN.UTF-8"}) == "zh"
    assert i18n.resolve("fr", {"LANG": "zh_CN.UTF-8"}) == "zh"


# -------------------------------------------------- desktop entry & AppStream
ROOT = Path(__file__).resolve().parents[1]
DESKTOP_FILES = [ROOT / "data" / "forest.desktop.in", ROOT / "flatpak" / "io.github.jasonl111.Forest.desktop"]


@pytest.mark.parametrize("path", DESKTOP_FILES, ids=lambda p: p.name)
def test_desktop_entry_has_english_and_chinese(path):
    keys = dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)
    assert keys["Name"] == "Forest"
    for key in ("GenericName", "Comment", "Keywords"):
        assert not CJK.search(keys[key]), key   # English unless the locale is Chinese
        assert CJK.search(keys[f"{key}[zh]"]), key


def test_metainfo_has_english_and_chinese():
    import xml.etree.ElementTree as ET
    lang = "{http://www.w3.org/XML/1998/namespace}lang"
    root = ET.parse(ROOT / "flatpak" / "io.github.jasonl111.Forest.metainfo.xml").getroot()
    assert root.findtext("name") == "Forest"
    for tag in ("summary", "description/p", "screenshots/screenshot/caption"):
        found = root.findall(tag)
        assert any(e.get(lang) is None and not CJK.search("".join(e.itertext())) for e in found), tag
        assert any(e.get(lang) == "zh_CN" and CJK.search("".join(e.itertext())) for e in found), tag
    assert {e.text for e in root.findall("languages/lang")} == {"en", "zh_CN"}
