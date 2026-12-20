"""The "time to get in touch" view.  Pure functions, no model involved."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from . import important_dates as dates
from .i18n import tr, tr_noop, trn
from .vault.body import Task
from .vault.person import CONTACT_EVERY, DATE_FIELDS, BadField, Person

DEFAULT_DUE_DAYS = 7


@dataclass(frozen=True)
class Due:
    person: Person
    date: dt.date
    reason: str
    days: int          # negative means overdue

    @property
    def overdue(self) -> bool:
        return self.days < 0


@dataclass(frozen=True)
class Stale:
    person: Person
    last: dt.date
    days: int          # since the last contact
    every: int         # the person's 联系频率

    @property
    def over(self) -> int:
        """Days past the person's own interval."""
        return self.days - self.every


@dataclass(frozen=True)
class DateReminder:
    person: Person
    date: dt.date
    title: str
    days: int


@dataclass(frozen=True)
class Reminders:
    due: list[Due]
    stale: list[Stale]
    never: list[Person]
    open_tasks: list[tuple[Person, Task]]
    bad_dates: list[tuple[Person, str]]     # (person, key): dates and 联系频率
    important: list[DateReminder] = field(default_factory=list)


# Month names for promise due dates ("3月5日截止" / "Due Mar 5").
MONTHS = (tr_noop("1月"), tr_noop("2月"), tr_noop("3月"), tr_noop("4月"), tr_noop("5月"), tr_noop("6月"),
          tr_noop("7月"), tr_noop("8月"), tr_noop("9月"), tr_noop("10月"), tr_noop("11月"), tr_noop("12月"))


def promise_due(task: Task, today: dt.date, due_days: int = DEFAULT_DUE_DAYS) -> tuple[str, str]:
    """Wording and tone for an open follow-up's due date: ``("", "")`` when it
    has none or is done or cancelled.  Within ``due_days`` it reads as soon; further out it
    is just the date."""
    if not task.is_open or task.due is None:
        return "", ""
    days = (task.due - today).days
    if days < 0:
        return trn("过期 {n} 天", -days), "overdue"
    if days == 0:
        return tr("今天截止"), "today"
    if days == 1:
        return tr("明天截止"), "soon"
    if days <= due_days:
        return trn("{n} 天后截止", days), "soon"
    if task.due.year == today.year:
        return tr("{month}{day}日截止", month=tr(MONTHS[task.due.month - 1]), day=task.due.day), "neutral"
    return tr("{date} 截止", date=task.due.isoformat()), "neutral"


def _safe_date(p: Person, key: str, bad: list[tuple[Person, str]]) -> dt.date | None:
    try:
        return p.date(key)
    except BadField:
        bad.append((p, key))
        return None


def _safe_every(p: Person, bad: list[tuple[Person, str]]) -> int | None:
    try:
        return p.contact_every()
    except BadField:
        bad.append((p, CONTACT_EVERY))
        return None


def build(people: list[Person], today: dt.date, due_days: int = DEFAULT_DUE_DAYS) -> Reminders:
    """What the 提醒 page lists.  Only people whose profile sets a 联系频率
    (``contact_every``) are checked for 很久没联系 and 还没有联系记录;
    everyone else is never reminded to get in touch."""
    due: list[Due] = []
    stale: list[Stale] = []
    never: list[Person] = []
    tasks: list[tuple[Person, Task]] = []
    bad: list[tuple[Person, str]] = []
    important: list[DateReminder] = []
    for p in people:
        important.extend(_important_for(p, today))
        contact_dates = {k: _safe_date(p, k, bad) for k in DATE_FIELDS}
        nxt = contact_dates["next_contact"]
        if nxt is not None and (nxt - today).days <= due_days:
            due.append(Due(p, nxt, p.field("next_reason"), (nxt - today).days))
        last = contact_dates["last_contact"]
        every = _safe_every(p, bad)
        if every is not None:
            if last is None:
                if ("last_contact", p) not in [(k, q) for q, k in bad]:
                    never.append(p)
            elif (today - last).days > every:
                stale.append(Stale(p, last, (today - last).days, every))
        for t in p.tasks():
            if t.is_open:
                tasks.append((p, t))
    due.sort(key=lambda d: (d.date, d.person.name.casefold()))
    # Furthest past their own interval first.
    stale.sort(key=lambda s: (-s.over, -s.days, s.person.name.casefold()))
    never.sort(key=lambda p: p.name.casefold())
    # Follow-ups with a due date first, soonest first; the rest keep their order.
    tasks.sort(key=lambda pt: (pt[1].due is None, pt[1].due or today))
    important.sort(key=lambda d: (d.date, d.person.name.casefold(), d.title.casefold()))
    return Reminders(due, stale, never, tasks, bad, important)


def _important_for(p: Person, today: dt.date) -> list[DateReminder]:
    entries = [entry for raw in dates.records(p.doc.get(dates.KEY))
               if (entry := dates.ImportantDate.decode(raw)) is not None]
    birth = dates.full_date(p.field("birthday"))
    if birth is not None and birth <= today:
        entries.insert(0, dates.ImportantDate(tr("生日"), birth, "yearly", dates.BIRTHDAY_LEAD))
    reminders = []
    for entry in entries:
        day = entry.occurrence(today)
        if day is not None and (days := (day - today).days) <= entry.lead:
            reminders.append(DateReminder(p, day, entry.title, days))
    return reminders
