"""Email and phone in the 资料 fields, and search over every 资料 field."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from forest.search.filter import filter_people
from forest.vault import Library
from forest.vault.frontmatter import Document
from forest.vault.person import Person, valid_email, valid_phone

FIXTURES = Path(__file__).parent / "fixtures" / "library"


def person(front: str) -> Person:
    return Person(path=Path("x.md"), doc=Document.parse(f"---\n{front}---\n\n## 一句话\n"))


@pytest.mark.parametrize("text", [
    "alex@example.org", "a.b+forest@mail.example.co.uk", "王晓@例子.中国",
    "root@localhost", "  padded@example.org  ", "o'brien@example.ie",
])
def test_real_emails_pass(text):
    assert valid_email(text)


@pytest.mark.parametrize("text", [
    "", "alex", "alex@", "@example.org", "a@b@c", "alex smith@example.org", "+1 555 0100",
])
def test_not_emails_fail(text):
    assert not valid_email(text)


@pytest.mark.parametrize("text", [
    "+86 138-0013-8000", "13800138000", "(555) 123-4567 x89", "+1 555 0100 转 23",
    "０３-１２３４-５６７８", "+44 20 7946 0958", "110", "+49 (0)30 1234567",
])
def test_real_phones_pass(text):
    assert valid_phone(text)


@pytest.mark.parametrize("text", ["", "12", "微信同号", "alex@example.org", "n/a"])
def test_not_phones_fail(text):
    assert not valid_phone(text)


def test_one_or_several_values():
    p = person("email: alex@example.org\nphone: [+1 555 0100, 13800138000]\n")
    assert p.emails == ["alex@example.org"]
    assert p.phones == ["+1 555 0100", "13800138000"]
    assert person("email:\n").emails == [] and person("name: x\n").phones == []
    assert person("email: []\n").emails == []
    assert Person(path=Path("x.md"), doc=Document.parse("just a body\n")).emails == []


def test_profile_text_has_every_other_field():
    p = person("name: 王晓\naliases: [小王]\ntags: [a]\nhometown: 杭州\n"
               "email: [w@example.org, x@example.org]\nrole: 研究生\n")
    text = p.profile_text().splitlines()
    assert text == ["杭州", "w@example.org", "x@example.org", "研究生"]


def test_search_finds_hometown_and_email(tmp_path):
    root = tmp_path / "lib"
    shutil.copytree(FIXTURES, root)
    path = root / "people" / "chen-yu.md"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "role: 经理\n", "role: 经理\nhometown: 漳州\nemail: chen.yu@example.cn\n"), encoding="utf-8")
    people = Library(root).scan().people
    stems = lambda q: [p.stem for p in filter_people(people, q)]
    assert stems("漳州") == ["chen-yu"]
    assert stems("chen.yu@example") == ["chen-yu"]
    assert stems("林学院") == ["wang-xiao"]          # org, not in any body


def test_labels_and_names_map_both_ways():
    from forest.gui import labels as L
    assert L.field_label("location") == "常驻地" and L.field_label("timezone") == "时区"
    assert L.field_label("Home-Phone") == "家庭电话" and L.field_label("爱吃的菜") == "爱吃的菜"
    assert L.key_for_name("生日") == "birthday" and L.key_for_name("Birthday") == "birthday"
    assert L.key_for_name("常驻地") == "location" and L.key_for_name("微信") == "wechat"
    assert L.key_for_name("WeChat", ["WeChat"]) == "WeChat"           # reuse as written
    assert L.key_for_name("微信", ["weixin"]) == "weixin"
    assert L.key_for_name("爱吃的菜") == "爱吃的菜"
    assert L.key_for_name("fav tree") == "fav_tree"
    assert L.key_for_name("1st") is None and L.key_for_name("a:b") is None
    assert L.key_for_name("   ") is None
    # Every label a person sees comes from labels.py: no two built-ins share one.
    assert len(set(L.FIELD_LABELS.values())) == len(L.FIELD_LABELS)
    assert not set(L.EXTRA_LABELS.values()) & set(L.FIELD_LABELS.values())
