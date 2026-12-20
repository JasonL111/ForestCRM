"""Turning an email draft into something a mail program can open.

Nothing here opens anything; it only splits the draft and builds strings.
The GUI side is in ``gui/mailer.py``.

* The model writes the subject on the first line (``Subject: …``, ``主题：…``
  or the same word in another language, see prompts._CHANNEL_RULES); the
  rest is the body.  A draft without such a line has no subject.
* Addresses are checked against the WHATWG rule that the desktop portal
  also uses (xdg-desktop-portal, email.c).  Anything else (spaces, ``?``,
  ``&``, a second ``@``) is refused, so an address taken from a note can
  never add ``cc=``, ``bcc=``, ``attachment=`` or a body of its own to the
  link.  A non-ASCII domain is written in punycode first.
* ``mailto_url`` follows RFC 6068: UTF-8, percent-encoded, line breaks as
  ``%0D%0A`` and spaces as ``%20`` (never ``+``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# The portal refuses a subject over 200 characters or with a line break.
MAX_SUBJECT = 200
# Mail programs get the draft as a mailto link in the end (the portal
# backends build one too), on one command line.  Linux allows 128 KiB for
# one argument; stay far below it so no mail program has to cope with more.
# A longer body is left out of the link and copied to the clipboard instead.
MAX_URL = 16_000

_SUBJECT_WORDS = (
    "subject", "主题", "主題", "標題", "标题", "件名", "제목", "betreff", "objet",
    "asunto", "oggetto", "assunto", "onderwerp", "temat", "тема", "ämne", "emne",
    "aihe", "konu",
)
_SUBJECT_RE = re.compile(
    r"^[\s>#*_]*(?:" + "|".join(map(re.escape, _SUBJECT_WORDS)) + r")[\s*_]*[:：][\s*_]*(.*?)[\s*_]*$",
    re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+"
                       r"@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
                       r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")
_PLACEHOLDER_RE = re.compile(r"\[[^\[\]\n]{1,40}\]")
_SPLIT_RE = re.compile(r"[,;，；、\s]+")


@dataclass(frozen=True)
class Draft:
    subject: str
    body: str


def split_draft(text: str) -> Draft:
    """The subject line and the body of a draft the model wrote."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    subject = ""
    if i < len(lines):
        m = _SUBJECT_RE.match(lines[i])
        if m and len(m.group(1)) <= MAX_SUBJECT:
            subject = m.group(1).strip()
            i += 1
            while i < len(lines) and not lines[i].strip():
                i += 1
    body = "\n".join(lines[i:]).rstrip()
    return Draft(subject, body)


def placeholders(text: str) -> list[str]:
    """Bracketed blanks the model left, such as ``[我的名字]``."""
    seen: list[str] = []
    for m in _PLACEHOLDER_RE.finditer(text):
        if m.group(0) not in seen:
            seen.append(m.group(0))
    return seen


def clean_address(text: str) -> str | None:
    """One address as it may go to the mail program, or None."""
    s = str(text).strip()
    if s.lower().startswith("mailto:"):
        s = s[7:]
    if s.startswith("<") and s.endswith(">"):
        s = s[1:-1]
    if s.count("@") != 1 or len(s) > 254:
        return None
    local, domain = s.split("@")
    if not domain.isascii():
        try:
            domain = domain.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    s = f"{local}@{domain}"
    return s if _EMAIL_RE.match(s) else None


def parse_addresses(text: str) -> tuple[list[str], list[str]]:
    """Split what the user typed; returns (good, bad)."""
    good: list[str] = []
    bad: list[str] = []
    for part in _SPLIT_RE.split(text.strip()):
        if not part:
            continue
        a = clean_address(part)
        if a is None:
            bad.append(part)
        elif a not in good:
            good.append(a)
    return good, bad


def addresses_of(person) -> list[str]:
    """The good addresses in a person's 邮箱 (``Person.emails``), first one
    first.  Anything that would not pass ``clean_address`` is dropped."""
    found: list[str] = []
    for item in person.emails:
        for a in parse_addresses(item)[0]:
            if a not in found:
                found.append(a)
    return found


_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _enc(text: str) -> str:
    """Percent-encode UTF-8; only RFC 3986 unreserved characters stay as they are.
    Written out here so this module needs no URL library."""
    return "".join(chr(b) if b in _UNRESERVED else f"%{b:02X}" for b in text.encode("utf-8"))


def mailto_url(to: list[str], subject: str, body: str) -> str:
    """An RFC 6068 mailto link with only to, subject and body in it."""
    path = ",".join(_enc(a).replace("%40", "@") for a in to)
    query = []
    if subject:
        query.append("subject=" + _enc(subject))
    if body:
        crlf = body.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
        query.append("body=" + _enc(crlf))
    return "mailto:" + path + ("?" + "&".join(query) if query else "")


def fits(to: list[str], subject: str, body: str) -> bool:
    return len(mailto_url(to, subject, body)) <= MAX_URL
