"""Section-level operations on the Markdown body of a person file.

All functions take the body text and return new body text.  Lines outside
the touched spot are left byte-for-byte as they were, including their own
line endings.  Messages in exceptions never contain note text.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from .frontmatter import line_ending, split_lines, strip_eol

CONTACTS = "往来记录"
EXCHANGES = "人情往来"
PROMISES = "待跟进事项"
LEGACY_TITLES = {
    "送礼记录": EXCHANGES,
    "礼尚往来": EXCHANGES,
    "答应过的事": PROMISES,
    "承诺与跟进": PROMISES,
    "我能帮他的": "我能提供的帮助",
    "他可能帮得上的": "专长与资源",
    "关心的事": "近期关注",
    "一句话": "人物印象",
}

# 人情往来: a Markdown table, one row per exchange, kept in date order.
# The 类型 column holds one of these words; the first three are what I gave,
# the last three what I received.  金额 is a column only once some row has
# an amount, so a table without money stays without the column.
EXCHANGE_TYPES = ("送礼", "收礼", "请客", "受邀", "帮忙", "受助")
GIVEN_TYPES = ("送礼", "请客", "帮忙")
RECEIVED_TYPES = ("收礼", "受邀", "受助")
EXCHANGE_HEADER = ("日期", "类型", "内容", "场合", "备注")
AMOUNT_COLUMN = "金额"

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_TASK_RE = re.compile(r"^(?P<lead>[ \t]*[-*+][ \t]+\[)(?P<mark>[ xX-])(?P<rest>\].*)$")
_DATED_ENTRY_RE = re.compile(r"^(?P<bullet>[ \t]*(?:[-*+][ \t]+)?)\d{4}-\d{2}-\d{2}")
# A due date at the end of a follow-up: 「（截止 2027-03-20）」, also with ASCII
# brackets, a colon, or no brackets at all (「… 截止 2027-03-20」).  After a
# postponement the first date stays in the brackets: 「（截止 2027-03-27，原定
# 2027-03-20）」.
_DATE = r"\d{4}-\d{2}-\d{2}"
_DUE_RE = re.compile(
    rf"(?:[ \t]*[（(][ \t]*截止[ \t]*[:：]?[ \t]*(?P<a>{_DATE})"
    rf"(?:[ \t]*[，,；;][ \t]*原定[ \t]*[:：]?[ \t]*(?P<first>{_DATE}))?[ \t]*[)）]"
    rf"|[ \t]+截止[ \t]*[:：]?[ \t]*(?P<b>{_DATE}))[ \t]*$")

# Who promised: a follow-up sits under one of these headings in 待跟进事项.
# Lines right under the section heading, or under any other subheading, are
# the user's own promises, as before there were two directions.
MINE, THEIRS = "mine", "theirs"
SUBSECTIONS = {MINE: "我答应对方的", THEIRS: "对方答应我的"}
_SUBSECTION_NAMES = {
    "我答应对方的": MINE, "我答应的": MINE, "我答应他的": MINE, "我答应她的": MINE,
    "对方答应我的": THEIRS, "对方答应的": THEIRS, "他答应我的": THEIRS, "她答应我的": THEIRS,
}

# The mark between the brackets.
OPEN, DONE, CANCELLED = "open", "done", "cancelled"
_MARKS = {OPEN: " ", DONE: "x", CANCELLED: "-"}


class BodyError(Exception):
    pass


class LineMismatch(BodyError):
    """The line to change no longer matches what the caller saw."""


@dataclass(frozen=True)
class Section:
    title: str        # first word of the heading text, e.g. "往来记录"
    level: int
    heading: int      # index of the heading line
    end: int          # index one past the last line of the section


@dataclass(frozen=True)
class Task:
    """One line of 待跟进事项: ``- [ ]`` open, ``- [x]`` done, ``- [-]`` cancelled."""

    line: int         # index into the body's lines
    state: str        # OPEN, DONE or CANCELLED
    text: str         # text after "[ ] "
    raw: str          # the full line without line ending
    direction: str = MINE
    title: str = ""   # ``text`` without the trailing 「（截止 …）」
    due: dt.date | None = None
    first_due: dt.date | None = None   # the date before it was postponed

    def __post_init__(self):
        if not self.title:
            title, due, first = parse_due(self.text)
            object.__setattr__(self, "title", title)
            object.__setattr__(self, "due", due)
            object.__setattr__(self, "first_due", first)

    @property
    def done(self) -> bool:
        return self.state == DONE

    @property
    def is_open(self) -> bool:
        return self.state == OPEN

    @property
    def cancelled(self) -> bool:
        return self.state == CANCELLED

    @property
    def postponed(self) -> bool:
        return self.first_due is not None


def _state_of(mark: str) -> str:
    return CANCELLED if mark == "-" else OPEN if mark == " " else DONE


def heading_title(text: str) -> str:
    """Section name used for matching: text up to the first space or bracket."""
    text = text.strip().rstrip("#").strip()
    return re.split(r"[ \t　（(]", text, maxsplit=1)[0]


def _fences(lines: list[str]) -> tuple[set[int], int | None]:
    """Fenced line numbers and the start of a still-open final fence."""
    hidden = set()
    start = None
    for i, raw in enumerate(lines):
        match = _FENCE_RE.match(raw)
        if start is None:
            if not match:
                continue
            marker = match[1]
            if marker.startswith("`") and "`" in raw[match.end():]:
                continue
            start = i
        elif match and match[1].startswith(marker) and not raw[match.end():].strip():
            start = None
        hidden.add(i)
    return hidden, start


def sections(lines: list[str]) -> list[Section]:
    """All headings outside fenced code blocks, with the extent of each section."""
    heads: list[tuple[int, int, str]] = []
    hidden, _ = _fences(lines)
    for i, raw in enumerate(lines):
        if i in hidden:
            continue
        s = strip_eol(raw)
        m = _HEADING_RE.match(s)
        if m:
            heads.append((i, len(m.group(1)), heading_title(m.group(2))))
    out = []
    for n, (i, level, title) in enumerate(heads):
        end = len(lines)
        for j, lv, _ in heads[n + 1:]:
            if lv <= level:
                end = j
                break
        out.append(Section(title, level, i, end))
    return out


def find_section(lines: list[str], name: str) -> Section | None:
    target = LEGACY_TITLES.get(name, name)
    for sec in sections(lines):
        if sec.level == 2 and LEGACY_TITLES.get(sec.title, sec.title) == target:
            return sec
    return None


def current_section_headings(body: str) -> str:
    """Modernize known H2 labels for preview or new notes, not existing files."""
    lines = split_lines(body)
    for sec in sections(lines):
        new = LEGACY_TITLES.get(sec.title)
        if sec.level == 2 and new is not None:
            index = sec.heading
            raw = lines[index]
            start = len(raw) - len(raw[2:].lstrip(" \t"))
            lines[index] = raw[:start] + new + raw[start + len(sec.title):]
    return "".join(lines)


def _one_line(text: str) -> str:
    return re.sub(r"[\r\n  \x85]+", " ", text).strip()


def _insert(lines: list[str], index: int, content: str, newline: str) -> None:
    """Insert ``content`` as a new line at ``index`` keeping EOF conventions."""
    if index >= len(lines):
        if lines and line_ending(lines[-1]) == "":
            lines[-1] += newline
            lines.append(content)  # file had no final newline; keep it that way
        else:
            lines.append(content + newline)
    else:
        lines.insert(index, content + newline)


def _append_section(lines: list[str], name: str, content: list[str], newline: str) -> None:
    if lines and line_ending(lines[-1]) == "":
        lines[-1] += newline
    if lines and strip_eol(lines[-1]).strip() != "":
        lines.append(newline)
    lines.append(f"## {name}{newline}")
    lines.append(newline)
    for c in content:
        lines.append(c + newline)


def section_text(body: str, name: str) -> str | None:
    lines = split_lines(body)
    sec = find_section(lines, name)
    if sec is None:
        return None
    return "".join(lines[sec.heading:sec.end])


# ------------------------------------------------------------ contact log

def contact_line(date: str, occasion: str = "", content: str = "") -> str:
    parts = [_one_line(p) for p in (date, occasion, content)]
    return " ".join(p for p in parts if p)


def add_contact(body: str, date: str, occasion: str = "", content: str = "",
                newline: str = "\n") -> str:
    """Insert a dated line at the top of the 往来记录 section."""
    lines = split_lines(body)
    entry = contact_line(date, occasion, content)
    sec = find_section(lines, CONTACTS)
    if sec is None:
        _append_section(lines, CONTACTS, ["- " + entry], newline)
        return "".join(lines)
    first = None
    for i in range(sec.heading + 1, sec.end):
        if strip_eol(lines[i]).strip():
            first = i
            break
    bullet = "- "
    if first is not None:
        m = _DATED_ENTRY_RE.match(strip_eol(lines[first]))
        if m:
            bullet = m.group("bullet")
        _insert(lines, first, bullet + entry, newline)
    else:
        _insert(lines, sec.heading + 1, bullet + entry, newline)
    return "".join(lines)


# ---------------------------------------------------------- exchange table
#
# Columns are found by their header, so a table someone reordered by hand,
# or an older 送礼记录 table (日期 | 送了什么 | 场合 | 反应), still reads
# right: 送了什么 is the 内容, 反应 the 备注, and a row with no 类型 column
# is a gift given.  A row is changed by its line index and its text as it
# was read, like a promise, and LineMismatch means the notes moved on.

DATE, KIND, ITEM, OCCASION, AMOUNT, NOTE = "date", "kind", "item", "occasion", "amount", "note"
_FIELD_ORDER = (DATE, KIND, ITEM, OCCASION, AMOUNT, NOTE)
_COLUMN_FIELDS = {
    "日期": DATE, "类型": KIND, "内容": ITEM, "送了什么": ITEM, "礼物": ITEM,
    "场合": OCCASION, AMOUNT_COLUMN: AMOUNT, "备注": NOTE, "反应": NOTE,
}
_FIELD_COLUMNS = {DATE: "日期", KIND: "类型", ITEM: "内容", OCCASION: "场合",
                  AMOUNT: AMOUNT_COLUMN, NOTE: "备注"}
_SEPARATOR_RE = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Exchange:
    line: int         # index into the body's lines
    raw: str          # the row without line ending
    date: str         # as written
    kind: str
    item: str
    occasion: str = ""
    note: str = ""
    amount: str = ""

    @property
    def day(self) -> dt.date | None:
        return _iso_day(self.date)

    @property
    def given(self) -> bool:
        return self.kind in GIVEN_TYPES

    @property
    def received(self) -> bool:
        return self.kind in RECEIVED_TYPES


@dataclass
class _Table:
    header: int                   # line index of the header row
    end: int                      # one past the last row
    fields: list[str | None]      # what each column holds (None: unknown)

    @property
    def rows(self) -> range:
        return range(self.header + 2, self.end)


def _iso_day(text: str) -> dt.date | None:
    text = text.strip()
    if not _ISO_DATE_RE.match(text):
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def _cell(text: str) -> str:
    return _one_line(text).replace("|", "\\|")


def _pipes(row: str) -> list[int]:
    """Positions of the pipes that separate cells (not ``\\|``)."""
    # Forest escapes just the pipe, leaving all earlier backslashes
    # literal. _cells removes exactly that final escape, also for old rows.
    return [i for i, c in enumerate(row) if c == "|" and (not i or row[i - 1] != "\\")]


def _cell_spans(row: str) -> list[tuple[int, int]]:
    """Where each cell's text sits in ``row`` (outer pipes optional)."""
    bounds = _pipes(row)
    if not bounds:
        return [(0, len(row))]
    if row[:bounds[0]].strip():
        bounds = [-1] + bounds
    if row[bounds[-1] + 1:].strip():
        bounds = bounds + [len(row)]
    return [(a + 1, b) for a, b in zip(bounds, bounds[1:])]


