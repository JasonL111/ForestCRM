import datetime as dt
from pathlib import Path

import pytest

from forest import reminders
from forest.vault import Library
from forest.vault.naming import is_valid_stem, suggest_stem
from forest.vault.person import parse_days, valid_days

TODAY = dt.date(2027, 3, 5)


@pytest.fixture
def people(lib_dir):
    return Library(lib_dir).scan().people


def test_due_soon_includes_overdue_and_window(people):
    r = reminders.build(people, TODAY)
    due = [(d.person.stem, d.days, d.reason) for d in r.due]
    assert due == [
        ("chen-yu", -4, "春节后问候"),
        ("lena-fischer", 3, "发感谢邮件并问实习时间"),
        ("alex-morgan", 5, "期中后去 office hour"),
    ]
    assert r.due[0].overdue
    r3 = reminders.build(people, TODAY, due_days=3)
    assert [d.person.stem for d in r3.due] == ["chen-yu", "lena-fischer"]


def test_no_contact_reminder_by_default(people):
    r = reminders.build(people, TODAY)
    assert r.stale == [] and r.never == [] and r.bad_dates == []


def test_stale_and_never_follow_each_persons_interval(people):
    every = {"wang-xiao": "120", "chen-yu": "30", "alex-morgan": "14天", "lena-fischer": "30 days"}
    for p in people:
        p.set("contact_every", every[p.stem])
    r = reminders.build(people, TODAY)
    # wang-xiao: 105 days, within 120.  Furthest past their own interval first.
    assert [(s.person.stem, s.days, s.every, s.over) for s in r.stale] == [
        ("chen-yu", 67, 30, 37), ("alex-morgan", 27, 14, 13)]
    assert [p.stem for p in r.never] == ["lena-fischer"]


def test_contact_on_the_interval_day_is_not_stale(people):
    alex = next(p for p in people if p.stem == "alex-morgan")      # last contact 27 days ago
    alex.set("contact_every", "27")
    assert reminders.build([alex], TODAY).stale == []
    alex.set("contact_every", "26")
    assert [s.over for s in reminders.build([alex], TODAY).stale] == [1]


@pytest.mark.parametrize("value", ["两个月", "0", "3651", "-5", "1.5", "３０", "[30]"])
def test_bad_interval_is_listed_not_ignored(lib_dir, value):
    path = lib_dir / "people" / "wang-xiao.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("name: 王晓", f"name: 王晓\ncontact_every: {value}", 1), encoding="utf-8")
    people = Library(lib_dir).scan().people
    r = reminders.build(people, TODAY)
    assert [(p.stem, k) for p, k in r.bad_dates] == [("wang-xiao", "contact_every")]
    assert r.stale == [] and r.never == []


@pytest.mark.parametrize("text, days", [
    ("", None), ("  ", None), ("30", 30), (" 7 ", 7), ("30天", 30), ("30 天", 30),
    ("30 days", 30), ("1 day", 1), ("90d", 90), ("3650", 3650)])
def test_parse_days(text, days):
    assert parse_days(text) == days and valid_days(text)


@pytest.mark.parametrize("text", ["0", "3651", "abc", "1e3", "-1", "30 weeks", "三十"])
def test_parse_days_refuses(text):
    with pytest.raises(ValueError):
        parse_days(text)
    assert not valid_days(text)


def test_open_tasks_named_by_person(people):
    r = reminders.build(people, TODAY)
    got = sorted((p.stem, t.text) for p, t in r.open_tasks)
    assert got == [
        ("alex-morgan", "把样地照片按编号整理好发给他"),
        ("chen-yu", "寄一份病虫害识别的论文清单"),
        ("chen-yu", "春节后发问候"),
        ("lena-fischer", "把简历按她说的改成一页"),
        ("wang-xiao", "下周发一份影像拼接脚本"),
    ]


def test_bad_dates_are_listed_not_ignored(lib_dir):
    path = lib_dir / "people" / "wang-xiao.md"
    path.write_text(path.read_text(encoding="utf-8").replace("last_contact: 2026-11-20",
                                                             "last_contact: 11/20/2026"),
                    encoding="utf-8")
    people = Library(lib_dir).scan().people
    for p in people:
        p.set("contact_every", "30")
    r = reminders.build(people, TODAY)
    assert [(p.stem, k) for p, k in r.bad_dates] == [("wang-xiao", "last_contact")]
    assert "wang-xiao" not in [p.stem for p in r.never]
    assert "wang-xiao" not in [s.person.stem for s in r.stale]


