"""Disposable GTK assertions: PYTHONPATH=src python3 tests/gnome_today_settings_smoke.py."""
from datetime import date
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from time import monotonic, sleep
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk

from forest import i18n
from forest.gnome.preferences import PreviewPreferences
from forest.gnome.today_view import TodayView, _date_label
from forest.today import CYCLE, PLANNED, ContactItem


def verify_large_today(language, title, name, expected_date):
    """Measure and activate a localized Today task on a mapped large-text window."""
    opened = []
    day = date(2027, 1, 1)
    person = SimpleNamespace(name=name, stem=f"fictional-{language}")
    task = SimpleNamespace(title=title, due=date(2027, 1, 2))
    summary = SimpleNamespace(empty=lambda: False, contacts=[], upcoming=[],
                              tasks=[(person, task)], quiet=[], recent=[], bad_fields=[])
    today = TodayView(opened.append, lambda: None, ui_language=language)
    today.render(day, summary)
    window = Adw.Window(default_width=430, default_height=680)
    window.set_content(today)
    settings = window.get_settings()
    old_dpi = settings.get_property("gtk-xft-dpi")
    try:
        settings.set_property("gtk-xft-dpi", round((old_dpi if old_dpi > 0 else 96 * 1024) * 1.5))
        window.present()
        row = next(action_rows(today.groups))
        end = monotonic() + 3
        context = GLib.MainContext.default()
        while monotonic() < end and not (row.get_mapped() and row.get_width() > 0):
            context.iteration(False)
            sleep(0.01)
        width = window.get_width()
        assert 0 < width <= 430, f"Today {language} window at 150%: {width}px, expected <=430px"
        found, bounds = row.compute_bounds(window)
        assert found and row.get_mapped(), f"Today {language} task row did not map at {width}px/150%"
        assert bounds.get_x() >= -1 and bounds.get_x() + bounds.get_width() <= width + 1, (
            f"Today {language} task row: x={bounds.get_x()}px, width={bounds.get_width()}px, "
            f"window={width}px at 150%"
        )
        assert row.get_title() == title
        assert row.get_subtitle() == f"{name} · {expected_date}"
        checked = set()
        for label in (child for child in descendants(row) if isinstance(child, Gtk.Label)):
            text = label.get_text()
            if text in (row.get_title(), row.get_subtitle()):
                checked.add(text)
                assert not label.get_layout().is_ellipsized(), (
                    f"Today {language} {'action' if text == title else 'contact/date'} "
                    f"label ellipsized at {label.get_width()}px within {width}px/150%"
                )
        assert checked == {row.get_title(), row.get_subtitle()}, (
            f"Today {language} did not expose both native labels at {width}px/150%"
        )
        # Use the window's Tab focus chain, then activate the focused native row.
        for _ in range(12):
            if window.get_focus() is row:
                break
            if not window.child_focus(Gtk.DirectionType.TAB_FORWARD):
                break
        assert window.get_focus() is row, (
            f"Today {language} task unreachable at {width}px/150%, focus={window.get_focus()!r}"
        )
        window.emit("activate-focus")
        assert opened == [person.stem], f"Today {language} focused task opened {opened!r}"
    finally:
        window.destroy()
        settings.set_property("gtk-xft-dpi", old_dpi)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def action_rows(widget):
    return (child for child in descendants(widget) if isinstance(child, Adw.ActionRow))


