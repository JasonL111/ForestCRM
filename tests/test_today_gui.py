"""The 「今天」 page: rows handled in place, written straight to the files.

All people are fictional (tests/fixtures/library)."""

from __future__ import annotations

import datetime as dt
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from forest import i18n  # noqa: E402
from forest.gui import today_view as tv  # noqa: E402
from test_gui import TODAY, app, diff_lines, lib, win  # noqa: E402,F401


def row(win, section, stem=None, title=None):
    for r in win.reminders_page.rows_in(section):
        if (stem is None or r.stem == stem) and (title is None or r.title.text() == title):
            return r
    raise AssertionError(f"no row {stem or title} in {section}")


def menu_texts(r):
    return [a.text() for a in r.menu.actions() if not a.isSeparator()]


def add_front(path, line):
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("\n---\n", f"\n{line}\n---\n", 1), encoding="utf-8")


def test_rows_offer_their_actions(win):
    r = row(win, "今天要联系", "chen-yu")
    assert r.button.text() == "记一次联系…"
    assert menu_texts(r) == ["推迟提醒", "忽略本次", "查看资料"]
    snooze = r.menu.actions()[0].menu()
    assert [a.text() for a in snooze.actions() if not a.isSeparator()] == [
        "明天（3/6）", "3 天以后（3/8）", "一周后（3/12）", "一个月后（4/4）", "选日期…"]
    task = row(win, "待办事项", "chen-yu", "寄一份病虫害识别的论文清单")
    assert task.button.text() == "标记完成" and menu_texts(task) == ["设截止日期", "标为已取消", "查看资料"]
    assert task.detail.text() == "我答应 陈雨"
    plan = row(win, "即将到来", "alex-morgan")
    later = [a.text() for a in plan.menu.actions()[0].menu().actions() if not a.isSeparator()]
    # Planned for 3/10 already: only later days are offered.
    assert later == ["一周后（3/12）", "一个月后（4/4）", "选日期…"]


def test_snooze_writes_next_contact_and_can_be_undone(win, lib):
    path = lib / "people" / "chen-yu.md"
    before = path.read_bytes()
    row(win, "今天要联系", "chen-yu").trigger(tv.SNOOZE, dt.date(2027, 3, 8))
    assert diff_lines(before, path.read_bytes()) == ["-next_contact: 2027-03-01", "+next_contact: 2027-03-08"]
    assert win.current is None and win.content.currentWidget() is win.reminders_page
    assert [c.person.stem for c in win.reminders.contacts] == []
    assert row(win, "即将到来", "chen-yu").detail.text() == "约好联系 · 春节后问候"
    page = win.reminders_page
    assert not page.undo_bar.isHidden() and page.undo_label.text() == "2027-03-08 再提醒你联系 陈雨"
    page.undo_button.click()
    assert path.read_bytes() == before
    assert page.undo_bar.isHidden()
    assert [c.person.stem for c in win.reminders.contacts] == ["chen-yu"]


def test_snooze_to_a_chosen_day(win, lib):
    path = lib / "people" / "chen-yu.md"
    win.prompter.queue("postpone", dt.date(2027, 4, 1))
    row(win, "今天要联系", "chen-yu").trigger(tv.SNOOZE, None)
    assert win.prompter.asked[-1] == ("postpone", dt.date(2027, 3, 6), dt.date(2027, 3, 6))
    assert "next_contact: 2027-04-01" in path.read_text(encoding="utf-8")
    # Cancelling the dialog writes nothing.
    before = path.read_bytes()
    row(win, "待办事项", "chen-yu", "春节后发问候").trigger(tv.SNOOZE, None)
    assert path.read_bytes() == before


def test_log_contact_in_place(win, lib):
    path = lib / "people" / "chen-yu.md"
    before = path.read_bytes()
    win.prompter.queue("contact", (TODAY, "微信", "拜了晚年"))
    row(win, "今天要联系", "chen-yu").button.click()
    assert win.prompter.contact_name == "陈雨"
    assert diff_lines(before, path.read_bytes()) == [
        "-last_contact: 2026-12-28", "-next_contact: 2027-03-01", "-next_reason: 春节后问候",
        "+last_contact: 2027-03-05", "+next_contact:", "+next_reason:",
        "+- 2027-03-05 微信 拜了晚年"]
    assert win.current is None
    assert "今天要联系" not in win.reminders_page.section_titles()     # nothing left in it
    recent = row(win, "最近互动", "chen-yu")
    assert recent.detail.text() == "微信 拜了晚年" and recent.pill.text() == "今天"
    assert recent.button is None and menu_texts(recent) == ["记一次联系…", "记一次往来…", "查看资料"]


def test_skip_plans_the_next_round(win, lib):
    path = lib / "people" / "wang-xiao.md"
    add_front(path, "contact_every: 30")
    win.rescan()
    r = row(win, "好久不见", "wang-xiao")
    assert r.pill.text() == "过期 75 天"
    before = path.read_bytes()
    r.trigger(tv.SKIP)
    assert diff_lines(before, path.read_bytes()) == ["-next_contact:", "+next_contact: 2027-04-04"]
    assert win.reminders.quiet == []
    assert win.reminders_page.undo_label.text() == "这次不再提醒你联系 王晓，下次提醒在 2027-04-04"


