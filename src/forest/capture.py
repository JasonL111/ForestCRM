"""Typed, evidence-backed Capture changes. No GUI or inference lifecycle."""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from . import important_dates as dates
from .gui.labels import FIELD_LABELS, key_for_name
from .vault import body
from .vault.person import VALIDATORS

FIELDS = "name aliases tags email phone role org field met met_via introduced_by hometown birthday location language next_contact next_reason".split()
SECTIONS = dict(
    impression="人物印象",
    interests="近期关注",
    help="我能提供的帮助",
    expertise="专长与资源",
    introduction="引荐",
)
OPS = [
    *FIELDS,
    *SECTIONS,
    "interaction",
    "exchange",
    "mine",
    "theirs",
    "complete",
    "important",
    "custom",
    "remove",
]
REVIEW = re.compile(
    r"可能|听说|听.+说|据说|不确定|有机会|也许|或许|并未|并非|不是|没有|未曾|没(?!错)|不在|不曾|否认|"
    r"\b(?:maybe|might|possibly|apparently|heard|rumou?rs?|not|never|\w+n['’]t)\b",
    re.I,
)
NEGATIVE = re.compile(
    r"没(?:有)?答应|未答应|不承诺|did(?:n't| not) promise|never promised", re.I
)
LUNAR = re.compile(r"农历|阴历|lunar", re.I)
# Sentence ends used to widen a clause the model quoted to its full sentence.
SENTENCE_END = "。！？!?；;\n"
DATED = ("interaction", "exchange", "important", "mine", "theirs")
EXTRA = {
    "exchange": ("kind", "occasion", "note", "amount"),
    "interaction": ("occasion",),
    "important": ("repeat",),
    "custom": ("field",),
    "remove": ("field",),
}
# Fields whose new value is added to a list instead of replacing the old one.
LISTS = ("aliases", "tags", "email", "phone")


class Rejected(ValueError):
    """One suggestion did not hold up against the note or the profile.

    ``reason`` is a short code the review explains in plain words.
    """

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def resolve(text, today):
    if not text:
        return None
    if day := dates.full_date(text):
        return day
    text = text.lower()
    days = {
        "今天": 0,
        "昨天": -1,
        "前天": -2,
        "明天": 1,
        "后天": 2,
        "today": 0,
        "yesterday": -1,
        "tomorrow": 1,
        "in two weeks": 14,
        "两周后": 14,
    }
    if text in days:
        return today + timedelta(days=days[text])
    for i, en in enumerate(
        "monday tuesday wednesday thursday friday saturday sunday".split()
    ):
        zh = "一二三四五六日"[i]
        for offset, prefix in enumerate(("上周", "这周", "下周"), -1):
            if text in (
                prefix + zh,
                ("last ", "this ", "next ")[offset + 1] + en,
                "周" + zh if offset == 0 else "",
            ):
                return today + timedelta(days=i - today.weekday() + offset * 7)
    raise ValueError


def plain(s):
    if not isinstance(s, str) or not s.strip() or len(s) > 2000 or not s.isprintable():
        raise Rejected("format")
    return s.strip()


def sentence(text, source):
    """The whole sentence(s) of ``text`` around ``source``, a substring of it."""
    start = text.index(source)
    end = start + len(source)
    while start and text[start - 1] not in SENTENCE_END:
        start -= 1
    while end < len(text) and text[end - 1] not in SENTENCE_END:
        end += 1
    return text[start:end].strip()


@dataclass(frozen=True)
class Change:
    op: str
    value: str
    source: str
    uncertain: bool
    day: date | None = None
    defaulted: bool = False
    field: str = ""
    kind: str = ""
    occasion: str = ""
    note: str = ""
    amount: str = ""
    repeat: str = ""
    # Why the review shows this differently from what the model proposed.
    hint: str = ""

    @property
    def key(self):
        return self.field or (self.op if self.op in FIELDS else "")

    def old(self, p):
        return p.field(self.key) if p and self.key else ""

    def validate(self, p):
        plain(self.value)
        for value in (self.amount, self.note, self.occasion):
            if value:
                plain(value)
        if self.op not in OPS or self.field and self.op not in ("remove", "custom"):
            raise Rejected("op")
        if self.op in VALIDATORS and not VALIDATORS[self.op](self.value):
            raise Rejected("format")
        if self.op in ("met", "next_contact", "birthday") and not dates.full_date(
            self.value
        ):
            raise Rejected("date")
        if self.op == "custom" and (
            not self.field
            or self.field
            in {*FIELD_LABELS, "age", dates.KEY, "dates_done", "dates_skipped"}
            or key_for_name(self.field) != self.field
        ):
            raise Rejected("op")
        if self.op == "custom" and p and p.doc.has(self.field):
            raise Rejected("exists")
        if self.op == "remove" and (
            self.field not in FIELDS[1:] or not self.old(p) or self.old(p) != self.value
        ):
            raise Rejected("remove")
        if self.op == "exchange" and self.kind not in body.EXCHANGE_TYPES:
            raise Rejected("kind")
        if self.op == "important" and self.repeat not in dates.REPEATS:
            raise Rejected("repeat")
        if self.op in ("important", "interaction", "exchange") and not self.day:
            raise Rejected("date")
        if self.op == "complete":
            self.task(p)
        if self.key and p and p.doc.has(self.key) and not p.doc.is_editable(self.key):
            raise Rejected("locked")

    def task(self, p):
        matches = (
            [t for t in p.tasks() if t.title == self.value and t.state == body.OPEN]
            if p
            else []
        )
        if len(matches) != 1:
            raise Rejected("task")
        return matches[0]

    def apply(self, p):
        self.validate(p)
        if self.op == "remove":
            p.doc.remove(self.key)
        elif self.key:
            if self.key in LISTS:
                existing = dates.records(p.doc.get(self.key))
                p.set(self.key, [*existing, self.value])
            else:
                p.set(self.key, self.value)
        elif self.op in SECTIONS:
            p.set_body(
                body.append_observation(
                    p.body, SECTIONS[self.op], self.value, p.doc.newline
                )
            )
        elif self.op == "interaction":
            last = p.date("last_contact")
            p.record_contact(self.day, self.occasion, self.value)
            if last and last > self.day:
                p.set("last_contact", last.isoformat())
        elif self.op == "exchange":
            p.record_exchange(
                self.day, self.kind, self.value, self.occasion, self.note, self.amount
            )
        elif self.op == "important":
            entry = dates.ImportantDate(self.value, self.day, self.repeat, 0)
            p.set(dates.KEY, dates.records(p.doc.get(dates.KEY)) + [entry.encode()])
        elif self.op == "complete":
            p.set_task(self.task(p), True)
        else:
            p.add_task(self.value, self.day, self.op)


