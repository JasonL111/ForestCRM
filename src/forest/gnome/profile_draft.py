"""Editable values for one loaded revision. Keep opaque date records verbatim."""
import csv
from io import StringIO
import re

from .. import important_dates as dates
from ..vault.person import VALIDATORS, valid_days
from .profile import _INTERNAL

WORK_KEYS = ("role", "org")
_PROTECTED = _INTERNAL.difference(WORK_KEYS)


def display(value):
    if isinstance(value, str):
        return value
    stream = StringIO()
    csv.writer(stream).writerow(value)
    return stream.getvalue().rstrip("\r\n")


class ProfileDraft:
    def __init__(self, person):
        doc = person.doc
        self.revision = person.disk_hash
        self.path = person.path
        self.readonly = {k for k in doc.keys() if not doc.is_editable(k)}
        self.original = {k: doc.get(k, "") for k in doc.keys() if k not in _PROTECTED}
        self.saved = {k: display(v) for k, v in self.original.items()}
        self.fields = self.saved.copy()
        self.saved_dates = dates.records(doc.get(dates.KEY))
        self.records = self.saved_dates.copy()

    def subtitle(self):
        parts = []
        for key in WORK_KEYS:
            value = self.fields.get(key, "")
            if value == self.saved.get(key) and isinstance(self.original.get(key), list):
                value = ", ".join(self.original[key])
            if value:
                parts.append(value)
        return " · ".join(parts)

    @property
    def dirty(self):
        return self.fields != self.saved or self.records != self.saved_dates

    def add(self, key, value):
        if (not re.fullmatch(r"[^\W\d][\w-]*", key) or key in _INTERNAL
                or key in self.fields or key in self.readonly or key == "age"):
            raise ValueError(key)
        self.fields[key] = value

    def apply(self, person):
        for key in self.saved.keys() - self.fields.keys():
            if key in self.readonly:
                raise ValueError(key)
            person.doc.remove(key)
        for key, text in self.fields.items():
            if text == self.saved.get(key):
                continue
            if "\n" in text or "\r" in text or key in _PROTECTED or key in self.readonly:
                raise ValueError(key)
            multiple = isinstance(self.original.get(key), list) or key in ("tags", "aliases")
            values = next(csv.reader([text], skipinitialspace=True, strict=True)) if multiple else [text]
            if key in VALIDATORS and any(v and not VALIDATORS[key](v) for v in values):
                raise ValueError(key)
            if key == "contact_every" and not valid_days(text):
                raise ValueError(key)
            person.set(key, values if multiple else text)
        if self.records != self.saved_dates:
            if dates.KEY in self.readonly:
                raise ValueError(dates.KEY)
            if self.records:
                person.set(dates.KEY, self.records)
            else:
                person.doc.remove(dates.KEY)