def _cells(row: str) -> list[str]:
    return [row[a:b].strip().replace("\\|", "|") for a, b in _cell_spans(row)]


def _is_row(text: str) -> bool:
    return text.lstrip().startswith("|")


def _tables(lines: list[str], sec: Section) -> list[_Table]:
    out = []
    i = sec.heading + 1
    while i < sec.end:
        s = strip_eol(lines[i])
        if (_is_row(s) and i + 1 < sec.end and _SEPARATOR_RE.match(strip_eol(lines[i + 1]))
                and "|" in strip_eol(lines[i + 1])):
            fields = [_COLUMN_FIELDS.get(c) for c in _cells(s)]
            end = i + 2
            while end < sec.end and _is_row(strip_eol(lines[end])):
                end += 1
            out.append(_Table(i, end, fields))
            i = end
        else:
            i += 1
    return out


def _exchange_table(lines: list[str]) -> tuple[Section | None, _Table | None]:
    sec = find_section(lines, EXCHANGES)
    if sec is None:
        return None, None
    for t in _tables(lines, sec):
        if DATE in t.fields:
            return sec, t
    return sec, None


def _read_row(table: _Table, line: int, raw: str) -> Exchange | None:
    values = {f: "" for f in _FIELD_ORDER}
    for field, text in zip(table.fields, _cells(raw)):
        if field is not None and not values[field]:
            values[field] = text
    if not any(values.values()):
        return None                     # an empty row: | | | |
    if KIND not in table.fields:
        values[KIND] = "送礼"           # an older 送礼记录 table
    return Exchange(line, raw, values[DATE], values[KIND], values[ITEM],
                    values[OCCASION], values[NOTE], values[AMOUNT])


