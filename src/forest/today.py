"""The 「今天」 page: what to do about people today.  Pure functions, no model.

Sections, all computed from the person files:

* 今天要联系 — people to get in touch with today: a 下次联系 (``next_contact``)
  that is today or already past, or a 联系频率 (``contact_every``) that runs
  out exactly today (last contact + N days = today).
* 即将到来 — the next days: birthdays and 重要日期 within their own lead
  (seven days for a birthday), and 下次联系 dates within the 提前列出 days (设置 › 提醒).
* 待办事项 — open follow-ups (待跟进事项) both ways, due ones first.
* 好久不见 — people past their 联系频率: the last contact was more than N
  days ago, or there is none yet.  A 下次联系 date still ahead means a
  contact is already planned, so such a person is not listed here.
* 最近互动 — people contacted in the last ``RECENT_DAYS`` days, by 上次联系
  or a newer row of 人情往来 (which shows instead of the 往来记录 line).

Handling an item writes plain, readable values into the person's file:

* 推迟提醒 sets ``next_contact`` to the chosen day (the reason is kept), so
  the person comes back under 今天要联系 on that day.
* 忽略本次 drops a due 下次联系 (``next_contact`` and ``next_reason`` are
  emptied); for someone with a 联系频率 it plans the next reminder one full
  interval from today instead (``next_contact: <today + N>``).
* 标记完成 / 忽略本次 on a birthday or 重要日期 adds that day to
  ``dates_done`` / ``dates_skipped`` (``[2027-03-12 生日]``), which hides that
  one occurrence; past entries are pruned when the list is next written.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from . import important_dates as dates
from .reminders import DEFAULT_DUE_DAYS, _safe_date, _safe_every
from .vault import body as bodyops
from .vault.body import Exchange, Task
from .vault.person import DATE_FIELDS, Person

RECENT_DAYS = 14
RECENT_MAX = 8
POSTPONE_DAYS = (1, 3, 7, 30)

DATES_DONE = "dates_done"
DATES_SKIPPED = "dates_skipped"
DATE_MARK_FIELDS = (DATES_DONE, DATES_SKIPPED)
# How a birthday is named in dates_done / dates_skipped, whatever the
# interface language, so a mark keeps working after switching language.
BIRTHDAY_MARK = "生日"

# Why someone is listed under 今天 or 好久不见.
PLANNED = "planned"   # a 下次联系 date
CYCLE = "cycle"       # the 联系频率 ran out
NEVER = "never"       # a 联系频率, but no contact logged yet


@dataclass(frozen=True)
class ContactItem:
    person: Person
    kind: str                 # PLANNED, CYCLE or NEVER
    date: dt.date | None      # the planned day, or the day the 联系频率 ran out
    days: int                 # date - today: 0 today, negative when past
    reason: str = ""
    last: dt.date | None = None
    every: int | None = None


@dataclass(frozen=True)
class Upcoming:
    person: Person
    date: dt.date
    days: int                 # 0 = today
    title: str                # the 重要日期's title; "" for a birthday or a plan
    kind: str                 # "birthday", "date" or PLANNED
    reason: str = ""          # a plan's 理由

    @property
    def mark(self) -> str:
        """How this occurrence is written in dates_done / dates_skipped."""
        name = BIRTHDAY_MARK if self.kind == "birthday" else self.title
        return " ".join(f"{self.date.isoformat()} {name}".split())


@dataclass(frozen=True)
class Recent:
    person: Person
    last: dt.date
    days: int                 # days ago
    entry: str                # the newest line of 往来记录, without its date
    exchange: Exchange | None = None   # a newer row of 人情往来, shown instead


@dataclass(frozen=True)
class Today:
    today: dt.date
    contacts: list[ContactItem]
    upcoming: list[Upcoming]
    tasks: list[tuple[Person, Task]]
    quiet: list[ContactItem]
    recent: list[Recent]
    bad_fields: list[tuple[Person, str]] = field(default_factory=list)

    def badge(self) -> int:
        """What the sidebar's 今天 count shows: things for today."""
        due_tasks = sum(1 for _, t in self.tasks if t.due is not None and t.due <= self.today)
        return len(self.contacts) + sum(1 for u in self.upcoming if u.days == 0) + due_tasks

    def empty(self) -> bool:
        return not (self.contacts or self.upcoming or self.tasks or self.quiet or self.recent)


