"""Read-only projection of existing person data; no edits or normalization."""
from dataclasses import dataclass
from datetime import date

from .. import important_dates as dates


@dataclass(frozen=True)
class Profile:
    basic: tuple[tuple[str, str], ...] = ()
    important: tuple[dates.ImportantDate, ...] = ()
    other: tuple[tuple[str, str], ...] = ()
    unsupported_dates: bool = False


_BASIC = (
    ("Aliases", "aliases"), ("Tags", "tags"), ("Hometown", "hometown"),
    ("Birthday", "birthday"), ("Age", "age"), ("Residence", "location"),
    ("Languages", "language"), ("Email", "email"), ("Phone", "phone"),
    ("Contact interval", "contact_every"), ("Field", "field"),
)
_OTHER = (("Date met", "met"), ("How you met", "met_via"), ("Introduced by", "introduced_by"))
_INTERNAL = {"name", "role", "org", "last_contact", "next_contact", "next_reason",
             dates.KEY, "dates_done", "dates_skipped"}


def build_profile(person, today: date) -> Profile:
    birth = dates.full_date(person.field("birthday"))
    age = dates.age_on(birth, today)
    basic = tuple((title, value) for title, key in _BASIC
                  if (value := str(age) if key == "age" and age is not None else person.field(key)))
    seen = _INTERNAL | {key for _, key in (*_BASIC, *_OTHER)}
    extra = tuple((key, key) for key in person.doc.keys() if key not in seen)
    other = tuple((title, value) for title, key in (*_OTHER, *extra)
                  if (value := person.field(key)))

    unsupported = person.doc.has(dates.KEY) and not person.doc.is_editable(dates.KEY)
    important = []
    for raw in dates.records(person.doc.get(dates.KEY)):
        item = dates.ImportantDate.decode(raw) if isinstance(raw, str) else None
        if item is None:
            unsupported = True
        elif not (birth and item.date == birth and item.repeat == "yearly"
                  and item.title.casefold() in {"birthday", "\u751f\u65e5"}):
            important.append(item)
    return Profile(basic, tuple(important), other, unsupported)