def list_exchanges(body: str) -> list[Exchange]:
    """The rows of the 人情往来 table, in the order they are written."""
    lines = split_lines(body)
    _sec, table = _exchange_table(lines)
    if table is None:
        return []
    out = []
    for i in table.rows:
        e = _read_row(table, i, strip_eol(lines[i]))
        if e is not None:
            out.append(e)
    return out


def _check_values(date: str, kind: str, item: str) -> None:
    if _iso_day(date) is None:
        raise BodyError("an exchange needs a YYYY-MM-DD date")
    if not _one_line(kind):
        raise BodyError("an exchange needs a type")
    if not _one_line(item):
        raise BodyError("an exchange needs some text")


def _insert_cell(row: str, at: int, text: str, separator: bool = False) -> str:
    """``row`` with a new cell before cell ``at`` (or at the end)."""
    spans = _cell_spans(row)
    if at < len(spans):
        pos = spans[at][0]
        return row[:pos] + ("---|" if separator else f" {text} |") + row[pos:]
    body, tail = row.rstrip(), row[len(row.rstrip()):]
    pipes = _pipes(body)
    if pipes and pipes[-1] == len(body) - 1:
        return body + ("---|" if separator else f" {text} |") + tail
    return body + (" | ---" if separator else f" | {text}") + tail