def main():
    Adw.init()
    opened, searches, languages, horizons = [], [], [], []
    today = TodayView(opened.append, lambda: searches.append(True))
    now = date(2026, 12, 31)
    assert _date_label(now, None) == ""
    assert _date_label(now, now) == "Today"
    assert _date_label(now, date(2027, 1, 1)) == "Tomorrow"
    later = date(2027, 1, 2)
    assert _date_label(now, later) == "Jan 2, 2027"
    assert _date_label(now, now, ui_language="zh") == "\u4eca\u5929"

    today.render(now)
    assert today.get_visible_child_name() == "status"
    assert today.find_button.get_visible()
    today.find_button.emit("clicked")
    assert searches == [True]
    person = SimpleNamespace(name="River <Test>", stem="test")
    teammate = SimpleNamespace(name="Mina Park", stem="mina")
    reminder = ContactItem(person, PLANNED, now, 0, "  Confirm volunteers <draft>  ")
    recurring = ContactItem(teammate, CYCLE, now, 0)
    reasonless = ContactItem(person, PLANNED, now, 0, "  ")
    task = SimpleNamespace(title="Send the workshop date <draft>", due=date(2027, 1, 1))
    event = SimpleNamespace(person=teammate, title="Design workshop", kind="date", date=later)
    summary = SimpleNamespace(empty=lambda: False, contacts=[reminder, recurring, reasonless], upcoming=[event],
                              tasks=[(teammate, task)], quiet=[], recent=[], bad_fields=[])
    today.render(now, summary)
    assert today.get_visible_child_name() == "summary"
    heading = today.groups.get_first_child().get_first_child()
    assert heading.get_text() == "Thursday, December 31"
    assert heading.get_accessible_role() == Gtk.AccessibleRole.HEADING
    contact_group = today.groups.get_first_child().get_next_sibling()
    assert contact_group.get_title() == "Get in Touch Today"
    task_group = contact_group.get_next_sibling()

    def action_row(widget):
        return next(action_rows(widget))

    row, generic, blank_reason = action_rows(contact_group)
    assert row.get_title() == "Confirm volunteers <draft>" and not row.get_use_markup()
    assert row.get_subtitle() == "River <Test> · Today"
    assert generic.get_title() == teammate.name
    assert blank_reason.get_title() == person.name
    assert generic.get_subtitle() == blank_reason.get_subtitle() == "Contact reminder · Today"
    assert row.get_activatable()
    row.emit("activated")
    generic.activate()
    assert opened == ["test", "mina"]
    task_row = action_row(task_group)
    assert task_row.get_title() == task.title and not task_row.get_use_markup()
    assert task_row.get_subtitle() == "Mina Park · Tomorrow"
    task_row.activate()
    event_row = action_row(task_group.get_next_sibling())
    assert event_row.get_title() == event.title
    assert event_row.get_subtitle() == "Mina Park · Jan 2, 2027"
    event_row.activate()
    assert opened == ["test", "mina", "mina", "mina"]
    today.render(now, locked=True)
    assert not today.find_button.get_visible() and today.groups.get_first_child() is None
    assert today.status.get_title() == "Library Locked"
    today.render(now, unavailable=True)
    assert not today.find_button.get_visible() and today.status.get_title() == "Could Not Read Today"

    preferences = PreviewPreferences(language=0, due_days=7, set_language=languages.append,
                                     set_due_days=horizons.append)
    assert preferences.get_search_enabled()
    assert preferences.get_visible_page_name() == "general"
    assert preferences.language.get_use_subtitle()
    with TemporaryDirectory() as tmp, patch.dict("os.environ", {"XDG_CONFIG_HOME": tmp}):
        preferences.language.set_selected(2)
        preferences.due.set_value(14)
    assert languages == [2] and horizons == [14]
    before = i18n.language()
    chinese = TodayView(opened.append, lambda: None, ui_language="zh")
    chinese.render(now, summary)
    chinese_contacts = chinese.groups.get_first_child().get_next_sibling()
    chinese_specific, chinese_generic, _ = action_rows(chinese_contacts)
    assert chinese_specific.get_title() == row.get_title()
    assert chinese_specific.get_subtitle() == "River <Test> · 今天"
    assert chinese_generic.get_title() == teammate.name
    assert chinese_generic.get_subtitle() == "联系提醒 · 今天"
    chinese_task = action_row(chinese_contacts.get_next_sibling())
    assert chinese_task.get_title() == task.title
    assert chinese_task.get_subtitle() == "Mina Park · 明天"
    # The actual native row must remain measurable at a narrow content width.
    assert chinese_task.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= 300
    chinese.render(now, locked=True)
    assert chinese.status.get_title() == "\u8d44\u6599\u5e93\u5df2\u9501\u5b9a"
    in_chinese = PreviewPreferences(language=2, due_days=7, set_language=languages.append,
                                    set_due_days=horizons.append, ui_language="zh")
    assert in_chinese.get_title() == "设置"
    assert i18n.language() == before
    verify_large_today(
        "en", "Send the updated neighborhood seed exchange workshop schedule and volunteer briefing",
        "Alex Rivera from the community archives and neighborhood history project", "Tomorrow",
    )
    verify_large_today(
        "zh", "发出社区历史档案口述采访志愿者协调会的更新通知并提前确认出席名单和交通安排",
        "社区口述历史和公共档案数字化计划联络人林晓雨", "明天",
    )
    print("Today and preview preferences smoke passed")


if __name__ == "__main__":
    main()
