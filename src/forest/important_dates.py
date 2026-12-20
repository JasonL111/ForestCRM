"""Offline calendar rules and the contact-frontmatter record format."""

from __future__ import annotations

import calendar
import datetime as dt
import json
import re
from dataclasses import dataclass

KEY = "important_dates"
REPEATS = ("once", "weekly", "monthly", "yearly")
MAX_LEAD = 365
BIRTHDAY_LEAD = 7
_FULL_DATE = re.compile(r"[0-9]{4}([-/.])[0-9]{1,2}\1[0-9]{1,2}")
_CHINESE_DATE = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日")


def full_date(value: str) -> dt.date | None:
    """Read a complete, unambiguous date without changing the stored text."""
    text = value.strip()
    match = _FULL_DATE.fullmatch(text)
    parts = text.split(match[1]) if match else ()
    if (match := _CHINESE_DATE.fullmatch(text)):
        parts = match.groups()
    if parts:
        try:
            return dt.date(*(int(n) for n in parts))
        except ValueError:
            pass
    return None


def _in_month(year: int, month: int, day: int) -> dt.date:
    return dt.date(year, month, min(day, calendar.monthrange(year, month)[1]))


def age_on(birth: dt.date | None, today: dt.date) -> int | None:
    if birth is None or birth > today:
        return None
    anniversary = _in_month(today.year, birth.month, birth.day)
    return today.year - birth.year - (today < anniversary)


@dataclass(frozen=True)
class ImportantDate:
    title: str
    date: dt.date
    repeat: str
    lead: int

    def occurrence(self, today: dt.date) -> dt.date | None:
        """The next occurrence, including today, never before the original date."""
        start = self.date
        if today <= start:
            return start
        if self.repeat == "once":
            return None
        try:
            if self.repeat == "weekly":
                weeks = ((today - start).days + 6) // 7
                return start + dt.timedelta(weeks=weeks)
            if self.repeat == "monthly":
                year, month = today.year, today.month
                candidate = _in_month(year, month, start.day)
                if candidate >= today:
                    return candidate
                return _in_month(year + (month == 12), month % 12 + 1, start.day)
            candidate = _in_month(today.year, start.month, start.day)
            if candidate >= today:
                return candidate
            return _in_month(today.year + 1, start.month, start.day)
        except (ValueError, OverflowError):
            return None

    def encode(self) -> str:
        return json.dumps([self.title, self.date.isoformat(), self.repeat, self.lead],
                          ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def decode(cls, raw: str) -> ImportantDate | None:
        if not raw.startswith("["):
            return None
        try:
            fields = json.loads(raw)
            if not isinstance(fields, list) or len(fields) != 4:
                return None
            title, day, repeat, lead = fields
            if (not isinstance(title, str) or not title.strip() or len(title) > 120
                    or not title.isprintable() or not isinstance(day, str)
                    or repeat not in REPEATS or type(lead) is not int
                    or not 0 <= lead <= MAX_LEAD):
                return None
            date = full_date(day)
            return cls(title, date, repeat, lead) if date is not None else None
        except (ValueError, RecursionError):
            return None


def records(value) -> list[str]:
    """Keep unknown entries verbatim when adding/editing a supported entry."""
    if isinstance(value, list):
        return value.copy()
    return [value] if value else []