def _ensure_columns(lines: list[str], table: _Table, needed: set[str]) -> None:
    """Add a column for each field in ``needed`` the table lacks, where it
    belongs in 日期 | 类型 | 内容 | 场合 | 金额 | 备注.  Rows keep their text."""
    for field in _FIELD_ORDER:
        if field not in needed or field in table.fields:
            continue
        rank = _FIELD_ORDER.index(field)
        at = 0
        for k, f in enumerate(table.fields):
            if f is not None and _FIELD_ORDER.index(f) < rank:
                at = k + 1
        for i in range(table.header, table.end):
            raw = lines[i]
            s = strip_eol(raw)
            if i == table.header:
                new = _insert_cell(s, at, _FIELD_COLUMNS[field])
            elif i == table.header + 1:
                new = _insert_cell(s, at, "", separator=True)
            elif at < len(_cell_spans(s)):
                # Rows of an older 送礼记录 table were all gifts given.
                fill = "送礼" if field == KIND and any(_cells(s)) else ""
                new = _insert_cell(s, at, fill)
            else:
                continue                # a short row: the missing cell is empty
            lines[i] = new + line_ending(raw)
        table.fields.insert(at, field)


def _row_text(table: _Table, values: dict[str, str], keep: list[str] | None = None) -> str:
    cells = []
    for k, field in enumerate(table.fields):
        if field is None:
            cells.append(keep[k] if keep is not None and k < len(keep) else "")
        else:
            cells.append(values.get(field, ""))
    return "| " + " | ".join(_cell(c) for c in cells) + " |"


