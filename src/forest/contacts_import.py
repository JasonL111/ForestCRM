"""Read contacts exported by phones and mail programs: vCard (.vcf) and CSV.

Everything here is pure Python and writes nothing.  ``read_source`` reads
the picked file (bounded, regular files only), ``parse`` turns its bytes
into ``Contact`` records, ``plan`` lines them up against the library and
marks likely duplicates, and ``new_fields`` / ``merge`` say what would be
written.  The window shows the plan and writes only after the user confirms.

The files come from elsewhere, so they are treated as untrusted:

* only the standard library parses them (``csv``, ``base64``, ``quopri``);
  nothing is executed, and a photo given as a link is never fetched;
* sizes are capped (the file, the number of contacts, each value, each
  embedded photo), and a decoding error drops the value, not the import;
* every value becomes one printable line (control characters, newlines and
  bidirectional overrides are removed), so it can't break the frontmatter or
  disguise itself;
* file names are made here from ``[a-z0-9-]`` only (see ``vault.naming``)
  and never reuse a name that exists; field keys from CSV headers never
  land on forest's own bookkeeping fields (contact dates, important dates).
"""

from __future__ import annotations

import base64
import binascii
import codecs
import csv
import io
import os
import quopri
import re
import stat
import unicodedata
from dataclasses import dataclass, field

from .gui import labels as L
from .vault.frontmatter import _NEW_KEY_RE, _yaml_printable
from .vault.naming import MAX_LEN as STEM_MAX, is_valid_stem, suggest_stem

MAX_FILE_BYTES = 64 * 1024 * 1024        # a phone's whole address book with photos fits
MAX_CONTACTS = 10_000
MAX_PHOTO_BYTES = 4 * 1024 * 1024        # decoded; forest keeps a 256 px JPEG anyway
MAX_VALUE = 500                          # characters in one stored value
MAX_NOTE = 4000
MAX_LIST = 20                            # phones, emails, aliases or tags per contact
MAX_CUSTOM = 40                          # extra fields per contact
MAX_KEY = 40
CSV_FIELD_LIMIT = 1024 * 1024

VCARD, CSV = "vcard", "csv"

# Keys forest itself keeps up to date or reads as structured data.  A CSV
# column or a custom label never writes to them; built-in fields that hold
# what the column says (org, role, location, …) are fine.
RESERVED_KEYS = {"name", "aliases", "tags", "email", "phone", "met", "last_contact",
                 "next_contact", "next_reason", "important_dates"}

# Text-encoding names a vCard may give in CHARSET, and what Python calls them.
# Anything else is read as UTF-8: no codec is looked up by a name from the file.
CHARSETS = {
    "utf-8": "utf-8", "utf8": "utf-8", "us-ascii": "ascii", "ascii": "ascii",
    "gb2312": "gb18030", "gbk": "gb18030", "gb18030": "gb18030", "cp936": "gb18030",
    "big5": "big5", "big5-hkscs": "big5hkscs", "shift_jis": "shift_jis", "sjis": "shift_jis",
    "euc-jp": "euc_jp", "euc-kr": "euc_kr", "iso-8859-1": "latin-1", "latin1": "latin-1",
    "windows-1252": "cp1252", "cp1252": "cp1252", "iso-8859-15": "iso8859_15",
    "utf-16": "utf-16", "utf-16le": "utf-16-le", "utf-16be": "utf-16-be",
}


class ContactsError(Exception):
    """Why a file can't be imported, as a short reason code (see the window)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason     # "unreadable", "not-file", "too-large", "encoding", "format", "empty"


@dataclass
class Contact:
    name: str = ""
    phonetic: str = ""                    # a romanised name, only used for the file name
    aliases: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)   # key -> one-line value
    photo: bytes | None = None
    source: int = 0                       # card number or CSV row, from 1
    overflow: set[str] = field(default_factory=set)

    def add_item(self, key, value, limit):
        items = {"email": self.emails, "phone": self.phones, "aliases": self.aliases, "tags": self.tags}[key]
        value = clean(value, limit)
        if not value or value in items:
            return
        if len(items) < MAX_LIST:
            items.append(value)
        else:
            self.overflow.add(key)


@dataclass
class ParseResult:
    kind: str
    encoding: str
    contacts: list[Contact]
    without_name: int = 0                 # entries with no name, email or phone
    photo_links: int = 0                  # photos given as links, not fetched
    truncated: bool = False               # more than MAX_CONTACTS
    custom_keys: list[str] = field(default_factory=list)   # CSV columns kept as 资料


# ------------------------------------------------------------------ reading

def read_source(path: str | os.PathLike) -> bytes:
    """The bytes of the picked file: a regular file of at most MAX_FILE_BYTES.
    O_NONBLOCK keeps a FIFO from hanging the window."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise ContactsError("unreadable") from None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise ContactsError("not-file")
    with os.fdopen(fd, "rb") as f:
        if st.st_size > MAX_FILE_BYTES:
            raise ContactsError("too-large")
        try:
            data = f.read(MAX_FILE_BYTES + 1)
        except OSError:
            raise ContactsError("unreadable") from None
    if len(data) > MAX_FILE_BYTES:
        raise ContactsError("too-large")
    return data


