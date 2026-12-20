"""A person file: a parsed Document plus convenient typed accessors."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import body as bodyops
from .frontmatter import Document

DATE_FIELDS = ("met", "last_contact", "next_contact")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Contact details.  Each key holds one value (``email: a@b.org``) or several
# (``email: [a@b.org, c@d.org]``); ``Person.emails`` / ``Person.phones`` read
# both forms.
EMAIL, PHONE = "email", "phone"
CONTACT_FIELDS = (EMAIL, PHONE)
# Identity fields that search already weighs on their own.
_IDENTITY_FIELDS = ("name", "aliases", "tags")

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+$")
_PHONE_BAD = re.compile(r"[@\n\r]")


def valid_email(text: str) -> bool:
    """One ``@`` with something on both sides and no spaces.  Deliberately
    loose: real addresses (``+`` tags, IDN domains, ``user@localhost``) pass;
    a phone number or a name typed into the wrong box does not."""
    return bool(_EMAIL_RE.match(text.strip()))


def valid_phone(text: str) -> bool:
    """At least three digits and no ``@``.  Everything else people write
    around a number is allowed: ``+86 138-0013-8000``, ``(555) 123-4567 x89``,
    ``０３-１２３４-５６７８``, ``+1 555 0100 转 23``."""
    text = text.strip()
    return (not _PHONE_BAD.search(text)
            and sum(c.isdigit() for c in text) >= 3)


VALIDATORS = {EMAIL: valid_email, PHONE: valid_phone}

# 联系频率: remind me when there has been no contact for this many days.
# Empty or absent means no reminder.  The app writes a bare number
# (``contact_every: 30``); by hand people also write ``30天`` or ``30 days``.
CONTACT_EVERY = "contact_every"
MAX_CONTACT_EVERY = 3650
_DAYS_RE = re.compile(r"^(\d+)\s*(?:天|d|days?)?$", re.IGNORECASE | re.ASCII)


def parse_days(text: str) -> int | None:
    """``""`` → None; ``30`` / ``30天`` / ``30 days`` → 30; anything else,
    0 or more than ``MAX_CONTACT_EVERY`` raises ValueError."""
    text = text.strip()
    if not text:
        return None
    m = _DAYS_RE.match(text)
    if not m:
        raise ValueError("not a number of days")
    days = int(m.group(1))
    if not 1 <= days <= MAX_CONTACT_EVERY:
        raise ValueError("out of range")
    return days


def valid_days(text: str) -> bool:
    try:
        parse_days(text)
    except ValueError:
        return False
    return True


class BadField(ValueError):
    """A frontmatter value the reminders can't read."""

    def __init__(self, key: str, message: str):
        super().__init__(message)
        self.key = key


class BadDate(BadField):
    def __init__(self, key: str):
        super().__init__(key, f"field {key!r} is not a YYYY-MM-DD date")


def parse_date(text: str) -> dt.date | None:
    """``""`` → None; ``YYYY-MM-DD`` → date; anything else raises ValueError."""
    text = text.strip()
    if not text:
        return None
    if not _DATE_RE.match(text):
        raise ValueError("not YYYY-MM-DD")
    return dt.date.fromisoformat(text)


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [s for s in v if s.strip()]
    return [v] if v.strip() else []