def _sorted_position(lines: list[str], table: _Table, day: dt.date, skip: int | None = None) -> int:
    """Where a row dated ``day`` goes: after the last row on or before it."""
    after = None
    first_later = None
    for i in table.rows:
        if i == skip:
            continue
        e = _read_row(table, i, strip_eol(lines[i]))
        d = e.day if e is not None else None
        if d is None:
            continue
        if d <= day:
            after = i + 1
        elif first_later is None:
            first_later = i
    if after is not None:
        return after
    if first_later is not None:
        return first_later
    return table.end


def exchange_values(date: str, kind: str, item: str, occasion: str = "", note: str = "",
                    amount: str = "") -> dict[str, str]:
    return {DATE: date, KIND: kind, ITEM: item, OCCASION: occasion, NOTE: note, AMOUNT: amount}


def _new_table(values: dict[str, str]) -> tuple[_Table, list[str]]:
    columns = list(EXCHANGE_HEADER)
    if _one_line(values.get(AMOUNT, "")):
        columns.insert(columns.index("备注"), AMOUNT_COLUMN)
    table = _Table(0, 2, [_COLUMN_FIELDS[c] for c in columns])
    header = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    return table, header + [_row_text(table, values)]


def add_exchange(body: str, date: str, kind: str, item: str, occasion: str = "",
                 note: str = "", amount: str = "", newline: str = "\n") -> str:
    """Add a row to the 人情往来 table, in date order.

    With no table, one is made under the heading (after any text there);
    with no section, the section is added at the end of the notes."""
    _check_values(date, kind, item)
    values = exchange_values(date, kind, item, occasion, note, amount)
    lines = split_lines(body)
    sec, table = _exchange_table(lines)
    if sec is None:
        _table, content = _new_table(values)
        _append_section(lines, EXCHANGES, content, newline)
        return "".join(lines)
    if table is None:
        _table, content = _new_table(values)
        last_text = sec.heading
        for i in range(sec.heading + 1, sec.end):
            if strip_eol(lines[i]).strip():
                last_text = i
        at = last_text + 1
        if last_text == sec.heading:
            if at < len(lines) and at < sec.end and strip_eol(lines[at]).strip() == "":
                at += 1         # keep a blank line that follows the heading
        else:
            _insert(lines, at, "", newline)       # a blank line after the text
            at += 1
        for k, c in enumerate(content):
            _insert(lines, at + k, c, newline)
        after = at + len(content)
        if after < len(lines) and strip_eol(lines[after]).strip():
            lines.insert(after, newline)
        return "".join(lines)
    _ensure_columns(lines, table, {f for f, v in values.items() if _one_line(v)})
    at = _sorted_position(lines, table, _iso_day(date))
    _insert(lines, at, _row_text(table, values), newline)
    return "".join(lines)


def _row_at(lines: list[str], line: int, expected_raw: str) -> _Table:
    if not (0 <= line < len(lines)) or strip_eol(lines[line]) != expected_raw:
        raise LineMismatch("exchange row changed since it was read")
    _sec, table = _exchange_table(lines)
    if table is None or line not in table.rows:
        raise LineMismatch("line is not an exchange row")
    return table


