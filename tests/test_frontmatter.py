import difflib
import random

import pytest
import yaml

from forest.vault.frontmatter import (
    BOM, Document, NoFrontmatter, NotEditable, render_value, split_lines,
)
from conftest import FIXTURES

SAMPLE = """\
---
name: Alex Morgan
aliases: [Prof. Morgan, 摩根教授]
tags: [osu, forestry, faculty, warm]
role:
# 注释行
met: 2027-01-14
met_via: 旁听测树学第一节课
answer: no
odd_key: value  # 行尾注释
nested:
  a: 1
  b: 2
multi: |
  line one
anchor: &x foo
custom_unknown: keep me
---

## 一句话
正文
"""


def roundtrip(text: str) -> str:
    return Document.parse(text).render()


def changed_lines(before: str, after: str) -> list[str]:
    return [l for l in difflib.ndiff(before.splitlines(), after.splitlines())
            if l[:1] in "+-"]


# ------------------------------------------------------------ round trips

@pytest.mark.parametrize("text", [
    SAMPLE,
    SAMPLE.replace("\n", "\r\n"),
    SAMPLE.rstrip("\n"),                       # no final newline
    "---\nname: x\n---",                       # close line without newline, no body
    "---\n---\nbody only\n",                   # empty frontmatter
    "no frontmatter at all\n",
    "---\nname: x\nunclosed\n",                # unclosed frontmatter
    "",
    "---\r\nname: 王晓\r\ntags: [同学]\r\n---\r\n\r\n## 一句话\r\n",
    "---\nname: x\n...\nbody\n",               # YAML document end marker
    "---  \nname: x\n---\t\nbody\n",           # trailing spaces on delimiters
    "---\nname: x\n\n\n# c\n  stray indented\n---\n",
    "---\nmixed: a\r\nendings: b\nhere: c\r---\n",
])
def test_roundtrip_identity(text):
    assert roundtrip(text) == text


def test_roundtrip_bom_bytes():
    data = (BOM + SAMPLE).encode("utf-8")
    doc = Document.from_bytes(data)
    assert doc.bom == BOM
    assert doc.get("name") == "Alex Morgan"
    assert doc.to_bytes() == data


@pytest.mark.parametrize("path", sorted((FIXTURES / "people").glob("*.md")) + [FIXTURES / "_template.md"])
def test_fixture_files_roundtrip(path):
    data = path.read_bytes()
    assert Document.from_bytes(data).to_bytes() == data


# ---------------------------------------------------------------- reading

def test_values_are_strings_and_lists():
    doc = Document.parse(SAMPLE)
    assert doc.get("name") == "Alex Morgan"
    assert doc.get("aliases") == ["Prof. Morgan", "摩根教授"]
    assert doc.get("role") == ""
    assert doc.get("met") == "2027-01-14"       # not a date object
    assert doc.get("answer") == "no"            # not False
    assert doc.get("odd_key") == "value"        # comment stripped
    assert doc.get("custom_unknown") == "keep me"
    assert doc.get("missing") is None


def test_verbatim_fields_are_not_editable():
    doc = Document.parse(SAMPLE)
    for key in ("nested", "multi", "anchor"):
        assert doc.has(key)
        assert not doc.is_editable(key)
        with pytest.raises(NotEditable):
            doc.set(key, "x")
    assert doc.get("nested") is None          # a mapping: not interpreted
    assert doc.get("anchor") is None
    assert doc.get("multi") == "line one\n"   # readable, not editable
    assert doc.render() == SAMPLE


def test_block_list_is_readable_but_read_only():
    doc = Document.parse("---\naliases:\n  - 雨哥\n  - Yu Chen\ntags: [a]\n---\n")
    assert doc.get("aliases") == ["雨哥", "Yu Chen"]
    assert not doc.is_editable("aliases")
    assert doc.is_editable("tags")


def test_comment_and_blank_kinds():
    doc = Document.parse("---\n# a\n\n  # b\nname: x\n---\n")
    assert [l.kind for l in doc.lines] == ["comment", "blank", "comment", "field"]


def test_keys_keep_order_and_unknown_fields():
    doc = Document.parse(SAMPLE)
    assert doc.keys()[:3] == ["name", "aliases", "tags"]
    assert "custom_unknown" in doc.keys()


def test_duplicate_key_uses_first():
    doc = Document.parse("---\nname: a\nname: b\n---\n")
    assert doc.get("name") == "a"
    doc.set("name", "c")
    assert doc.render() == "---\nname: c\nname: b\n---\n"


def test_value_with_colon_and_hash_in_quotes():
    doc = Document.parse('---\nmet_via: "career fair: booth #3"\nurl: http://x.org/a#b\n---\n')
    assert doc.get("met_via") == "career fair: booth #3"
    assert doc.get("url") == "http://x.org/a#b"


def test_empty_value_with_comment():
    doc = Document.parse("---\nrole: # 待补\n---\n")
    assert doc.get("role") == ""
    doc.set("role", "教授")
    assert doc.render() == "---\nrole: 教授 # 待补\n---\n"


# ---------------------------------------------------------------- writing

def test_set_changes_only_that_line():
    doc = Document.parse(SAMPLE)
    assert doc.set("last_contact", "2027-03-01") is True   # new key appended
    assert doc.set("met_via", "office hour") is True
    after = doc.render()
    assert changed_lines(SAMPLE, after) == [
        "- met_via: 旁听测树学第一节课",
        "+ met_via: office hour",
        "+ last_contact: 2027-03-01",
    ]
    assert after.index("last_contact") < after.index("\n---\n\n## 一句话")


