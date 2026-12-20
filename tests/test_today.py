"""The 「今天」 page's data: sections and the plain values its actions write.

All people are fictional."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from forest import i18n
from forest import today as td
from forest.vault import Library
from forest.vault.frontmatter import Document
from forest.vault.person import Person

TODAY = dt.date(2027, 3, 5)


def person(stem: str, front: str, body: str = "") -> Person:
    text = f"---\nname: {stem}\n{front.strip()}\n---\n{body}"
    return Person(path=Path(f"{stem}.md"), doc=Document.from_bytes(text.encode()))


def front(p: Person) -> str:
    return p.doc.to_bytes().decode().split("---\n")[1]


@pytest.fixture
def people(lib_dir):
    return Library(lib_dir).scan().people


def test_sections_from_the_test_library(people):
    t = td.build(people, TODAY)
    assert [(c.person.stem, c.kind, c.days, c.reason) for c in t.contacts] == [
        ("chen-yu", td.PLANNED, -4, "春节后问候")]
    assert [(u.person.stem, u.kind, u.days) for u in t.upcoming] == [
        ("lena-fischer", td.PLANNED, 3), ("alex-morgan", td.PLANNED, 5)]
    assert len(t.tasks) == 5 and t.quiet == [] and t.recent == [] and t.bad_fields == []
    assert t.badge() == 1
    # 提前提醒 (due_days) decides how far ahead planned contacts are listed.
    assert [u.person.stem for u in td.build(people, TODAY, due_days=3).upcoming] == ["lena-fischer"]


def test_today_versus_long_time_no_see():
    due_now = person("due-now", "contact_every: 30\nlast_contact: 2027-02-03")      # +30 = today
    over = person("over", "contact_every: 30\nlast_contact: 2027-01-24")            # +30 = 02-23
    never = person("never", "contact_every: 14")
    planned = person("planned", "contact_every: 30\nlast_contact: 2026-12-01\nnext_contact: 2027-03-20")
    both = person("both", "contact_every: 30\nlast_contact: 2026-12-01\nnext_contact: 2027-03-05\n"
                          "next_reason: 回个电话")
    off = person("off", "last_contact: 2020-01-01")                                   # no 联系频率
    t = td.build([due_now, over, never, planned, both, off], TODAY)
    assert [(c.person.stem, c.kind, c.days) for c in t.contacts] == [
        ("both", td.PLANNED, 0), ("due-now", td.CYCLE, 0)]
    assert [(c.person.stem, c.kind, c.days) for c in t.quiet] == [
        ("over", td.CYCLE, -10), ("never", td.NEVER, 0)]
    assert t.contacts[0].reason == "回个电话"
    assert t.badge() == 2


def test_upcoming_birthdays_and_dates_and_marks():
    p = person("lin", "birthday: 1990-03-07\n"
                      "important_dates: ['[\"答辩\",\"2027-03-09\",\"once\",7]', '[\"远期\",\"2027-06-01\",\"once\",7]']")
    t = td.build([p], TODAY)
    assert [(u.kind, u.days, u.title, u.mark) for u in t.upcoming] == [
        ("birthday", 2, "", "2027-03-07 生日"), ("date", 4, "答辩", "2027-03-09 答辩")]

    birthday, defence = t.upcoming
    td.mark_date(p, birthday, td.DATES_DONE, TODAY)
    td.mark_date(p, defence, td.DATES_SKIPPED, TODAY)
    assert "dates_done: [2027-03-07 生日]" in front(p)
    assert "dates_skipped: [2027-03-09 答辩]" in front(p)
    assert td.build([p], TODAY).upcoming == []
    # The mark is for this occurrence only: next year's birthday comes back.
    later = dt.date(2028, 3, 4)
    assert [u.mark for u in td.build([p], later).upcoming] == ["2028-03-07 生日"]


def test_birthday_mark_is_the_same_in_english():
    p = person("lin", "birthday: 1990-03-07\ndates_done: [2027-03-07 生日]")
    i18n.set_language(i18n.EN_)
    assert td.build([p], TODAY).upcoming == []


def test_marks_drop_past_entries_and_keep_others():
    p = person("lin", "birthday: 1990-03-07\ndates_done: [2026-03-07 生日, 随便写的]")
    td.mark_date(p, td.build([p], TODAY).upcoming[0], td.DATES_DONE, TODAY)
    assert "dates_done: [随便写的, 2027-03-07 生日]" in front(p)


def test_recent_contacts():
    body = "\n## 往来记录\n- 2027-03-02 微信 聊了下周的研讨会\n- 2027-01-01 新年 拜年\n"
    near = person("near", "last_contact: 2027-03-02", body)
    far = person("far", "last_contact: 2027-02-01")
    empty = person("empty", "last_contact: 2027-03-05")
    t = td.build([near, far, empty], TODAY)
    assert [(r.person.stem, r.days, r.entry) for r in t.recent] == [
        ("empty", 0, ""), ("near", 3, "微信 聊了下周的研讨会")]


def test_postpone_keeps_the_reason():
    p = person("chen", "next_contact: 2027-03-01\nnext_reason: 春节后问候")
    td.postpone_contact(p, dt.date(2027, 3, 8))
    assert "next_contact: 2027-03-08\nnext_reason: 春节后问候" in front(p)
    t = td.build([p], TODAY)
    assert t.contacts == [] and [(u.kind, u.days, u.reason) for u in t.upcoming] == [
        (td.PLANNED, 3, "春节后问候")]


def test_skip_drops_a_plan_without_frequency():
    p = person("chen", "next_contact: 2027-03-01\nnext_reason: 春节后问候")
    assert td.skip_contact(p, TODAY) is None
    assert "next_contact:\nnext_reason:\n" in front(p)
    assert td.build([p], TODAY).contacts == []


def test_skip_plans_the_next_round_for_someone_past_their_frequency():
    p = person("wang", "contact_every: 30\nlast_contact: 2026-11-20")
    assert td.skip_contact(p, TODAY) == dt.date(2027, 4, 4)
    assert front(p).endswith("next_contact: 2027-04-04\n")
    t = td.build([p], TODAY)
    assert t.quiet == [] and t.contacts == []
    assert [c.kind for c in td.build([p], dt.date(2027, 4, 4)).contacts] == [td.PLANNED]


def test_skip_a_plan_leaves_a_running_frequency_alone():
    p = person("wang", "contact_every: 30\nlast_contact: 2027-03-01\nnext_contact: 2027-03-05\n"
                       "next_reason: 问论文")
    assert td.skip_contact(p, TODAY) is None
    assert "next_contact:\nnext_reason:\n" in front(p)
    assert td.build([p], TODAY).contacts == []
    # 2027-03-01 + 30 days
    assert [c.kind for c in td.build([p], dt.date(2027, 3, 31)).contacts] == [td.CYCLE]


def test_record_contact_clears_a_due_plan():
    p = person("chen", "last_contact: 2026-12-28\nnext_contact: 2027-03-01\nnext_reason: 春节后问候",
               "\n## 往来记录\n- 2026-12-28 校友聚餐 聊了种植园\n")
    assert td.record_contact(p, TODAY, "微信", "拜了晚年")
    assert "last_contact: 2027-03-05\nnext_contact:\nnext_reason:" in front(p)
    assert "- 2027-03-05 微信 拜了晚年\n- 2026-12-28" in p.body
    t = td.build([p], TODAY)
    assert t.contacts == [] and [r.entry for r in t.recent] == ["微信 拜了晚年"]


def test_a_block_list_is_not_rewritten():
    p = person("lin", "birthday: 1990-03-07\ndates_done:\n  - 随便写的")
    item = td.build([p], TODAY).upcoming[0]
    with pytest.raises(td.NotEditable):
        td.mark_date(p, item, td.DATES_DONE, TODAY)


def test_bad_fields_are_listed_and_skipped():
    p = person("x", "contact_every: 两周\nlast_contact: 3月1日")
    t = td.build([p], TODAY)
    assert sorted(k for _, k in t.bad_fields) == ["contact_every", "last_contact"]
    assert t.quiet == [] and t.contacts == [] and t.recent == []


def test_recent_counts_exchanges():
    table = ("## 人情往来\n| 日期 | 类型 | 内容 | 场合 | 备注 |\n|---|---|---|---|---|\n"
             "| 2027-03-02 | 受助 | 帮我改了摘要 | | |\n| 2027-03-09 | 送礼 | 还没送的书 | | |\n")
    p = person("wang-xiao", "last_contact: 2026-11-20", table)
    [r] = td.build([p], TODAY).recent
    # The row ahead of today does not count; 上次联系 is not changed.
    assert (r.last, r.days, r.exchange.kind, r.exchange.item) == (dt.date(2027, 3, 2), 3, "受助", "帮我改了摘要")
    assert td.build([p], TODAY).quiet == []
    # A contact logged after the exchange is shown instead.
    p = person("wang-xiao", "last_contact: 2027-03-04", "## 往来记录\n- 2027-03-04 电话 聊答辩\n\n" + table)
    [r] = td.build([p], TODAY).recent
    assert (r.days, r.exchange, r.entry) == (1, None, "电话 聊答辩")