@dataclass
class Person:
    path: Path
    doc: Document
    disk_hash: str = ""          # sha256 of the bytes last read or written
    read_only_reason: str | None = None
    dirty: bool = field(default=False)

    # ------------------------------------------------------------ identity
    @property
    def stem(self) -> str:
        return self.path.stem

    @property
    def name(self) -> str:
        n = self.doc.get("name", "")
        return n.strip() if isinstance(n, str) and n.strip() else self.stem

    @property
    def aliases(self) -> list[str]:
        return _as_list(self.doc.get("aliases"))

    @property
    def tags(self) -> list[str]:
        return _as_list(self.doc.get("tags"))

    @property
    def emails(self) -> list[str]:
        """Email addresses as written, first one first; ``[]`` when none."""
        return [s.strip() for s in _as_list(self.doc.get(EMAIL))]

    @property
    def phones(self) -> list[str]:
        """Phone numbers as written, first one first; ``[]`` when none."""
        return [s.strip() for s in _as_list(self.doc.get(PHONE))]

    def profile_text(self) -> str:
        """Every other frontmatter value (role, org, hometown, email, …) as
        text, one per line, so search finds what the 资料 page shows."""
        out: list[str] = []
        for key in self.doc.keys():
            if key in _IDENTITY_FIELDS:
                continue
            out.extend(_as_list(self.doc.get(key)))
        return "\n".join(out)

    def field(self, key: str) -> str:
        v = self.doc.get(key, "")
        return v if isinstance(v, str) else ", ".join(v)

    def date(self, key: str) -> dt.date | None:
        """Parsed date field; None when empty or absent; BadDate when malformed."""
        v = self.doc.get(key, "")
        if not isinstance(v, str):
            raise BadDate(key)
        try:
            return parse_date(v)
        except ValueError:
            raise BadDate(key) from None

    def contact_every(self) -> int | None:
        """联系频率 in days; None when empty or absent (no reminder); BadField
        when it isn't a whole number of days from 1 to MAX_CONTACT_EVERY."""
        v = self.doc.get(CONTACT_EVERY, "")
        if not isinstance(v, str):
            raise BadField(CONTACT_EVERY, "contact_every is a list")
        try:
            return parse_days(v)
        except ValueError:
            raise BadField(CONTACT_EVERY, "contact_every is not a number of days") from None

    @property
    def body(self) -> str:
        return self.doc.body

    def text(self) -> str:
        return self.doc.render()

    # ------------------------------------------------------------- editing
    def set(self, key: str, value) -> bool:
        changed = self.doc.set(key, value)
        self.dirty = self.dirty or changed
        return changed

    def set_body(self, new_body: str) -> bool:
        if new_body == self.doc.body:
            return False
        self.doc.set_body(new_body)
        self.dirty = True
        return True

    def record_contact(self, day: dt.date, occasion: str = "", content: str = "") -> None:
        """Insert a line at the top of 往来记录 and set last_contact to ``day``."""
        iso = day.isoformat()
        self.set_body(bodyops.add_contact(self.doc.body, iso, occasion, content, self.doc.newline))
        self.set("last_contact", iso)

    def clear_due_next_contact(self, day: dt.date) -> bool | None:
        """After a contact on ``day``: empty next_contact and next_reason when
        next_contact is on or before ``day``.  A later date is left alone.
        Returns True if cleared, False if nothing to do, None if the fields
        are written in a form the line editor won't touch (or the date is
        malformed)."""
        try:
            nxt = self.date("next_contact")
        except BadDate:
            return None
        if nxt is None or nxt > day:
            return False
        keys = [k for k in ("next_contact", "next_reason") if self.doc.has(k) and self.field(k)]
        if any(not self.doc.is_editable(k) for k in keys):
            return None
        for k in keys:
            self.set(k, "")
        return True

    def exchanges(self) -> list[bodyops.Exchange]:
        return bodyops.list_exchanges(self.doc.body)

    def record_exchange(self, day: dt.date, kind: str, item: str, occasion: str = "",
                        note: str = "", amount: str = "") -> None:
        """Add a row to 人情往来, in date order."""
        self.set_body(bodyops.add_exchange(self.doc.body, day.isoformat(), kind, item, occasion,
                                           note, amount, self.doc.newline))

    def edit_exchange(self, entry: bodyops.Exchange, day: dt.date, kind: str, item: str,
                      occasion: str = "", note: str = "", amount: str = "") -> None:
        self.set_body(bodyops.edit_exchange(self.doc.body, entry.line, entry.raw, day.isoformat(),
                                            kind, item, occasion, note, amount, self.doc.newline))

    def delete_exchange(self, entry: bodyops.Exchange) -> None:
        self.set_body(bodyops.delete_exchange(self.doc.body, entry.line, entry.raw))

    def tasks(self) -> list[bodyops.Task]:
        return bodyops.list_tasks(self.doc.body)

    def set_task(self, task: bodyops.Task, done: bool) -> None:
        self.set_body(bodyops.set_task(self.doc.body, task.line, task.raw, done))

    def set_task_state(self, task: bodyops.Task, state: str) -> None:
        self.set_body(bodyops.set_state(self.doc.body, task.line, task.raw, state))

    def add_task(self, title: str, due: dt.date | None = None,
                 direction: str = bodyops.MINE) -> None:
        self.set_body(bodyops.add_task(self.doc.body, title, due, direction,
                                       newline=self.doc.newline))

    def edit_task(self, task: bodyops.Task, title: str, due: dt.date | None = None) -> None:
        self.set_body(bodyops.edit_task(self.doc.body, task.line, task.raw, title, due))

    def postpone_task(self, task: bodyops.Task, due: dt.date) -> None:
        self.set_body(bodyops.postpone_task(self.doc.body, task.line, task.raw, due))

    def delete_task(self, task: bodyops.Task) -> None:
        self.set_body(bodyops.delete_task(self.doc.body, task.line, task.raw))