def decode_text(data: bytes) -> tuple[str, str]:
    """Text and the encoding it was read with.  A BOM decides; otherwise
    UTF-8, then GB18030 (what Chinese Excel and WPS save as GBK), then
    Windows-1252 (Outlook's CSV in Western Windows)."""
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
                     (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(enc), enc.replace("-sig", "")
            except UnicodeDecodeError:
                raise ContactsError("encoding") from None
    for enc in ("utf-8", "gb18030", "cp1252"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ContactsError("encoding")


def detect_kind(data: bytes, filename: str = "") -> str:
    head = data[:4096].lstrip(codecs.BOM_UTF8)
    if b"BEGIN:VCARD" in head.upper() or b"B\x00E\x00G\x00I\x00N\x00:\x00V\x00C" in head.upper():
        return VCARD
    if filename.lower().endswith((".vcf", ".vcard")):
        return VCARD
    return CSV


def parse(data: bytes, filename: str = "") -> ParseResult:
    kind = detect_kind(data, filename)
    text, enc = decode_text(data)
    result = parse_vcard(text) if kind == VCARD else parse_csv(text)
    result.encoding = enc
    if not result.contacts and not result.without_name:
        raise ContactsError("empty")
    return result


# ------------------------------------------------------------------ values

_BIDI = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩"))
_SPACES = re.compile(r"\s+")


def clean(text: str, limit: int = MAX_VALUE) -> str:
    """One printable line: newlines and tabs become spaces, other control
    and bidi-override characters are dropped, runs of spaces shrink."""
    text = text.translate(_BIDI)
    text = "".join(c if _yaml_printable(c) else (" " if c.isspace() or c in "\x85  " else "")
                   for c in text)
    text = _SPACES.sub(" ", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _add(items: list[str], value: str, limit: int = MAX_VALUE) -> None:
    v = clean(value, limit)
    if v and v not in items and len(items) < MAX_LIST:
        items.append(v)


def _clean_tag(value: str) -> str:
    # The tag editor splits on commas; a tag never contains one.
    return clean(re.sub(r"[,，、]", " ", value), 60)


def _has_cjk(text: str) -> bool:
    return any("㐀" <= c <= "鿿" or "豈" <= c <= "﫿" or "぀" <= c <= "ヿ"
               or "가" <= c <= "힯" for c in text)


def join_name(family: str, given: str, middle: str = "") -> str:
    """王 + 晓 → 王晓; Alex + Morgan → Alex Morgan."""
    family, given, middle = (clean(s) for s in (family, given, middle))
    if _has_cjk(family + given + middle):
        return family + middle + given
    return " ".join(s for s in (given, middle, family) if s)


_ISO_DAY = re.compile(r"^(\d{4})-?(\d{2})-?(\d{2})(?:T.*)?$")
_NO_YEAR = re.compile(r"^--(\d{2})-?(\d{2})$")
_SLASHED = re.compile(r"^(\d{1,4})[/.](\d{1,2})[/.](\d{1,4})$")


def birthday(text: str) -> str:
    """A date as forest writes it: 1998-05-20, or 05-20 without a year.
    Text that isn't a recognisable date is kept as written."""
    t = clean(text, 40)
    if not t or t in ("0/0/00", "00/00/00", "0000-00-00"):
        return ""
    if (m := _ISO_DAY.match(t)):
        y, mo, d = m.groups()
        if y in ("1604", "0000", "1900") and t.startswith(y):   # Apple / Outlook "no year"
            return f"{mo}-{d}"
        return f"{y}-{mo}-{d}"
    if (m := _NO_YEAR.match(t)):
        return "-".join(m.groups())
    if (m := _SLASHED.match(t)):
        a, b, c = m.groups()
        if len(a) == 4:                       # 1998/5/20
            return f"{a}-{int(b):02d}-{int(c):02d}"
        if len(c) == 4:                       # 5/20/1998 (Outlook), or 20/5/1998
            mo, d = (int(a), int(b)) if int(a) <= 12 else (int(b), int(a))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{c}-{mo:02d}-{d:02d}"
    return t


def place(city: str, region: str, country: str) -> str:
    """常驻地 from an address: city, region and country, without repeats."""
    parts: list[str] = []
    for p in (city, region, country):
        p = clean(p, 80)
        if p and p.casefold() not in (x.casefold() for x in parts):
            parts.append(p)
    return ", ".join(parts)


def _set_field(c: Contact, key: str, value: str, limit: int = MAX_VALUE) -> None:
    value = clean(value, limit)
    if not value or key in RESERVED_KEYS:
        return
    if key in c.fields:
        if value.casefold() not in c.fields[key].casefold():
            c.fields[key] = clean(f"{c.fields[key]}; {value}", limit)
    elif len(c.fields) < MAX_CUSTOM:
        c.fields[key] = value


def _finish(c: Contact) -> bool:
    """Fill the name from what there is; False if the entry has nothing."""
    if not c.name:
        c.name = c.fields.get("org", "") or (c.aliases[0] if c.aliases else "") \
            or (c.emails[0] if c.emails else "") or (c.phones[0] if c.phones else "")
    c.name = clean(c.name, 120)
    if c.name in c.aliases:
        c.aliases.remove(c.name)
    return bool(c.name)


# ------------------------------------------------------------------ vCard

@dataclass
class _Prop:
    name: str
    params: dict[str, list[str]]
    value: str


def _split_params(text: str) -> list[str]:
    out, cur, quoted = [], [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        elif ch == ";" and not quoted:
            out.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    out.append("".join(cur))
    return out


def _parse_line(line: str) -> _Prop | None:
    # The value starts at the first colon outside quotes.
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            head, value = line[:i], line[i + 1:]
            break
    else:
        return None
    parts = _split_params(head)
    name = parts[0].rsplit(".", 1)[-1].strip().upper()     # drop an "item1." group
    params: dict[str, list[str]] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            k = k.strip().upper()
            params.setdefault(k, []).extend(x.strip().strip('"') for x in v.split(","))
        elif p.strip():                                     # vCard 2.1: TEL;CELL;PREF
            params.setdefault("TYPE", []).append(p.strip())
    return _Prop(name, params, value)


def _unfold(text: str) -> list[str]:
    """Logical lines.  A line starting with a space or tab continues the
    previous one; in vCard 2.1, a quoted-printable value ending in "=" goes
    on to the next line."""
    out: list[str] = []
    qp_open = False
    for raw in text.splitlines():
        if out and raw[:1] in (" ", "\t") and not qp_open:
            out[-1] += raw[1:]
            continue
        if qp_open and out:
            out[-1] = out[-1][:-1] + raw
        else:
            out.append(raw)
        head = out[-1].split(":", 1)[0].upper()
        qp_open = "QUOTED-PRINTABLE" in head and out[-1].endswith("=")
    return out


_ESCAPES = {"n": " ", "N": " ", ",": ",", ";": ";", "\\": "\\"}


def _split_value(value: str, sep: str) -> list[str]:
    """Split on unescaped ``sep`` and undo backslash escapes."""
    out, cur, i = [], [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            cur.append(_ESCAPES.get(value[i + 1], value[i + 1]))
            i += 2
            continue
        if ch == sep:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    return out


def _text(prop: _Prop) -> str:
    """The property's value as text, quoted-printable and charset applied
    (vCard 2.1); escapes are left for ``_split_value``."""
    enc = [e.upper() for e in prop.params.get("ENCODING", [])]
    if "QUOTED-PRINTABLE" not in enc:
        return prop.value
    charset = (prop.params.get("CHARSET") or ["utf-8"])[0].lower()
    try:
        raw = quopri.decodestring(prop.value.encode("latin-1", "replace"))
    except (ValueError, binascii.Error):
        return ""
    return raw.decode(CHARSETS.get(charset, "utf-8"), "replace")


def _one(prop: _Prop) -> str:
    return "".join(_split_value(_text(prop), "\x00"))     # unescape, don't split


def _photo(prop: _Prop) -> tuple[bytes | None, bool]:
    """(embedded picture bytes, given as a link).  Links are never fetched."""
    value = prop.value.strip()
    enc = [e.upper() for e in prop.params.get("ENCODING", [])]
    if value.lower().startswith("data:"):
        meta, _, payload = value.partition(",")
        if ";base64" not in meta.lower():
            return None, False
        value = payload
    elif not ({"B", "BASE64"} & set(enc)):
        return None, bool(value)          # VALUE=uri:https://… or a bare link
    value = re.sub(r"\s+", "", value)
    if len(value) > MAX_PHOTO_BYTES * 4 // 3 + 4:
        return None, False
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return None, False
    return (data if 0 < len(data) <= MAX_PHOTO_BYTES else None), False


def _vcard_contact(props: list[_Prop], number: int, result: ParseResult) -> None:
    c = Contact(source=number)
    family = given = middle = ""
    phonetic: dict[str, str] = {}
    urls: list[str] = []
    title = role = ""
    for p in props:
        n = p.name
        if n == "FN":
            c.name = clean(_one(p), 120)
        elif n == "N":
            parts = _split_value(_text(p), ";") + ["", "", ""]
            family, given, middle = parts[0], parts[1], parts[2]
        elif n == "NICKNAME":
            for alias in _split_value(_text(p), ","):
                c.add_item("aliases", alias, 120)
        elif n in ("X-PHONETIC-FIRST-NAME", "X-PHONETIC-LAST-NAME", "X-PHONETIC-MIDDLE-NAME"):
            phonetic[n] = _one(p)
        elif n == "SORT-STRING" and "X-PHONETIC-LAST-NAME" not in phonetic:
            phonetic["SORT"] = _one(p)
        elif n == "TEL":
            v = _one(p)
            c.add_item("phone", v[4:] if v.lower().startswith("tel:") else v, 60)
        elif n == "EMAIL":
            v = _one(p)
            c.add_item("email", v[7:] if v.lower().startswith("mailto:") else v, 254)
        elif n == "ORG":
            parts = [clean(s) for s in _split_value(_text(p), ";")]
            _set_field(c, "org", parts[0] if parts else "")
            _set_field(c, "department", " ".join(s for s in parts[1:] if s))
        elif n == "TITLE":
            title = _one(p)
        elif n == "ROLE":
            role = _one(p)
        elif n == "BDAY":
            _set_field(c, "birthday", birthday(_one(p)), 40)
        elif n in ("ANNIVERSARY", "X-ANNIVERSARY", "X-MS-ANNIVERSARY"):
            _set_field(c, "anniversary", birthday(_one(p)), 40)
        elif n == "ADR":
            parts = [clean(s) for s in _split_value(_text(p), ";")] + [""] * 7
            pobox, ext, street, city, region, code, country = parts[:7]
            if "location" not in c.fields:
                _set_field(c, "location", place(city, region, country))
            if street and "address" not in c.fields:
                tail = " ".join(s for s in (city, region, code) if s)
                _set_field(c, "address", ", ".join(s for s in (street, ext, pobox, tail, country) if s))
        elif n == "NOTE":
            _set_field(c, "notes", _one(p), MAX_NOTE)
        elif n == "URL":
            _add(urls, _one(p), 300)
        elif n == "CATEGORIES":
            for tag in _split_value(_text(p), ","):
                c.add_item("tags", _clean_tag(tag), 60)
        elif n == "PHOTO" and c.photo is None:
            data, link = _photo(p)
            c.photo = data
            result.photo_links += link
    if not c.name:                             # FN wins; N is only how it was split
        c.name = join_name(family, given, middle)
    _set_field(c, "role", title or role)
    if urls:
        _set_field(c, "website", " ".join(urls))
    if "SORT" in phonetic:
        c.phonetic = clean(phonetic["SORT"])
    else:
        c.phonetic = clean(" ".join(phonetic.get(k, "") for k in
                                    ("X-PHONETIC-LAST-NAME", "X-PHONETIC-MIDDLE-NAME", "X-PHONETIC-FIRST-NAME")))
    if _finish(c):
        result.contacts.append(c)
    else:
        result.without_name += 1


def parse_vcard(text: str) -> ParseResult:
    result = ParseResult(VCARD, "", [])
    depth, props, number, seen = 0, [], 0, False
    for line in _unfold(text):
        stripped = line.strip()
        upper = stripped.upper()
        if upper == "BEGIN:VCARD":
            depth += 1
            seen = True
            if depth == 1:
                props = []
            continue
        if upper == "END:VCARD":
            if depth == 1:
                number += 1
                if len(result.contacts) >= MAX_CONTACTS:
                    result.truncated = True
                    break
                _vcard_contact(props, number, result)
            depth = max(depth - 1, 0)
            continue
        if depth == 1 and stripped and len(props) < 2000:   # a nested card (AGENT) is skipped
            prop = _parse_line(line)
            if prop is not None:
                props.append(prop)
    if not seen:
        raise ContactsError("format")
    return result


# ------------------------------------------------------------------ CSV

def _norm(header: str) -> str:
    h = unicodedata.normalize("NFKC", header).casefold().strip().strip("﻿")
    return _SPACES.sub(" ", h.replace("_", " "))


# Column names that mean the same thing in Google Contacts, Outlook, Apple,
# QQ/WeChat/WPS exports and hand-made sheets.  Matched after _norm().
_COLUMNS: dict[str, str] = {}
for _target, _names in {
    "name": ["name", "full name", "display name", "contact name", "姓名", "名字", "全名",
             "联系人", "联系人姓名", "显示名称"],
    "given": ["first name", "given name", "firstname", "名"],
    "family": ["last name", "family name", "surname", "lastname", "姓"],
    "middle": ["middle name", "additional name"],
    "phonetic_given": ["phonetic first name", "given name yomi", "yomi first name", "名字拼音"],
    "phonetic_family": ["phonetic last name", "family name yomi", "yomi last name", "姓氏拼音"],
    "phonetic_middle": ["phonetic middle name", "additional name yomi"],
    "phonetic": ["yomi name", "phonetic name", "拼音"],
    "department": ["department", "organization department", "部门"],
    "alias": ["nickname", "nick name", "昵称", "别名"],
    "email": ["email", "e-mail", "email address", "e-mail address", "mail", "邮箱", "电子邮件",
              "电子邮箱", "邮件", "邮件地址", "电子邮件地址"],
    "phone": ["phone", "telephone", "tel", "mobile", "mobile phone", "cell", "cell phone",
              "phone number", "手机", "手机号", "手机号码", "电话", "电话号码", "移动电话",
              "联系电话", "办公电话", "工作电话", "住宅电话", "家庭电话"],
    "org": ["company", "organization", "organisation", "organization name", "company name",
            "公司", "单位", "工作单位", "组织", "公司名称"],
    "role": ["job title", "organization title", "position", "职位", "职务", "头衔"],
    "birthday": ["birthday", "birth date", "date of birth", "dob", "生日", "出生日期"],
    "notes": ["notes", "note", "comments", "备注", "说明", "附注"],
    "tags": ["labels", "group membership", "categories", "groups", "tags", "分组", "群组",
             "标签", "分类"],
    "website": ["website", "web page", "web site", "url", "homepage", "personal web page",
                "网站", "主页", "个人主页"],
    "address": ["address", "地址", "住址", "通讯地址", "家庭住址", "home address", "work address"],
    "city": ["city", "城市", "所在城市"],
    "region": ["state", "province", "region", "省份", "省", "地区"],
    "country": ["country", "country/region", "国家", "国家/地区"],
    "location": ["location", "常驻地", "所在地"],
    "photo": ["photo", "头像"],
}.items():
    for _n in _names:
        _COLUMNS[_n] = _target

# Columns that carry nothing a person file needs (Outlook and Google bookkeeping).
_IGNORED = {"name prefix", "prefix", "name suffix", "suffix", "initials", "file as",
            "priority", "sensitivity", "private", "mileage", "billing information",
            "directory server", "e-mail type", "e-mail display name", "e-mail 2 type",
            "e-mail 2 display name", "e-mail 3 type", "e-mail 3 display name",
            "user 1", "user 2", "user 3", "user 4", "keywords", "internet free busy",
            "government id number", "account", "gender"}
_IGNORED_VALUES = {"normal", "unspecified", "false", "0/0/00", "0/0/0000"}

_PAIR = re.compile(r"^(.*?)\s*(\d+)\s*-\s*(value|label|type|formatted|street|city|po box|region|"
                   r"postal code|country|extended address|name|title|department|symbol|location|"
                   r"job description|yomi name)$")
# Outlook's address columns: "Home Street", "Business Country/Region", …
_OUTLOOK_ADR = re.compile(r"^(home|business|other) (street|street 2|street 3|city|state|"
                          r"postal code|country/region|address po box)$")


@dataclass
class _Column:
    index: int
    header: str
    target: str            # a mapping above, "pair", "adr", "custom" or "ignore"
    group: str = ""        # the "Address 1" / "Home" / "Custom Field 2" part
    part: str = ""         # the "City" / "Value" / "Label" part
    key: str = ""          # custom: the field key


def custom_key(label: str, taken: set[str] = frozenset()) -> str | None:
    """The 资料 key for a column or label nobody maps: a known label finds
    its key (「微信」→ wechat), anything else keeps its own words."""
    label = clean(label, 80)
    if not label:
        return None
    key = L.key_for_name(label)
    if key is None:
        key = re.sub(r"[^\w\-]+", "_", label).strip("_-")
        if key and not _NEW_KEY_RE.match(key):
            key = "f_" + key
    if not key or not _NEW_KEY_RE.match(key):
        return None
    key = key[:MAX_KEY].rstrip("_-")
    if key in RESERVED_KEYS:
        key = f"{key}_imported"
    return key


def classify(headers: list[str]) -> list[_Column]:
    normed = [_norm(h) for h in headers]
    has_job_title = "job title" in normed
    cols: list[_Column] = []
    for i, (header, h) in enumerate(zip(headers, normed)):
        if not h:
            cols.append(_Column(i, header, "ignore"))
            continue
        if h == "title":                       # Outlook's "Title" is Mr./Dr.
            cols.append(_Column(i, header, "ignore" if has_job_title else "role"))
            continue
        if h in _IGNORED:
            cols.append(_Column(i, header, "ignore"))
            continue
        if h in _COLUMNS:
            cols.append(_Column(i, header, _COLUMNS[h]))
            continue
        if (m := _OUTLOOK_ADR.match(h)):
            cols.append(_Column(i, header, "adr", m[1], m[2]))
            continue
        if (m := _PAIR.match(h)):              # Google: "E-mail 1 - Value", "Address 2 - City"
            cols.append(_Column(i, header, "pair", f"{m[1]} {m[2]}", m[3]))
            continue
        if (m := re.match(r"^(e-?mail|email) ?(\d+)? ?address$", h)):
            cols.append(_Column(i, header, "email"))
            continue
        if re.search(r"\b(phone|mobile|telephone)\b", h):
            cols.append(_Column(i, header, "phone"))
            continue
        cols.append(_Column(i, header, "custom", key=custom_key(header) or ""))
    return cols


_PAIR_KINDS = {"e-mail": "email", "email": "email", "phone": "phone", "website": "website",
               "address": "address", "organization": "org", "relation": "relation",
               "event": "event", "im": "im", "custom field": "custom"}


def _csv_contact(cols: list[_Column], row: list[str], number: int, result: ParseResult) -> None:
    c = Contact(source=number)
    names: dict[str, str] = {}
    addresses: dict[str, dict[str, str]] = {}
    pairs: dict[str, dict[str, str]] = {}
    for col in cols:
        value = row[col.index] if col.index < len(row) else ""
        if not value.strip() or col.target == "ignore" or value.strip().casefold() in _IGNORED_VALUES:
            continue
        t = col.target
        if t in ("name", "given", "family", "middle", "phonetic", "phonetic_given",
                 "phonetic_family", "phonetic_middle"):
            names[t] = clean(value, 120)
        elif t == "photo":
            result.photo_links += value.strip().lower().startswith(("http:", "https:"))
        elif t == "alias":
            for a in re.split(r"[,;，；、]", value):
                c.add_item("aliases", a, 120)
        elif t == "email":
            for e in re.split(r"[,;，；\s]+|\s*:::\s*", value):
                c.add_item("email", e, 254)
        elif t == "phone":
            for p in re.split(r"\s*:::\s*|[;；]", value):
                c.add_item("phone", p, 60)
        elif t == "tags":
            for tag in re.split(r"\s*:::\s*|[,;，；、]", value):
                tag = tag.strip()
                if tag.casefold() in ("* mycontacts", "* starred", "mycontacts", "starred"):
                    continue
                c.add_item("tags", _clean_tag(tag.lstrip("* ")), 60)
        elif t == "birthday":
            _set_field(c, "birthday", birthday(value), 40)
        elif t == "notes":
            _set_field(c, "notes", value, MAX_NOTE)
        elif t in ("org", "role", "website", "address", "location", "department"):
            _set_field(c, t, value)
        elif t in ("city", "region", "country"):
            addresses.setdefault("", {})[t] = value
        elif t == "adr":
            addresses.setdefault(col.group, {})[col.part] = value
        elif t == "pair":
            pairs.setdefault(col.group, {})[col.part] = value
        elif t == "custom" and col.key:
            _set_field(c, col.key, value)
            if col.key not in result.custom_keys:
                result.custom_keys.append(col.key)
    # Google's numbered groups: "E-mail 1 - Value", "Address 1 - City", …
    for group, parts in pairs.items():
        base = re.sub(r"\s*\d+$", "", group)
        kind = _PAIR_KINDS.get(base)
        value = parts.get("value", "")
        if kind == "email":
            for e in re.split(r"\s*:::\s*", value):
                c.add_item("email", e, 254)
        elif kind == "phone":
            for p in re.split(r"\s*:::\s*", value):
                c.add_item("phone", p, 60)
        elif kind == "website":
            if value:
                _set_field(c, "website", value)
        elif kind == "address":
            addresses.setdefault(group, {}).update(
                {"street": parts.get("street", ""), "city": parts.get("city", ""),
                 "state": parts.get("region", ""), "postal code": parts.get("postal code", ""),
                 "country": parts.get("country", ""), "formatted": parts.get("formatted", "")})
        elif kind == "org":
            _set_field(c, "org", parts.get("name", ""))
            _set_field(c, "role", parts.get("title", ""))
            _set_field(c, "department", parts.get("department", ""))
        elif value:
            # Relation, Event, Custom Field, IM …: the row's own label names it.
            key = custom_key(parts.get("label", "").lstrip("* ")) or custom_key(base)
            if key:
                _set_field(c, key, birthday(value) if kind == "event" else value)
                if key not in result.custom_keys:
                    result.custom_keys.append(key)
    for group in sorted(addresses, key=lambda g: (not g.startswith("home"), g)):
        a = addresses[group]
        city = a.get("city", "")
        region = a.get("state", "") or a.get("region", "")
        country = a.get("country/region", "") or a.get("country", "")
        if "location" not in c.fields:
            _set_field(c, "location", place(city, region, country))
        street = a.get("formatted", "") or ", ".join(
            s for s in (a.get("street", ""), a.get("street 2", ""), a.get("address po box", ""),
                        " ".join(x for x in (city, region, a.get("postal code", "")) if x), country) if s)
        if (a.get("street") or a.get("formatted")) and "address" not in c.fields:
            _set_field(c, "address", street)
    c.name = names.get("name", "") or join_name(names.get("family", ""), names.get("given", ""),
                                                names.get("middle", ""))
    c.phonetic = names.get("phonetic", "") or clean(" ".join(
        names.get(k, "") for k in ("phonetic_family", "phonetic_middle", "phonetic_given")))
    if _finish(c):
        result.contacts.append(c)
    else:
        result.without_name += 1


def parse_csv(text: str) -> ParseResult:
    result = ParseResult(CSV, "", [])
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    old = csv.field_size_limit()
    csv.field_size_limit(CSV_FIELD_LIMIT)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, quotechar='"',
                            doublequote=True, strict=True)
        try:
            headers = next(reader)
        except StopIteration:
            raise ContactsError("empty") from None
        except csv.Error:
            raise ContactsError("format") from None
        cols = classify(headers[:500])
        if not any(c.target not in ("custom", "ignore") for c in cols):
            raise ContactsError("format")          # no column we recognise: not a contact list
        number = 0
        try:
            for row in reader:
                if not any(v.strip() for v in row):
                    continue
                number += 1
                if len(result.contacts) >= MAX_CONTACTS:
                    result.truncated = True
                    break
                _csv_contact(cols, row, number, result)
        except csv.Error:
            raise ContactsError("format") from None
    finally:
        csv.field_size_limit(old)
    return result


# ------------------------------------------------------------------ planning

CREATE, SKIP, MERGE = "create", "skip", "merge"


@dataclass
class Entry:
    contact: Contact
    stem: str                         # the file name a new note would get
    match: str = ""                   # stem of the person it may duplicate
    reason: str = ""                  # "name", "phone" or "email"
    earlier: int = -1                 # index of an earlier entry in the same file
    action: str = CREATE


def norm_name(text: str) -> str:
    return re.sub(r"[\s·•.・\-_]+", "", unicodedata.normalize("NFKC", text).casefold())


def norm_phone(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text) if c.isdigit())


def same_phone(a: str, b: str) -> bool:
    """Same digits, allowing one side to carry a country code (+86 138… / 138…)."""
    if len(a) < 7 or len(b) < 7:
        return False
    short, long_ = sorted((a, b), key=len)
    return long_.endswith(short) and (len(long_) - len(short) <= 4) and len(short) >= 7


def norm_email(text: str) -> str:
    return text.strip().casefold()


@dataclass
class _Known:
    stem: str
    names: set[str]
    phones: list[str]
    emails: set[str]


def _known(stem: str, name: str, aliases, phones, emails) -> _Known:
    return _Known(stem, {n for n in map(norm_name, [name, *aliases]) if n},
                  [p for p in map(norm_phone, phones) if p], {norm_email(e) for e in emails if e.strip()})


def _matches(k: _Known, c: Contact) -> str:
    if any(norm_email(e) in k.emails for e in c.emails):
        return "email"
    if any(same_phone(norm_phone(p), q) for p in c.phones for q in k.phones):
        return "phone"
    if norm_name(c.name) in k.names:
        return "name"
    return ""


def stem_for(contact: Contact, taken) -> str:
    """A new, unused file name: from the name, then a romanised name, then
    the email's local part; ``contact`` when nothing Latin is left."""
    base = ""
    for source in (contact.name, contact.phonetic, *(e.split("@")[0] for e in contact.emails)):
        base = suggest_stem(source)
        if base:
            break
    base = base or "contact"
    base = base[:STEM_MAX - 5].rstrip("-")
    stem, n = base, 1
    while taken(stem):
        n += 1
        stem = f"{base}-{n}"
    assert is_valid_stem(stem)
    return stem


def plan(contacts: list[Contact], people, exists) -> list[Entry]:
    """One entry per contact, duplicates marked and set to be skipped.
    ``people`` are the library's Person objects; ``exists(stem)`` says
    whether a note of that name is already there (trash aside)."""
    known = [_known(p.stem, p.name, p.aliases, p.phones, p.emails) for p in people]
    planned: list[_Known] = []
    stems: set[str] = set()
    out: list[Entry] = []
    for c in contacts:
        e = Entry(c, "")
        for k in known:
            if (why := _matches(k, c)):
                e.match, e.reason, e.action = k.stem, why, SKIP
                break
        else:
            for i, k in enumerate(planned):
                if (why := _matches(k, c)):
                    e.earlier, e.reason, e.action = i, why, SKIP
                    break
        e.stem = stem_for(c, lambda s: s in stems or exists(s))
        stems.add(e.stem)
        planned.append(_known(e.stem, c.name, c.aliases, c.phones, c.emails))
        out.append(e)
    return out


# ------------------------------------------------------------------ writing

def new_fields(c: Contact) -> list[tuple[str, str | list[str]]]:
    """What a new note gets, after its name, in the order the 资料 page shows."""
    out: list[tuple[str, str | list[str]]] = []
    if c.aliases:
        out.append(("aliases", list(c.aliases)))
    if c.tags:
        out.append(("tags", list(c.tags)))
    if c.emails:
        out.append(("email", list(c.emails)))
    if c.phones:
        out.append(("phone", list(c.phones)))
    out.extend(c.fields.items())
    return out


@dataclass
class MergeResult:
    overflow: list[str] = field(default_factory=list)  # fields with values beyond MAX_LIST
    changed: list[str] = field(default_factory=list)   # keys that got something new
    kept: list[str] = field(default_factory=list)      # keys whose existing value was kept
    locked: list[str] = field(default_factory=list)    # keys written in a form forest won't edit


def _list_value(doc, key) -> list[str]:
    v = doc.get(key)
    if v is None or v == "":
        return []
    return [s for s in (v if isinstance(v, list) else [v]) if s.strip()]


def merge(person, c: Contact, *, preview=False) -> MergeResult:
    """Add what ``c`` knows and ``person`` doesn't.  Never replaces a value:
    lists gain new items, empty fields are filled, a different existing
    value stays and is reported. Preview computes the same limits without writing."""
    doc = person.doc
    r = MergeResult(overflow=sorted(c.overflow))

    def put(key, value):
        if doc.has(key) and not doc.is_editable(key):
            r.locked.append(key)
            return
        if not preview:
            person.set(key, value)
        r.changed.append(key)

    def extend(key, items, same):
        have = _list_value(doc, key)
        added = []
        for item in items:
            if any(same(item, h) for h in have + added):
                continue
            if len(have) + len(added) >= MAX_LIST:
                if key not in r.overflow:
                    r.overflow.append(key)
                break
            added.append(item)
        if added:
            put(key, have + added)

    names = {norm_name(person.name), *(norm_name(a) for a in person.aliases)}
    extra = [a for a in [c.name, *c.aliases] if norm_name(a) not in names]
    extend("aliases", extra, lambda a, b: norm_name(a) == norm_name(b))
    extend("tags", c.tags, lambda a, b: a.casefold() == b.casefold())
    extend("email", c.emails, lambda a, b: norm_email(a) == norm_email(b))
    extend("phone", c.phones, lambda a, b: same_phone(norm_phone(a), norm_phone(b))
           or norm_phone(a) == norm_phone(b))
    for key, value in c.fields.items():
        current = doc.get(key)
        if current is None or current == "" or current == []:
            put(key, value)
        elif (current if isinstance(current, str) else ", ".join(current)).strip() != value:
            r.kept.append(key)
    return r
