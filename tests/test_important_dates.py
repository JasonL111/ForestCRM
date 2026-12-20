import datetime as dt
from pathlib import Path

import pytest

from forest.important_dates import ImportantDate, age_on, full_date
from forest.reminders import build
from forest.vault.frontmatter import Document
from forest.vault.person import Person

day = dt.date.fromisoformat


@pytest.mark.parametrize("text", ["2007-11-02", "2007/11/2", "2007.11.2", "2007年11月2日"])
def test_full_birthday(text):
    assert full_date(text) == day("2007-11-02")
    assert age_on(full_date(text), day("2026-11-01")) == 18
    assert age_on(full_date(text), day("2026-11-02")) == 19


@pytest.mark.parametrize("text", ["2007", "2007/11", "11/02/2007", "2025-02-29", "2007-11/02"])
def test_no_inference_from_partial_or_invalid_birthday(text):
    assert full_date(text) is None
    assert age_on(full_date(text), day("2026-11-02")) is None


@pytest.mark.parametrize("start,repeat,today,expected", [
    ("2024-02-29", "yearly", "2027-02-24", "2027-02-28"),
    ("2024-02-29", "yearly", "2027-03-01", "2028-02-29"),
    ("2027-01-31", "monthly", "2027-02-28", "2027-02-28"),
    ("2027-01-31", "monthly", "2027-03-01", "2027-03-31"),
    ("2027-01-04", "weekly", "2027-01-10", "2027-01-11"),
    ("2027-01-04", "weekly", "2027-01-11", "2027-01-11"),
    ("2027-01-04", "once", "2027-01-05", None),
    ("2027-02-04", "monthly", "2027-01-03", "2027-02-04"),
    ("2027-01-31", "monthly", "2027-12-01", "2027-12-31"),
])
def test_occurrence(start, repeat, today, expected):
    entry = ImportantDate("纪念日", day(start), repeat, 7)
    assert entry.occurrence(day(today)) == (day(expected) if expected else None)
    assert ImportantDate.decode(entry.encode()) == entry


def test_reminders_use_own_windows_and_do_not_write_birthday():
    doc = Document.parse("---\nname: Example\nbirthday: 1990/1/4\n---\n")
    person = Person(Path("example.md"), doc)
    custom = ImportantDate("New Year", day("2027-01-01"), "yearly", 2)
    one_off = ImportantDate("Dinner", day("2026-12-30"), "once", 0)
    person.set("important_dates", [custom.encode(), one_off.encode(), "[malformed"])
    saved = person.text()

    def upcoming(today):
        return [(r.title, r.days) for r in build([person], day(today), due_days=0).important]

    assert upcoming("2026-12-27") == []
    assert upcoming("2026-12-28") == [("生日", 7)]
    assert upcoming("2026-12-30") == [("Dinner", 0), ("New Year", 2), ("生日", 5)]
    assert upcoming("2026-12-31") == [("New Year", 1), ("生日", 4)]
    assert upcoming("2027-01-05") == []
    assert person.text() == saved
    assert age_on(day("2027-01-04"), day("2026-12-30")) is None