@pytest.mark.parametrize("name, stem", [
    ("Alex Morgan", "alex-morgan"),
    ("  José  Núñez ", "jose-nunez"),
    ("O'Brien, Pat", "o-brien-pat"),
    ("王晓", ""),
    ("Xiao 王", ""),
    ("!!!", ""),
])
def test_suggest_stem(name, stem):
    assert suggest_stem(name) == stem


@pytest.mark.parametrize("stem, ok", [
    ("xiao-wang", True), ("a1", True), ("Xiao", False), ("xiao--wang", False),
    ("-x", False), ("x.md", False), ("王晓", False), ("a" * 65, False), ("", False),
])
def test_is_valid_stem(stem, ok):
    assert is_valid_stem(stem) is ok


def test_no_network_code_outside_llm():
    """Security requirement 5: only llm/download.py may reach the network, and
    only llm/client.py may open a socket (an AF_UNIX one, to llama-server)."""
    src = Path(__file__).resolve().parents[1] / "src" / "forest"
    banned = ("import socket", "from socket", "urllib", "http.client", "requests", "ssl",
              "AF_INET", ".listen(", ".bind(")
    allowed = {"llm/download.py": {"urllib"},
               "llm/client.py": {"import socket", "http.client"}}
    for path in src.rglob("*.py"):
        rel = path.relative_to(src).as_posix()
        text = path.read_text(encoding="utf-8")
        for word in banned:
            if word in allowed.get(rel, ()):
                continue
            assert word not in text, f"{rel} mentions {word}"
    client = (src / "llm" / "client.py").read_text(encoding="utf-8")
    assert "AF_UNIX" in client and "create_connection" not in client


def _task(text, done=False):
    from forest.vault.body import Task
    return Task(0, "done" if done else "open", text, "- [ ] " + text)


@pytest.mark.parametrize("text,expected", [
    ("寄书（截止 2027-03-01）", ("过期 4 天", "overdue")),
    ("寄书（截止 2027-03-05）", ("今天截止", "today")),
    ("寄书（截止 2027-03-06）", ("明天截止", "soon")),
    ("寄书（截止 2027-03-12）", ("7 天后截止", "soon")),
    ("寄书（截止 2027-04-01）", ("4月1日截止", "neutral")),
    ("寄书（截止 2028-01-02）", ("2028-01-02 截止", "neutral")),
    ("寄书", ("", "")),
])
def test_promise_due_wording(text, expected):
    assert reminders.promise_due(_task(text), TODAY) == expected


def test_kept_promise_has_no_due_wording():
    assert reminders.promise_due(_task("寄书（截止 2027-03-01）", done=True), TODAY) == ("", "")


def test_promises_with_a_due_date_come_first(lib_dir):
    path = lib_dir / "people" / "wang-xiao.md"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "- [ ] 下周发一份影像拼接脚本", "- [ ] 下周发一份影像拼接脚本（截止 2027-03-09）"), encoding="utf-8")
    path = lib_dir / "people" / "lena-fischer.md"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "- [ ] 把简历按她说的改成一页", "- [ ] 把简历按她说的改成一页（截止 2027-03-06）"), encoding="utf-8")
    r = reminders.build(Library(lib_dir).scan().people, TODAY)
    titles = [t.title for _p, t in r.open_tasks]
    assert titles[:2] == ["把简历按她说的改成一页", "下周发一份影像拼接脚本"]
    assert len(titles) == 5


def test_follow_ups_in_both_directions_only_while_open(tmp_path):
    people = tmp_path / "people"
    people.mkdir()
    (people / "lena.md").write_text(
        "---\nname: Lena\n---\n\n## 待跟进事项\n### 我答应对方的\n- [ ] 发资料（截止 2027-03-10）\n"
        "- [-] 下周约饭（截止 2027-03-01）\n- [x] 推荐书\n"
        "### 对方答应我的\n- [ ] 介绍朋友（截止 2027-03-01）\n- [ ] 给反馈\n- [-] 确认时间\n",
        encoding="utf-8")
    r = reminders.build(Library(tmp_path).scan().people, TODAY)
    got = [(t.direction, t.title) for _p, t in r.open_tasks]
    assert got == [("theirs", "介绍朋友"), ("mine", "发资料"), ("theirs", "给反馈")]
    assert reminders.promise_due(r.open_tasks[0][1], TODAY) == ("过期 4 天", "overdue")


def test_cancelled_follow_up_has_no_due_wording():
    from forest.vault.body import Task
    t = Task(0, "cancelled", "约饭（截止 2027-03-01）", "- [-] 约饭（截止 2027-03-01）")
    assert reminders.promise_due(t, TODAY) == ("", "")