# ------------------------------------------------------------------ reading
def marks(person: Person, key: str) -> list[str]:
    """Entries of dates_done / dates_skipped, as written."""
    v = person.doc.get(key)
    if isinstance(v, list):
        return [s.strip() for s in v if s.strip()]
    return [v.strip()] if isinstance(v, str) and v.strip() else []


def _marked(person: Person) -> set[str]:
    return {" ".join(m.split()) for k in DATE_MARK_FIELDS for m in marks(person, k)}


def _dates_for(p: Person, today: dt.date) -> list[Upcoming]:
    entries = [(entry, "date") for raw in dates.records(p.doc.get(dates.KEY))
               if (entry := dates.ImportantDate.decode(raw)) is not None]
    birth = dates.full_date(p.field("birthday"))
    if birth is not None and birth <= today:
        entries.insert(0, (dates.ImportantDate(BIRTHDAY_MARK, birth, "yearly", dates.BIRTHDAY_LEAD),
                           "birthday"))
    done = _marked(p)
    out = []
    for entry, kind in entries:
        day = entry.occurrence(today)
        if day is None or (days := (day - today).days) > entry.lead:
            continue
        item = Upcoming(p, day, days, "" if kind == "birthday" else entry.title, kind)
        if item.mark not in done:
            out.append(item)
    return out


def latest_entry(person: Person) -> str:
    """First entry for last_contact. Backdated entries can precede it."""
    last = _safe_date(person, "last_contact", [])
    if last is None:
        return ""
    text = bodyops.section_text(person.body, bodyops.CONTACTS) or ""
    for line in text.splitlines():
        s = line.strip().lstrip("-*+").strip()
        if not s:
            continue
        head, _, rest = s.partition(" ")
        try:
            if dt.date.fromisoformat(head) != last:
                continue
        except ValueError:
            continue
        return rest.strip()
    return ""


def latest_exchange(person: Person, today: dt.date) -> Exchange | None:
    """The newest dated row of 人情往来 that is not in the future, or None."""
    rows = [e for e in person.exchanges() if e.day is not None and e.day <= today]
    return max(rows, key=lambda e: e.day, default=None)