def quoted(op, source, hint):
    """Keep evidence the model could not file exactly as the user's sentence.

    The value is the user's own words, never model wording. A note section
    keeps its op; anything else becomes an impression. The review leaves it
    unticked until the user chooses it.
    """
    op = op if op in SECTIONS else "impression"
    return Change(op, source, source, True, hint=hint)


def parse(raw, text, today, p):
    """Turn one untrusted model row into a Change, or raise Rejected.

    Harmless slips are repaired instead of failing the whole person: empty
    or unknown keys are ignored, a quoted clause is widened to its sentence,
    and hearsay or a paraphrased observation is kept as the user's own
    sentence for review.  Anything that would write words, dates or fields
    the note does not support is rejected with a reason.
    """
    if not isinstance(raw, dict):
        raise Rejected("format")
    op = raw.get("op")
    if op not in OPS:
        raise Rejected("op")
    extra = EXTRA.get(op, ())
    # Models often repeat every key from the example with empty values, or add
    # keys that do not apply to this op. Ignoring them writes nothing.
    allowed = {"op", "source", "value", "uncertain", *extra, *(["date"] if op in DATED else [])}
    raw = {k: v for k, v in raw.items() if k in allowed and v not in ("", None)}
    uncertain = raw.get("uncertain", False)
    if type(uncertain) is not bool:
        raise Rejected("format")
    source = raw.get("source")
    if not isinstance(source, str) or not source.strip():
        raise Rejected("source")
    source = source.strip()
    if source not in text:
        raise Rejected("source")
    args = {}
    for k in extra:
        if k in raw:
            try:
                args[k] = plain(raw[k])
            except Rejected:
                if k in ("kind", "repeat", "field"):
                    raise
    value = plain(raw.get("value"))
    when = raw.get("date", "")
    if not isinstance(when, str):
        raise Rejected("date")
    when = when.strip()
    # A model may quote only a clause and still use the date or item from the
    # rest of that sentence. The sentence is still the user's own words.
    if text.find(source) != text.rfind(source):
        raise Rejected("uncertain")
    whole = sentence(text, source)
    needed = [when, *(v for k, v in args.items() if k in ("amount", "occasion", "note"))]
    if op not in ("complete", "remove"):
        needed.append(value)
    if any(v and v not in source for v in needed) and all(
        not v or v in whole for v in needed
    ):
        source = whole
    if when and when not in source:
        raise Rejected("date")
    for k in ("amount", "occasion", "note"):
        # Optional details the note does not contain are dropped, not invented.
        if k in args and args[k] not in source:
            del args[k]
    if op in ("mine", "theirs") and NEGATIVE.search(whole):
        raise Rejected("promise")
    if REVIEW.search(whole):
        uncertain = True
        source = whole
    if uncertain and op in ("complete", "remove"):
        raise Rejected("uncertain")
    if uncertain and op not in SECTIONS:
        return quoted(op, source, "hearsay")
    if op not in ("complete", "remove") and value not in source:
        if op in SECTIONS:
            return quoted(op, source, "reworded")
        raise Rejected("value")
    if op == "remove" and not re.search(
        r"不用|不再|作废|删除|移除|obsolete|no longer|remove|delete|stopped using",
        source,
        re.I,
    ):
        raise Rejected("remove")
    if op == "custom":
        args["field"] = key_for_name(args.get("field", "")) or ""
    if op in (*DATED, "birthday", "next_contact", "met") and LUNAR.search(whole):
        return quoted(op, whole, "lunar")
    try:
        if op in ("met", "next_contact", "birthday"):
            value = resolve(value, today).isoformat()
        day = resolve(when, today)
    except (ValueError, AttributeError):
        raise Rejected("date") from None
    if uncertain and op in SECTIONS:
        value = plain(source)
    default = op in ("interaction", "exchange") and not when
    if default and re.search(
        r"下个月|明年|明天|上周|下周|昨天|前天|yesterday|tomorrow|last week|next week|next month|next year|[0-9]{4}[-年/]",
        source,
        re.I,
    ):
        raise Rejected("date")
    change = Change(
        op,
        value,
        source,
        uncertain,
        today if default else day,
        default,
        **args,
    )
    change.validate(p)
    return change
