"""Line-level YAML frontmatter parsing and minimal write-back.

The goal is byte-for-byte preservation: a document that is parsed and
rendered again without edits is identical to the input, and an edit to one
field regenerates only that field's line.

Values are read with PyYAML's ``BaseLoader`` so that nothing is type-guessed:
``no`` stays the string ``"no"`` and ``2027-01-14`` stays a string.  Only two
value shapes are editable: a scalar string and a flat list of strings written
on one line (``[a, b]``).  Anything else (multi-line values, nested mappings,
anchors, tags, block scalars) is kept verbatim and reported as not editable.

Error messages never contain note text, only key names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

__all__ = [
    "Document",
    "FieldLine",
    "FrontmatterError",
    "NoFrontmatter",
    "NotEditable",
    "DecodeError",
    "split_lines",
]

BOM = "﻿"

_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+\Z")
# A key line: starts at column 0 with something that is not a comment,
# list marker, quote or flow indicator, then a colon followed by space or EOL.
_KEY_RE = re.compile(r"^(?P<key>[^\s#'\"\[\]{},&*!|>%@`-][^:]*?|-[^\s:][^:]*?)[ \t]*:(?=[ \t]|$)")
# Letters in any script (so 「爱吃的菜」 can be a key), digits, "_" and "-".
_NEW_KEY_RE = re.compile(r"^[^\W\d][\w\-]*$")
# Values starting with these are kept verbatim (anchors, aliases, tags,
# block scalars, reserved indicators, nested block content).
_OPAQUE_START = set("&*!|>%@`")


class FrontmatterError(Exception):
    """Base class for frontmatter problems."""


class DecodeError(FrontmatterError):
    """The file is not valid UTF-8."""


class NoFrontmatter(FrontmatterError):
    """The document has no (closed) frontmatter block."""


class NotEditable(FrontmatterError):
    """The field exists but its value uses a form we keep verbatim."""

    def __init__(self, key: str):
        super().__init__(f"field {key!r} uses a form that is kept as written")
        self.key = key


def split_lines(text: str) -> list[str]:
    """Split into lines, each keeping its own line ending (\\r\\n, \\n, \\r)."""
    return _LINE_RE.findall(text)


def line_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n") or line.endswith("\r"):
        return line[-1]
    return ""


def strip_eol(line: str) -> str:
    return line[: len(line) - len(line_ending(line))]


def dominant_newline(text: str) -> str:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    best = max((crlf, "\r\n"), (lf, "\n"), (cr, "\r"))
    return best[1] if best[0] > 0 else "\n"


def _load(text: str):
    try:
        return yaml.load(text, Loader=yaml.BaseLoader)
    except RecursionError:
        raise FrontmatterError("frontmatter nesting limit") from None


Value = str | list[str]


@dataclass
class FieldLine:
    """One logical line (or block) of the frontmatter.

    ``kind`` is one of ``"field"``, ``"comment"``, ``"blank"``, ``"other"``.
    ``raw`` is the exact original text including its line ending(s).
    For fields, ``value`` is ``None`` when the value is kept verbatim.
    """

    kind: str
    raw: str
    key: str | None = None
    value: Value | None = None
    prefix: str = ""   # "key:" exactly as written
    comment: str = ""  # trailing "  # ..." including leading whitespace
    shown: Value | None = None  # read-only value of a verbatim block, if simple

    @property
    def editable(self) -> bool:
        return self.kind == "field" and self.value is not None


def _parse_value(tail: str) -> tuple[Value | None, str]:
    """Parse the text after ``key:``.  Returns (value or None, trailing comment)."""
    v = tail.strip()
    if v == "":
        return "", ""
    if v.startswith("#"):
        return "", tail
    if v[0] in _OPAQUE_START:
        return None, ""
    try:
        loaded = _load(v)
    except yaml.YAMLError:
        return None, ""
    if loaded is None:
        loaded = ""
    if isinstance(loaded, list):
        if not all(isinstance(i, str) for i in loaded):
            return None, ""
    elif not isinstance(loaded, str):
        return None, ""
    # Use the end of the last real token, including a closing quote or ].
    comment = ""
    if "#" in v:
        end = max(t.end_mark.index for t in yaml.scan(v, Loader=yaml.BaseLoader)
                  if not isinstance(t, yaml.tokens.StreamEndToken))
        if v[end:].lstrip().startswith("#"):
            comment = tail[len(tail) - len(tail.lstrip()) + end:]
    return loaded, comment


# ---------------------------------------------------------------- rendering

def _yaml_printable(ch: str) -> bool:
    o = ord(ch)
    if ch in "\t\n\r\x85  ﻿":
        return False
    return (
        0x20 <= o <= 0x7E
        or 0xA0 <= o <= 0xD7FF
        or 0xE000 <= o <= 0xFFFD
        or 0x10000 <= o <= 0x10FFFF
    )


def _double_quote(s: str) -> str:
    out = ['"']
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif _yaml_printable(ch):
            out.append(ch)
        else:
            o = ord(ch)
            if o <= 0xFF:
                out.append(f"\\x{o:02x}")
            elif o <= 0xFFFF:
                out.append(f"\\u{o:04x}")
            else:
                out.append(f"\\U{o:08x}")
    out.append('"')
    return "".join(out)


_PLAIN_BAD_START = set("-?:,[]{}#&*!|>'\"%@`~")


def _render_scalar(s: str, flow: bool) -> str:
    if s == "":
        return '""' if flow else ""
    plain = (
        s == s.strip()
        and s[0] not in _PLAIN_BAD_START
        and ": " not in s
        and " #" not in s
        and not s.endswith(":")
        and all(_yaml_printable(c) for c in s)
    )
    if plain and flow and any(c in s for c in ",[]{}"):
        plain = False
    if plain:
        try:
            ok = (_load(f"[{s}]") == [s]) if flow else (_load(s) == s)
        except yaml.YAMLError:
            ok = False
        if ok:
            return s
    return _double_quote(s)


def render_value(value: Value) -> str:
    """Render a value as it appears after ``key: `` (empty for empty string)."""
    if isinstance(value, list):
        return "[" + ", ".join(_render_scalar(i, flow=True) for i in value) + "]"
    return _render_scalar(value, flow=False)


def _check_value(value: object) -> Value:
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(i, str) for i in value):
        return list(value)
    raise TypeError("frontmatter values must be str or list[str]")


# ----------------------------------------------------------------- document

class Document:
    """A Markdown file with optional YAML frontmatter, kept line-by-line."""

    def __init__(self) -> None:
        self._validate_yaml = False
        self.bom: str = ""
        self.has_frontmatter: bool = False
        self.open_line: str = ""
        self.close_line: str = ""
        self.lines: list[FieldLine] = []
        self.body: str = ""
        self.newline: str = "\n"
        self.problem: str | None = None  # e.g. "unclosed" frontmatter

    # -- parsing
    @classmethod
    def from_bytes(cls, data: bytes) -> "Document":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise DecodeError("file is not valid UTF-8") from None
        return cls.parse(text)

    @classmethod
    def parse(cls, text: str) -> "Document":
        doc = cls()
        if text.startswith(BOM):
            doc.bom = BOM
            text = text[1:]
        doc.newline = dominant_newline(text)
        lines = split_lines(text)
        if not lines or strip_eol(lines[0]).rstrip() != "---":
            doc.body = text
            return doc
        close = None
        for i in range(1, len(lines)):
            if strip_eol(lines[i]).rstrip() in ("---", "..."):
                close = i
                break
        if close is None:
            doc.body = text
            doc.problem = "unclosed"
            return doc
        doc.has_frontmatter = True
        doc.open_line = lines[0]
        doc.close_line = lines[close]
        metadata = "".join(lines[1:close])
        try:
            root = yaml.compose(metadata, Loader=yaml.BaseLoader)
        except yaml.YAMLError:
            root = None  # preserve legacy non-YAML lines verbatim
        except RecursionError:
            raise FrontmatterError("frontmatter nesting limit") from None
        else:
            doc._validate_yaml = True
        doc.lines = _parse_block(lines[1:close], root)
        doc.body = "".join(lines[close + 1:])
        return doc

    # -- rendering
    def render(self) -> str:
        if not self.has_frontmatter:
            return self.body
        return (
            self.open_line
            + "".join(l.raw for l in self.lines)
            + self.close_line
            + self.body
        )

    def to_bytes(self) -> bytes:
        if self._validate_yaml:
            try:
                yaml.compose("".join(line.raw for line in self.lines), Loader=yaml.BaseLoader)
            except (yaml.YAMLError, RecursionError):
                raise FrontmatterError("invalid frontmatter after edit") from None
        return (self.bom + self.render()).encode("utf-8")

    # -- field access
    def _find(self, key: str) -> FieldLine | None:
        for l in self.lines:
            if l.kind == "field" and l.key == key:
                return l
        return None

    def keys(self) -> list[str]:
        seen: list[str] = []
        for l in self.lines:
            if l.kind == "field" and l.key not in seen:
                seen.append(l.key)
        return seen

    def has(self, key: str) -> bool:
        return self._find(key) is not None

    def get(self, key: str, default=None):
        """Value of the first line with this key.

        For a verbatim multi-line value that is still a plain string or list
        (for example a block-style list), the read-only value is returned;
        ``is_editable`` tells whether it can be changed.  ``default`` if the
        key is absent or its value has a form we do not interpret.
        """
        l = self._find(key)
        if l is None:
            return default
        v = l.value if l.value is not None else l.shown
        if v is None:
            return default
        return list(v) if isinstance(v, list) else v

    def is_editable(self, key: str) -> bool:
        l = self._find(key)
        return l is None or l.editable

    def set(self, key: str, value: Value) -> bool:
        """Set a field.  Returns True if the document changed.

        Only the line for ``key`` is regenerated; a new key is appended at the
        end of the frontmatter.  Trailing comments on the line are kept.
        """
        value = _check_value(value)
        if not self.has_frontmatter:
            raise NoFrontmatter("document has no frontmatter")
        l = self._find(key)
        if l is None:
            if not _NEW_KEY_RE.match(key):
                raise ValueError("invalid new key name")
            rendered = render_value(value)
            text = f"{key}:" + (f" {rendered}" if rendered else "")
            new = FieldLine("field", text + self.newline, key, value, f"{key}:", "")
            _verify(new)
            self.lines.append(new)
            return True
        if l.value is None:
            raise NotEditable(key)
        if l.value == value:
            return False
        rendered = render_value(value)
        eol = line_ending(l.raw)
        text = l.prefix + (f" {rendered}" if rendered else "") + l.comment
        candidate = FieldLine("field", text + eol, key, value, l.prefix, l.comment)
        _verify(candidate)
        l.raw, l.value = candidate.raw, value
        return True

    def remove(self, key: str) -> bool:
        """Remove the first line (or verbatim block) for ``key``.  Returns
        True if there was one.  Every other line stays byte for byte."""
        l = self._find(key)
        if l is None:
            return False
        del self.lines[next(i for i, x in enumerate(self.lines) if x is l)]
        return True

    def set_body(self, body: str) -> None:
        if self.has_frontmatter and body and line_ending(self.close_line) == "":
            self.close_line += self.newline
        self.body = body


def _verify(line: FieldLine) -> None:
    """Re-parse a generated line and make sure it reads back the same."""
    parsed = _parse_block(split_lines(line.raw))
    if (
        len(parsed) != 1
        or parsed[0].kind != "field"
        or parsed[0].key != line.key
        or parsed[0].value != line.value
    ):
        raise FrontmatterError(f"could not write field {line.key!r} safely")


def _block_value(block: str, key: str) -> Value | None:
    """Read (never write) a multi-line value such as a block-style list."""
    try:
        loaded = _load(block)
    except yaml.YAMLError:
        return None
    if not isinstance(loaded, dict) or list(loaded) != [key]:
        return None
    v = loaded[key]
    if isinstance(v, str):
        return v
    if isinstance(v, list) and all(isinstance(i, str) for i in v):
        return v
    return None


def _is_continuation(content: str) -> bool:
    return content[:1] in (" ", "\t") or content.startswith("- ") or content == "-"


def _parse_block(lines: list[str], root=None) -> list[FieldLine]:
    # A block sequence can start at column zero after comments or blanks.
    # YAML end marks are exclusive and may point at the following key.
    ends = {}
    if isinstance(root, yaml.MappingNode):
        for key, value in root.value:
            mark = value.end_mark
            ends[key.start_mark.line] = mark.line + bool(mark.column)

    out: list[FieldLine] = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = strip_eol(raw)
        if s.strip() == "":
            out.append(FieldLine("blank", raw))
            i += 1
            continue
        if s.lstrip().startswith("#"):
            out.append(FieldLine("comment", raw))
            i += 1
            continue
        m = _KEY_RE.match(s)
        if not m:
            out.append(FieldLine("other", raw))
            i += 1
            continue
        key = m.group("key")
        prefix = s[: m.end()]
        j = max(i + 1, ends.get(i, 0))
        while j < len(lines) and _is_continuation(strip_eol(lines[j])):
            j += 1
        if j > i + 1:
            block = "".join(lines[i:j])
            out.append(FieldLine("field", block, key, None, prefix, shown=_block_value(block, key)))
            i = j
            continue
        value, comment = _parse_value(s[m.end():])
        out.append(FieldLine("field", raw, key, value, prefix, comment))
        i += 1
    return out