def edit_exchange(body: str, line: int, expected_raw: str, date: str, kind: str, item: str,
                  occasion: str = "", note: str = "", amount: str = "", newline: str = "\n") -> str:
    """Rewrite the row at ``line``.  Columns the form does not know keep their
    text.  A new date moves the row to its place in date order."""
    _check_values(date, kind, item)
    lines = split_lines(body)
    table = _row_at(lines, line, expected_raw)
    values = exchange_values(date, kind, item, occasion, note, amount)
    old = _read_row(table, line, expected_raw)
    _ensure_columns(lines, table, {f for f, v in values.items() if _one_line(v)})
    new = _row_text(table, values, keep=_cells(strip_eol(lines[line])))
    if old is not None and old.date.strip() == date.strip():
        if new == expected_raw:
            return body
        lines[line] = new + line_ending(lines[line])
        return "".join(lines)
    moved = delete_exchange("".join(lines), line, strip_eol(lines[line]))
    lines = split_lines(moved)
    _sec, table = _exchange_table(lines)
    _insert(lines, _sorted_position(lines, table, _iso_day(date)), new, newline)
    return "".join(lines)


def delete_exchange(body: str, line: int, expected_raw: str) -> str:
    """Remove the row at ``line`` and nothing else."""
    lines = split_lines(body)
    _row_at(lines, line, expected_raw)
    if line == len(lines) - 1 and line > 0 and line_ending(lines[line]) == "":
        lines[line - 1] = strip_eol(lines[line - 1])
    del lines[line]
    return "".join(lines)


# ------------------------------------------------------------------- tasks
#
# A follow-up is a task-list line in 待跟进事项: ``- [ ] text`` while open,
# ``- [x] text`` once done, ``- [-] text`` when it is off.  Who promised it
# depends on the subheading it sits under (### 我答应对方的 / ### 对方答应我的).
# An optional due date sits at the end of the text as 「（截止 YYYY-MM-DD）」,
# which still reads naturally in the notes; a postponed one keeps its first
# date as 「（截止 YYYY-MM-DD，原定 YYYY-MM-DD）」.  The functions that change a
# line take the line's index and its text as it was read, and refuse with
# LineMismatch when the line has changed since.

def parse_due(text: str) -> tuple[str, dt.date | None, dt.date | None]:
    """``("寄书给他", due, first_due)`` for 「寄书给他（截止 …，原定 …）」.

    A date that does not exist (2027-02-30) is not a due date; the text is
    then returned whole, so nothing the person wrote is hidden."""
    m = _DUE_RE.search(text)
    if m:
        try:
            due = dt.date.fromisoformat(m.group("a") or m.group("b"))
            first = dt.date.fromisoformat(m.group("first")) if m.group("first") else None
        except ValueError:
            return text, None, None
        title = text[:m.start()].rstrip()
        if title:
            return title, due, (first if first != due else None)
    return text, None, None


def split_due(text: str) -> tuple[str, dt.date | None]:
    """``("寄书给他", date)`` for 「寄书给他（截止 2027-03-20）」."""
    title, due, _first = parse_due(text)
    return title, due


def task_text(title: str, due: dt.date | None = None, first_due: dt.date | None = None) -> str:
    """The text after ``[ ] `` for a follow-up, its due date and, once
    postponed, the date it was first due."""
    title = _one_line(title)
    if not title:
        raise BodyError("a follow-up needs some text")
    if due is None:
        return title
    if first_due is not None and first_due != due:
        return f"{title}（截止 {due.isoformat()}，原定 {first_due.isoformat()}）"
    return f"{title}（截止 {due.isoformat()}）"


def _subsections(lines: list[str], sec: Section) -> list[tuple[Section, str | None]]:
    """The subheadings of 待跟进事项, each with the direction it names (or None)."""
    out = []
    for s in sections(lines):
        if sec.heading < s.heading < sec.end and s.level == sec.level + 1:
            out.append((s, _SUBSECTION_NAMES.get(s.title)))
    return out