def test_skip_a_planned_contact_ahead(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    row(win, "即将到来", "alex-morgan").trigger(tv.SKIP)
    assert diff_lines(before, path.read_bytes()) == [
        "-next_contact: 2027-03-10", "-next_reason: 期中后去 office hour", "+next_contact:", "+next_reason:"]


def test_tasks_done_and_postponed(win, lib):
    path = lib / "people" / "chen-yu.md"
    before = path.read_bytes()
    row(win, "待办事项", "chen-yu", "寄一份病虫害识别的论文清单").button.click()
    assert diff_lines(before, path.read_bytes()) == ["-- [ ] 寄一份病虫害识别的论文清单",
                                                     "+- [x] 寄一份病虫害识别的论文清单"]
    assert win.reminders_page.section_count("待办事项") == 4
    before = path.read_bytes()
    row(win, "待办事项", "chen-yu", "春节后发问候").trigger(tv.SNOOZE, dt.date(2027, 3, 6))
    assert diff_lines(before, path.read_bytes()) == ["-- [ ] 春节后发问候", "+- [ ] 春节后发问候（截止 2027-03-06）"]
    assert row(win, "待办事项", "chen-yu", "春节后发问候").pill.text() == "明天截止"
    # Postponing again keeps the date it was first due, as the profile does.
    before = path.read_bytes()
    row(win, "待办事项", "chen-yu", "春节后发问候").trigger(tv.SNOOZE, dt.date(2027, 3, 12))
    assert diff_lines(before, path.read_bytes()) == [
        "-- [ ] 春节后发问候（截止 2027-03-06）", "+- [ ] 春节后发问候（截止 2027-03-12，原定 2027-03-06）"]
    before = path.read_bytes()
    row(win, "待办事项", "chen-yu", "春节后发问候").trigger(tv.CANCEL)
    assert diff_lines(before, path.read_bytes()) == [
        "-- [ ] 春节后发问候（截止 2027-03-12，原定 2027-03-06）",
        "+- [-] 春节后发问候（截止 2027-03-12，原定 2027-03-06）"]
    assert win.reminders_page.undo_label.text() == "「春节后发问候」已取消"
    assert win.reminders_page.section_count("待办事项") == 3


def test_their_promises_are_listed_too(win, lib):
    path = lib / "people" / "lena-fischer.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("- [ ] 把简历按她说的改成一页\n",
                                 "- [ ] 把简历按她说的改成一页\n\n### 对方答应我的\n- [ ] 介绍她的导师（截止 2027-03-04）\n"),
                    encoding="utf-8")
    win.rescan()
    r = row(win, "待办事项", "lena-fischer", "介绍她的导师")
    assert r.detail.text() == "Lena Fischer 答应我" and r.pill.text() == "过期 1 天"


def test_birthday_done_and_contact(win, lib):
    path = lib / "people" / "lena-fischer.md"
    add_front(path, "birthday: 2007-03-08")
    path2 = lib / "people" / "alex-morgan.md"
    add_front(path2, "birthday: 1988-03-07")
    win.rescan()
    r = row(win, "即将到来", "lena-fischer", "Lena Fischer 的生日")
    assert r.button.text() == "标记完成" and menu_texts(r) == ["记一次联系…", "记一次往来…", "忽略本次", "查看资料"]
    before = path.read_bytes()
    r.button.click()
    assert diff_lines(before, path.read_bytes()) == ["+dates_done: [2027-03-08 生日]"]
    assert win.reminders_page.undo_label.text() == "Lena Fischer 的生日已标记完成"
    # Wishing Alex a happy birthday logs the contact and takes care of the day.
    before = path2.read_bytes()
    win.prompter.queue("contact", (TODAY, "生日", "发了祝福"))
    row(win, "即将到来", "alex-morgan", "Alex Morgan 的生日").trigger(tv.CONTACT)
    assert win.prompter.asked[-1] == ("contact", TODAY, "生日")
    diff = diff_lines(before, path2.read_bytes())
    assert "+dates_done: [2027-03-07 生日]" in diff and "+- 2027-03-05 生日 发了祝福" in diff
    titles = [r.title.text() for r in win.reminders_page.rows_in("即将到来")]
    assert "Alex Morgan 的生日" not in titles and "Lena Fischer 的生日" not in titles


def test_exchanges_count_as_recent(win, lib):
    path = lib / "people" / "wang-xiao.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("|---|---|---|---|---|\n",
                                 "|---|---|---|---|---|\n| 2027-03-02 | 请客 | 火锅 | 答辩后 | |\n"
                                 "| 2027-03-09 | 送礼 | 还没送的书 | | |\n", 1), encoding="utf-8")
    win.rescan()
    r = row(win, "最近互动", "wang-xiao")
    # The future row is not counted; 上次联系 stays as written.
    assert r.detail.text() == "请客 · 火锅" and r.pill.text() == "3 天前"
    assert row(win, "待办事项", "wang-xiao").detail.text() == "我答应 王晓"
    assert "last_contact: 2026-11-20" in path.read_text(encoding="utf-8")


