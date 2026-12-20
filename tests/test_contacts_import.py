"""Reading .vcf and CSV contact exports (forest.contacts_import).

The sample files in tests/fixtures/contacts are made up, in the shapes that
Android, iPhone/iCloud, Google Contacts, Outlook and a Chinese spreadsheet
export, plus broken and hostile ones.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from forest import contacts_import as ci
from forest.vault import Library
from forest.vault.frontmatter import Document
from forest.vault.naming import is_valid_stem

SAMPLES = Path(__file__).parent / "fixtures" / "contacts"


def load(name: str) -> ci.ParseResult:
    return ci.parse(ci.read_source(SAMPLES / name), name)


def by_name(result: ci.ParseResult) -> dict[str, ci.Contact]:
    return {c.name: c for c in result.contacts}


# ------------------------------------------------------------------ vCard
def test_android_vcard_21_quoted_printable_and_charsets():
    r = load("android-21.vcf")
    assert r.kind == ci.VCARD
    people = by_name(r)
    zhao = people["赵一鸣"]                                  # UTF-8 quoted-printable
    assert zhao.phones == ["+86 138-0013-8000", "010-6275 1234"]
    assert zhao.emails == ["yiming.zhao@example.cn"]
    assert zhao.fields["org"] == "北京林业大学"
    assert zhao.fields["department"] == "森林保护学院"
    assert zhao.fields["birthday"] == "1996-04-12"
    assert zhao.photo.startswith(b"\x89PNG")                 # base64, folded lines
    qian = people["钱多多"]                                   # GB2312 quoted-printable
    assert qian.fields["notes"].startswith("在昆明开会时认识")   # soft line breaks joined
    assert "12345678901" in people                           # a number alone becomes the name


def test_iphone_vcard_30():
    r = load("iphone-30.vcf")
    sun = by_name(r)["孙悦"]
    assert sun.phonetic == "Sun Yue"
    assert sun.aliases == ["悦悦", "Yue"]
    assert sun.emails == ["yue.sun@example.org"]             # "item1." group dropped
    assert sun.fields["role"] == "Field ecologist"
    assert sun.fields["location"] == "Corvallis, OR, United States"
    assert sun.fields["address"] == "12 Oak St, Corvallis OR 97330, United States"
    assert sun.fields["birthday"] == "09-03"                 # Apple's 1604 = no year
    assert sun.fields["notes"] == "Met at the , SAF convention. Likes trail running; asked about LiDAR."
    assert sun.fields["website"] == "https://example.org/~ysun"
    assert sun.tags == ["conference", "ecology"]
    assert sun.photo.startswith(b"\x89PNG")


def test_vcard_40_data_uri_and_links_never_fetched(monkeypatch):
    import socket
    import urllib.request

    def refuse(*a, **k):
        raise AssertionError("no network")
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    r = load("v40.vcf")
    people = by_name(r)
    assert people["Ana Ruiz"].phones == ["+34-600-123-456"]  # tel: URI
    assert people["Ana Ruiz"].fields["anniversary"] == "2015-06-20"
    assert people["Ana Ruiz"].photo.startswith(b"\x89PNG")
    assert people["Ben Okafor"].photo is None
    assert r.photo_links == 1


def test_hostile_vcard_is_cleaned():
    r = load("malformed.vcf")
    assert len(r.contacts) == 1                              # the unfinished card is not taken
    c = r.contacts[0]
    assert c.name == "evil ../../etc/passwd"                 # bidi overrides removed
    assert "\x1b" not in c.fields["notes"] and "\x00" not in c.fields["notes"]
    assert len(c.fields["role"]) <= ci.MAX_VALUE + 1         # capped
    assert c.photo is None                                   # bad base64 dropped
    assert "Nested Agent" not in [x.name for x in r.contacts]
    for value in [c.name, *c.fields.values()]:
        Document.parse("---\nname:\n---\n").set("name", value)   # every value fits the frontmatter


def test_not_a_contacts_file():
    with pytest.raises(ci.ContactsError) as e:
        ci.parse(b"just some words\nwithout columns\n", "notes.txt")
    assert e.value.reason == "format"
    with pytest.raises(ci.ContactsError):
        ci.parse(b"", "empty.csv")
    r = ci.parse(b"BEGIN:VCARD\nEND:VCARD\n", "blank.vcf")
    assert r.contacts == [] and r.without_name == 1


# ------------------------------------------------------------------ CSV
def test_google_csv():
    r = load("google.csv")
    assert r.kind == ci.CSV and r.encoding == "utf-8"
    people = by_name(r)
    priya = people["Priya Natarajan"]
    assert priya.emails == ["priya.n@usda.example", "priya@example.com"]
    assert priya.phones == ["+1 541-555-0107", "+1 541-555-0108"]   # " ::: " splits
    assert priya.tags == ["Work"]                            # * myContacts / * starred dropped
    assert priya.fields["org"] == "US Forest Service"
    assert priya.fields["role"] == "Silviculturist"
    assert priya.fields["location"] == "Portland, OR, US"
    assert priya.fields["notes"] == "Met at OSU career fair. Follow up about summer crews."
    assert priya.fields["wechat"] == "priya_n"               # custom field label → known key
    assert priya.fields["Manager"] == "Dana Lee"             # relation label kept as written
    assert r.photo_links == 1                                # the Photo URL was not fetched
    assert people["王晓"].phonetic == "Wang Xiao"


def test_outlook_csv_cp1252():
    r = load("outlook.csv")
    assert r.encoding == "cp1252"
    c = r.contacts[0]
    assert c.name == "Renée Côté"                            # "Title" (Dr.) is a prefix here
    assert c.fields["role"] == "Directrice"
    assert c.fields["birthday"] == "1985-05-23"              # 5/23/1985
    assert "anniversary" not in c.fields                     # 0/0/00 is Outlook's empty
    assert c.tags == ["Partenaires", "Conférence"]
    assert c.fields["spouse"] == "Marc" and c.fields["Hobby"] == "Ski de fond"
    for noise in ("Priority", "Sensitivity", "Private", "gender", "Initials"):
        assert noise not in c.fields


def test_chinese_gbk_csv_keeps_unknown_columns():
    r = load("chinese-gbk.csv")
    assert r.encoding == "gb18030"
    li = r.contacts[0]
    assert li.name == "李华" and li.phones == ["138 0013 8001"]
    assert li.fields["birthday"] == "1988-07-09"
    assert li.fields["location"] == "北京"
    assert li.fields["wechat"] == "lihua_88"
    assert li.fields["爱吃的菜"] == "酸菜鱼"
    assert r.custom_keys == ["wechat", "爱吃的菜"]


def test_formula_like_values_stay_plain_text():
    c = by_name(load("google.csv"))['=HYPERLINK("https://evil.example","click")']
    assert c.fields["notes"] == "@SUM(1+1)"                 # stored as text; forest never evaluates


def test_malformed_csv_is_refused():
    with pytest.raises(ci.ContactsError) as e:
        load("malformed.csv")
    assert e.value.reason == "format"


def test_columns_never_write_bookkeeping_fields():
    data = ("Name,Last Contact,important_dates,Next Contact,Met\n"
            "Pat,2020-01-01,[x],2030-01-01,yesterday\n").encode()
    c = ci.parse(data, "x.csv").contacts[0]
    assert not (set(c.fields) & ci.RESERVED_KEYS)
    assert c.fields["last_contact_imported"] == "2020-01-01"
    assert c.fields["important_dates_imported"] == "[x]"


@pytest.mark.parametrize("header", ["2nd", "!!!", "a b/c", "x" * 200, "名 字"])
def test_custom_keys_are_valid(header):
    key = ci.custom_key(header)
    assert key is None or (len(key) <= ci.MAX_KEY and Document.parse("---\na:\n---\n").set(key, "v"))


def test_utf16_and_semicolons():
    text = "Name;E-mail Address;Mobile Phone\r\nJo;jo@example.com;555 0100\r\n"
    r = ci.parse(text.encode("utf-16"), "x.csv")
    assert r.contacts[0].emails == ["jo@example.com"] and r.contacts[0].phones == ["555 0100"]


def test_read_source_refuses_non_files_and_big_files(tmp_path, monkeypatch):
    fifo = tmp_path / "pipe.vcf"
    os.mkfifo(fifo)
    with pytest.raises(ci.ContactsError) as e:
        ci.read_source(fifo)
    assert e.value.reason == "not-file"
    with pytest.raises(ci.ContactsError):
        ci.read_source(tmp_path)
    big = tmp_path / "big.csv"
    big.write_bytes(b"x" * 100)
    monkeypatch.setattr(ci, "MAX_FILE_BYTES", 50)
    with pytest.raises(ci.ContactsError) as e:
        ci.read_source(big)
    assert e.value.reason == "too-large"


def test_limits(monkeypatch):
    monkeypatch.setattr(ci, "MAX_CONTACTS", 2)
    rows = "Name\n" + "".join(f"P{i}\n" for i in range(5))
    r = ci.parse(rows.encode(), "x.csv")
    assert len(r.contacts) == 2 and r.truncated
    huge = "BEGIN:VCARD\nFN:Big\nPHOTO;ENCODING=b:" + "A" * (ci.MAX_PHOTO_BYTES * 2) + "\nEND:VCARD\n"
    assert ci.parse(huge.encode(), "x.vcf").contacts[0].photo is None


@pytest.mark.parametrize("text,want", [
    ("1998-05-20", "1998-05-20"), ("19980520", "1998-05-20"), ("--0520", "05-20"),
    ("1604-05-20", "05-20"), ("5/20/1998", "1998-05-20"), ("20/5/1998", "1998-05-20"),
    ("1998/5/20", "1998-05-20"), ("0/0/00", ""), ("spring 1998", "spring 1998"),
])
def test_birthday(text, want):
    assert ci.birthday(text) == want


# ------------------------------------------------------------------ planning
def test_plan_marks_duplicates_and_makes_safe_file_names(lib_dir):
    lib = Library(lib_dir)
    people = lib.scan().people
    contacts = [*load("iphone-30.vcf").contacts, *load("chinese-gbk.csv").contacts,
                *load("google.csv").contacts, *load("malformed.vcf").contacts]
    taken = lambda s: lib.exists(lib.people_dir / f"{s}.md")
    entries = ci.plan(contacts, people, taken)
    e = {x.contact.name + str(x.contact.source): x for x in entries}
    assert e["Lena Fischer2"].match == "lena-fischer" and e["Lena Fischer2"].action == ci.SKIP
    assert e["陈雨2"].match == "chen-yu" and e["陈雨2"].reason == "name"
    assert e["王晓2"].match == "wang-xiao"
    assert e["李华3"].earlier >= 0 and e["李华3"].reason == "phone"   # +86 prefix still matches
    assert e["孙悦1"].stem == "sun-yue"                         # from the phonetic name
    assert e["李华1"].stem == "lihua"                           # from the email
    assert e["evil ../../etc/passwd1"].stem == "evil-etc-passwd"
    stems = [x.stem for x in entries]
    assert len(stems) == len(set(stems)) and all(is_valid_stem(s) and not taken(s) for s in stems)


def test_stem_never_reuses_a_name():
    c = ci.Contact(name="Alex Morgan")
    assert ci.stem_for(c, {"alex-morgan", "alex-morgan-2"}.__contains__) == "alex-morgan-3"
    assert ci.stem_for(ci.Contact(name="王"), lambda s: False) == "contact"


def test_new_note_and_merge(lib_dir):
    lib = Library(lib_dir)
    sun = by_name(load("iphone-30.vcf"))["孙悦"]
    person = lib.create_person("sun-yue", sun.name, ci.new_fields(sun))
    text = person.path.read_text()
    assert "phone: [(541) 555-0142]" in text and "wechat" not in text
    assert lib.load(person.path).field("org") == "Pacific Forest Trust"

    lena = lib.load(lib.people_dir / "lena-fischer.md")
    before = lena.path.read_bytes()
    incoming = ci.Contact(name="Lena F.", emails=["lena.fischer@cascade.example"], phones=["+1 503 555 0199"],
                          fields={"org": "Other Co.", "location": "Portland", "role": "GIS analyst"})
    r = ci.merge(lena, incoming)
    lib.save(lena)
    after = lib.load(lena.path)
    assert after.field("org") == "Cascade Timber Co."         # kept
    assert after.field("location") == "Portland"              # filled
    assert after.aliases == ["Lena F."]
    assert after.emails == ["lena.fischer@cascade.example"]
    assert "org" in r.kept and "role" not in r.kept           # same value is not a conflict
    # nothing else in the file moved
    old = [l for l in before.decode().splitlines() if not l.startswith(("aliases", "email", "phone", "location"))]
    new = [l for l in after.text().splitlines() if not l.startswith(("aliases", "email", "phone", "location"))]
    assert old == new