def list_tasks(body: str) -> list[Task]:
    lines = split_lines(body)
    sec = find_section(lines, PROMISES)
    if sec is None:
        return []
    hidden, _ = _fences(lines)
    direction_at = {}
    for sub, direction in _subsections(lines, sec):
        for i in range(sub.heading, sub.end):
            direction_at[i] = direction or MINE
    out = []
    for i in range(sec.heading + 1, sec.end):
        s = strip_eol(lines[i])
        if i in hidden:
            continue
        m = _TASK_RE.match(s)
        if m:
            text = m.group("rest")[1:].strip()
            out.append(Task(i, _state_of(m.group("mark")), text, s, direction_at.get(i, MINE)))
    return out


def _task_at(lines: list[str], line: int, expected_raw: str) -> re.Match:
    if not (0 <= line < len(lines)) or strip_eol(lines[line]) != expected_raw or line in _fences(lines)[0]:
        raise LineMismatch("task line changed since it was read")
    m = _TASK_RE.match(expected_raw)
    if not m:
        raise LineMismatch("line is not a task")
    return m


def set_state(body: str, line: int, expected_raw: str, state: str) -> str:
    """Mark the follow-up at ``line`` open, done or cancelled; the line must
    still read ``expected_raw``.  A done one stays ``x`` or ``X`` as written."""
    if state not in _MARKS:
        raise BodyError("unknown state")
    lines = split_lines(body)
    m = _task_at(lines, line, expected_raw)
    if _state_of(m.group("mark")) == state:
        return body
    lines[line] = m.group("lead") + _MARKS[state] + m.group("rest") + line_ending(lines[line])
    return "".join(lines)


def set_task(body: str, line: int, expected_raw: str, done: bool) -> str:
    """Check or uncheck the task at ``line``; the line must still read ``expected_raw``."""
    return set_state(body, line, expected_raw, DONE if done else OPEN)


def edit_task(body: str, line: int, expected_raw: str, title: str,
              due: dt.date | None = None) -> str:
    """Give the task at ``line`` new text and due date; its bullet and tick stay.

    The date it was first due is kept while it still has a later due date,
    so correcting the wording does not lose that it was postponed."""
    lines = split_lines(body)
    m = _task_at(lines, line, expected_raw)
    _old_title, _old_due, first = parse_due(m.group("rest")[1:].strip())
    new = m.group("lead") + m.group("mark") + "] " + task_text(title, due, first)
    if new == expected_raw:
        return body
    lines[line] = new + line_ending(lines[line])
    return "".join(lines)


def postpone_task(body: str, line: int, expected_raw: str, due: dt.date) -> str:
    """Move the follow-up at ``line`` to ``due``, keeping the date it was
    first due as 「原定」.  Moving it back to that date drops the record."""
    lines = split_lines(body)
    m = _task_at(lines, line, expected_raw)
    title, old_due, first = parse_due(m.group("rest")[1:].strip())
    first = first or old_due
    new = m.group("lead") + m.group("mark") + "] " + task_text(title, due, first)
    if new == expected_raw:
        return body
    lines[line] = new + line_ending(lines[line])
    return "".join(lines)


def delete_task(body: str, line: int, expected_raw: str) -> str:
    """Remove the task line at ``line`` and nothing else."""
    lines = split_lines(body)
    _task_at(lines, line, expected_raw)
    if line == len(lines) - 1 and line > 0 and line_ending(lines[line]) == "":
        # The last line had no newline; the one before it becomes the last.
        lines[line - 1] = strip_eol(lines[line - 1])
    del lines[line]
    return "".join(lines)