def test_gift_for_a_birthday(win, lib):
    path = lib / "people" / "lena-fischer.md"
    add_front(path, "birthday: 2007-03-08")
    win.rescan()
    win.prompter.queue("exchange", (TODAY, "送礼", "一本书", "生日", "", ""))
    before = path.read_bytes()
    row(win, "即将到来", "lena-fischer", "Lena Fischer 的生日").trigger(tv.EXCHANGE)
    assert win.prompter.asked[-1] == ("exchange", TODAY)
    diff = diff_lines(before, path.read_bytes())
    assert "+dates_done: [2027-03-08 生日]" in diff
    assert "+| 2027-03-05 | 送礼 | 一本书 | 生日 |  |" in diff
    assert win.reminders_page.undo_label.text() == "已记在 Lena Fischer 的人情往来里"
    assert row(win, "最近互动", "lena-fischer").detail.text() == "送礼 · 一本书"
    # Cancelling the dialog writes nothing.
    before = path.read_bytes()
    row(win, "最近互动", "lena-fischer").trigger(tv.EXCHANGE)
    assert path.read_bytes() == before


def test_quick_note(win, lib):
    q = win.reminders_page.quick
    assert not q.button.isEnabled()
    q.person.setEditText("陈")
    q.text.setText("电话 聊了实习")
    assert q.stem() == "chen-yu" and q.button.isEnabled()
    path = lib / "people" / "chen-yu.md"
    before = path.read_bytes()
    q.button.click()
    diff = diff_lines(before, path.read_bytes())
    assert "+- 2027-03-05 电话 聊了实习" in diff and "+last_contact: 2027-03-05" in diff
    assert q.text.text() == "" and q.person.currentText() == ""

    q.person.setEditText("Lena Fischer")
    q.kind.buttons[1].click()
    assert q.text.placeholderText() == "要做什么？"
    q.text.setText("寄推荐信")
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    q.text.returnPressed.emit()
    assert diff_lines(before, path.read_bytes()) == ["+- [ ] 寄推荐信"]
    assert win.reminders_page.undo_label.text() == "已加到 Lena Fischer 的待办事项"
    # A name that fits nobody, or more than one person, can't be used.
    q.person.setEditText("a")
    assert q.stem() is None


def test_undo_is_refused_after_another_change(win, lib):
    path = lib / "people" / "chen-yu.md"
    row(win, "今天要联系", "chen-yu").trigger(tv.SNOOZE, dt.date(2027, 3, 8))
    path.write_text(path.read_text(encoding="utf-8") + "\n手改了一行\n", encoding="utf-8")
    after = path.read_bytes()
    assert not win.undo_today()
    assert win.prompter.asked[-1] == ("info", "没能撤销")
    assert path.read_bytes() == after


def test_stale_task_is_not_changed(win, lib):
    path = lib / "people" / "chen-yu.md"
    r = row(win, "待办事项", "chen-yu", "寄一份病虫害识别的论文清单")
    # Changed in a text editor after the page was drawn.
    path.write_text(path.read_text(encoding="utf-8").replace("寄一份病虫害识别的论文清单", "寄论文清单"),
                    encoding="utf-8")
    before = path.read_bytes()
    r.button.click()
    assert win.prompter.asked[-1] == ("info", "没能修改")
    assert path.read_bytes() == before


def test_read_only_people_can_only_be_opened(win):
    win.people["chen-yu"].read_only_reason = "test"
    win.refresh_reminders()
    r = row(win, "今天要联系", "chen-yu")
    # Nothing to do but open it: a 查看资料 button, no one-item ⋯ menu.
    assert r.main_action == tv.OPEN and r.menu_button.isHidden() and menu_texts(r) == ["查看资料"]
    assert not win.today_action(tv.SKIP, win.reminders.contacts[0])


def test_today_in_english(app, lib, tmp_path, monkeypatch):
    from forest import settings as settings_mod
    from forest.gui.main_window import MainWindow
    from test_gui import FakePrompter
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    i18n.set_language(i18n.EN_)
    w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "cfg" / "s.json",
                   prompter=FakePrompter(), today=lambda: TODAY)
    try:
        assert w.open_library(lib)
        assert w.nav_reminders.text_label.text() == "Today"
        assert w.reminders_page.section_titles() == [
            "Get in Touch Today", "Coming Up", "To-Do", "Long Time No See", "Quick Note"]
        assert [w.reminders_page.section_count(t) for t in ("Get in Touch Today", "Coming Up", "To-Do")] == [1, 2, 5]
        r = w.reminders_page.rows[0]
        assert r.button.text() == "Log Contact…"
        assert menu_texts(r) == ["Remind Me Later", "Skip This Time", "View Profile"]
    finally:
        w.close()
        w.deleteLater()
        i18n.set_language("zh")