def test_set_same_value_is_noop():
    doc = Document.parse(SAMPLE)
    assert doc.set("name", "Alex Morgan") is False
    assert doc.set("aliases", ["Prof. Morgan", "摩根教授"]) is False
    assert doc.render() == SAMPLE


def test_set_keeps_trailing_comment_and_crlf():
    text = SAMPLE.replace("\n", "\r\n")
    doc = Document.parse(text)
    doc.set("odd_key", "新值")
    doc.set("brand_new", "x")
    out = doc.render()
    assert "odd_key: 新值  # 行尾注释\r\n" in out
    assert "brand_new: x\r\n" in out
    assert "\n" not in out.replace("\r\n", "")


def test_set_list_and_empty():
    doc = Document.parse("---\ntags: [a, b]\nrole: x\n---\n")
    doc.set("tags", ["a", "b", "中文", "has, comma", ""])
    doc.set("role", "")
    assert doc.render() == '---\ntags: [a, b, 中文, "has, comma", ""]\nrole:\n---\n'
    re = Document.parse(doc.render())
    assert re.get("tags") == ["a", "b", "中文", "has, comma", ""]
    assert re.get("role") == ""


def test_set_empty_list():
    doc = Document.parse("---\ntags: [a]\n---\n")
    doc.set("tags", [])
    assert doc.render() == "---\ntags: []\n---\n"


@pytest.mark.parametrize("value, rendered", [
    ("plain text", "plain text"),
    ("中文内容，带标点。", "中文内容，带标点。"),
    ("no", "no"),                      # BaseLoader keeps it a string anyway
    ("2027-01-14", "2027-01-14"),
    ("a: b", '"a: b"'),
    ("a #b", '"a #b"'),
    ("#start", '"#start"'),
    ("[not a list]", '"[not a list]"'),
    ("- dash", '"- dash"'),
    ("ends with:", '"ends with:"'),
    (" padded ", '" padded "'),
    ('say "hi"', 'say "hi"'),
    ("'quoted'", "\"'quoted'\""),
    ("line\nbreak", '"line\\x0abreak"'),
    ("tab\there", '"tab\\x09here"'),
    ("back\\slash", "back\\slash"),
    ("&anchor", '"&anchor"'),
    ("*alias", '"*alias"'),
    ("~", '"~"'),
])
def test_scalar_rendering(value, rendered):
    assert render_value(value) == rendered
    doc = Document.parse("---\nk: old\n---\n")
    doc.set("k", value)
    assert Document.parse(doc.render()).get("k") == value


def test_new_key_validation():
    doc = Document.parse("---\n---\n")
    with pytest.raises(ValueError):
        doc.set("bad key", "x")
    with pytest.raises(TypeError):
        doc.set("k", 3)


def test_no_frontmatter_cannot_set():
    doc = Document.parse("just text\n")
    with pytest.raises(NoFrontmatter):
        doc.set("name", "x")
    unclosed = Document.parse("---\nname: x\n")
    assert unclosed.problem == "unclosed"
    with pytest.raises(NoFrontmatter):
        unclosed.set("name", "y")


def test_set_body_adds_newline_after_bare_close():
    doc = Document.parse("---\nname: x\n---")
    doc.set_body("## 一句话\n")
    assert doc.render() == "---\nname: x\n---\n## 一句话\n"


def test_split_lines_keeps_endings():
    assert split_lines("a\r\nb\nc\rd") == ["a\r\n", "b\n", "c\r", "d"]
    assert split_lines("") == []


# ---------------------------------------------------------- random values

def test_random_values_read_back_exactly():
    rng = random.Random(20261211)
    alphabet = (
        "abcXYZ019 :#,[]{}'\"-?|>&*!%@`~\\\t\n\r"
        "中文林业测树学，。：（）  \u0085﻿\x00\x7f😀"
    )
    for _ in range(3000):
        n = rng.randint(0, 12)
        s = "".join(rng.choice(alphabet) for _ in range(n))
        doc = Document.parse("---\nk: old\nlist: [a]\n---\nbody\n")
        doc.set("k", s)
        items = ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 5)))
                 for _ in range(rng.randint(0, 4))]
        doc.set("list", items)
        back = Document.parse(doc.render())
        assert back.get("k") == s, repr(s)
        assert back.get("list") == items, repr(items)
        assert back.body == "body\n"
        # PyYAML's full loader must agree on the whole block too.
        fm = doc.render().split("---\n")[1]
        loaded = yaml.load(fm, Loader=yaml.BaseLoader)
        assert loaded["k"] == s and (loaded["list"] or []) == items


def test_remove_field_keeps_every_other_line():
    from forest.vault.frontmatter import Document
    text = "---\nname: A  # n\nwechat: wx\nlist:\n  - a\n  - b\ntz: x\n---\nbody\n"
    doc = Document.parse(text)
    assert doc.remove("wechat") and not doc.has("wechat")
    assert doc.render() == "---\nname: A  # n\nlist:\n  - a\n  - b\ntz: x\n---\nbody\n"
    assert doc.remove("list")
    assert doc.render() == "---\nname: A  # n\ntz: x\n---\nbody\n"
    assert not doc.remove("missing")


def test_new_keys_may_be_chinese():
    from forest.vault.frontmatter import Document
    doc = Document.parse("---\nname: A\n---\n")
    doc.set("爱吃的菜", "火锅")
    assert doc.render() == "---\nname: A\n爱吃的菜: 火锅\n---\n"
    assert Document.parse(doc.render()).get("爱吃的菜") == "火锅"
    for bad in ("1st", "a b", "a:b", "-x", ""):
        with pytest.raises(ValueError):
            doc.set(bad, "v")