def _add_in(lines: list[str], heading: int, end: int, text: str, newline: str) -> None:
    """Add an open task to the part from ``heading`` up to ``end``.

    It goes after the last task there, keeping that task's bullet; with no
    task yet, after the part's last line of text (its heading when empty),
    keeping a blank line before whatever follows."""
    hidden, _ = _fences(lines)
    last_task = None
    last_text = heading
    for i in range(heading + 1, end):
        s = strip_eol(lines[i])
        if i not in hidden and _TASK_RE.match(s):
            last_task = i
        if s.strip():
            last_text = i
    if last_task is not None:
        m = _TASK_RE.match(strip_eol(lines[last_task]))
        _insert(lines, last_task + 1, m.group("lead") + " ] " + text, newline)
        return
    at = last_text + 1
    if last_text == heading and at < end and strip_eol(lines[at]).strip() == "":
        at += 1          # keep a blank line that follows the heading
    elif last_text != heading:
        _insert(lines, at, "", newline)      # a blank line after the section's text
        at += 1
    _insert(lines, at, "- [ ] " + text, newline)
    after = at + 1
    if after < len(lines) and strip_eol(lines[after]).strip():
        lines.insert(after, newline)


def _add_subsection(lines: list[str], sec: Section, before: int, name: str,
                    text: str, newline: str) -> None:
    """Start ``### name`` with one task, before line ``before`` of ``sec``."""
    last_text = sec.heading
    for i in range(sec.heading + 1, before):
        if strip_eol(lines[i]).strip():
            last_text = i
    block = ["#" * (sec.level + 1) + " " + name, "- [ ] " + text]
    at = last_text + 1
    if at < len(lines) and strip_eol(lines[at]).strip() == "" and at < before:
        at += 1          # reuse a blank line that is already there
    else:
        block.insert(0, "")
    for k, content in enumerate(block):
        _insert(lines, at + k, content, newline)
    after = at + len(block)
    if after < len(lines) and strip_eol(lines[after]).strip():
        lines.insert(after, newline)


def add_task(body: str, title: str, due: dt.date | None = None, direction: str = MINE,
             newline: str = "\n") -> str:
    """Add an open follow-up to 待跟进事项, under the heading for ``direction``.

    It goes after the last one already under that heading.  The user's own
    promises may also be a plain list right under 待跟进事项, as before there
    were two directions; a new one then joins that list.  A missing heading
    is added (我答应对方的 before 对方答应我的), and a missing section at
    the end of the notes."""
    if direction not in SUBSECTIONS:
        raise BodyError("unknown direction")
    lines = split_lines(body)
    hidden, unclosed = _fences(lines)
    if unclosed is not None:
        # Never append into an unterminated example, even if it contains
        # the only apparent section heading.
        prefix = add_task("".join(lines[:unclosed]), title, due, direction, newline)
        return prefix + "".join(lines[unclosed:])
    text = task_text(title, due)
    name = SUBSECTIONS[direction]
    sec = find_section(lines, PROMISES)
    if sec is None:
        _append_section(lines, PROMISES, [f"### {name}", "- [ ] " + text], newline)
        return "".join(lines)
    subs = _subsections(lines, sec)
    own = [s for s, d in subs if d == direction]
    if own:
        _add_in(lines, own[0].heading, own[0].end, text, newline)
        return "".join(lines)
    first_sub = subs[0][0].heading if subs else sec.end
    loose = any(i not in hidden and _TASK_RE.match(strip_eol(lines[i])) for i in range(sec.heading + 1, first_sub))
    if direction == MINE and loose:
        _add_in(lines, sec.heading, first_sub, text, newline)
        return "".join(lines)
    before = sec.end
    if direction == MINE:
        theirs = [s for s, d in subs if d == THEIRS]
        before = theirs[0].heading if theirs else sec.end
    _add_subsection(lines, sec, before, name, text, newline)
    return "".join(lines)


def append_observation(body: str, title: str, value: str, newline: str) -> str:
    lines = split_lines(body)
    sec = find_section(lines, title)
    entry = "- " + _one_line(value)
    if sec is None:
        _append_section(lines, title, [entry], newline)
    else:
        _insert(lines, sec.end, entry, newline)
    return "".join(lines)