def build(people: list[Person], today: dt.date, due_days: int = DEFAULT_DUE_DAYS) -> Today:
    contacts: list[ContactItem] = []
    upcoming: list[Upcoming] = []
    tasks: list[tuple[Person, Task]] = []
    quiet: list[ContactItem] = []
    recent: list[Recent] = []
    bad: list[tuple[Person, str]] = []
    for p in people:
        upcoming.extend(_dates_for(p, today))
        when = {k: _safe_date(p, k, bad) for k in DATE_FIELDS}
        every = _safe_every(p, bad)
        nxt, last = when["next_contact"], when["last_contact"]
        reason = p.field("next_reason")
        listed = False
        if nxt is not None:
            days = (nxt - today).days
            if days <= 0:
                contacts.append(ContactItem(p, PLANNED, nxt, days, reason, last, every))
                listed = True
            elif days <= due_days:
                upcoming.append(Upcoming(p, nxt, days, "", PLANNED, reason))
        planned_ahead = nxt is not None and nxt > today
        last_bad = any(q is p and k == "last_contact" for q, k in bad)
        if every is not None and not listed and not planned_ahead and not last_bad:
            if last is None:
                quiet.append(ContactItem(p, NEVER, None, 0, "", None, every))
            elif every > (dt.date.max - last).days:
                bad.append((p, "last_contact"))
            elif (days := every - (today - last).days) <= 0:
                ends = last + dt.timedelta(days=every)
                target = contacts if days == 0 else quiet
                target.append(ContactItem(p, CYCLE, ends, days, "", last, every))
        # 最近互动 counts 人情往来 too (a dinner, a gift, a favour), though an
        # exchange does not change 上次联系 and so not 今天 or 好久不见.
        ex = latest_exchange(p, today)
        if ex is not None and (last is None or ex.day > last):
            seen, entry = ex.day, ""
        else:
            seen, entry, ex = last, "", None
        if seen is not None and 0 <= (today - seen).days <= RECENT_DAYS:
            recent.append(Recent(p, seen, (today - seen).days,
                                 latest_entry(p) if ex is None else entry, ex))
        for t in p.tasks():
            if t.is_open:
                tasks.append((p, t))
    name = lambda p: p.name.casefold()   # noqa: E731
    contacts.sort(key=lambda c: (c.days, name(c.person)))
    upcoming.sort(key=lambda u: (u.date, u.kind == PLANNED, name(u.person), u.title.casefold()))
    tasks.sort(key=lambda pt: (pt[1].due is None, pt[1].due or today))
    # Furthest past their 联系频率 first; never contacted at the end.
    quiet.sort(key=lambda c: (c.kind == NEVER, c.days, name(c.person)))
    recent.sort(key=lambda r: (r.days, name(r.person)))
    return Today(today, contacts, upcoming, tasks, quiet, recent[:RECENT_MAX], bad)


# ------------------------------------------------------------------ writing
class NotEditable(ValueError):
    """The field is written in a form the line editor won't touch."""


def _set(person: Person, key: str, value) -> None:
    if not person.doc.is_editable(key):
        raise NotEditable(key)
    person.set(key, value)


def postpone_contact(person: Person, day: dt.date) -> None:
    """推迟提醒: be reminded on ``day`` instead (the 理由 stays)."""
    _set(person, "next_contact", day.isoformat())


def drop_plan(person: Person) -> None:
    """Forget the 下次联系 and its 理由."""
    for k in ("next_contact", "next_reason"):
        if person.doc.has(k) and person.field(k):
            _set(person, k, "")


def skip_contact(person: Person, today: dt.date) -> dt.date | None:
    """忽略本次.  A due 下次联系 is dropped.  Someone already past their
    联系频率 gets the next reminder one full interval from today.  Returns
    that day, or None when nothing new is planned."""
    every = person.contact_every()
    nxt = person.date("next_contact")
    if nxt is not None and nxt <= today:
        drop_plan(person)
    if every is None:
        return None
    last = person.date("last_contact")
    if last is not None and (today - last).days < every:
        return None                    # the 联系频率 will bring them back
    day = today + dt.timedelta(days=every)
    _set(person, "next_contact", day.isoformat())
    return day


def mark_date(person: Person, item: Upcoming, key: str, today: dt.date) -> None:
    """Add ``item`` to dates_done or dates_skipped, dropping past entries."""
    if key not in DATE_MARK_FIELDS:
        raise ValueError(key)
    kept = []
    for m in marks(person, key):
        try:
            if dt.date.fromisoformat(m.split()[0]) < today:
                continue
        except (ValueError, IndexError):
            pass                       # not ours: leave it as it is
        kept.append(m)
    if item.mark not in {" ".join(m.split()) for m in kept}:
        kept.append(item.mark)
    _set(person, key, kept)


def record_contact(person: Person, day: dt.date, occasion: str = "", content: str = "") -> bool:
    """记录联系: a line in 往来记录, last_contact, and a due 下次联系 cleared.
    Returns False when 下次联系 is written in a form that couldn't be cleared."""
    person.record_contact(day, occasion, content)
    return person.clear_due_next_contact(day) is not None
