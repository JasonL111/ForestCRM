"""Linux data integrity regressions using disposable libraries."""
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from forest import capture, contacts_import as ci, important_dates, today, vaultcrypt
from forest.gnome.library_adapter import LibraryAdapter
from forest.vault import Library, body
from forest.vault.frontmatter import Document, NotEditable
from forest.vault.library import MAX_NOTE_BYTES, ReadOnlyError

DAY = date(2027, 3, 5)


@pytest.fixture
def lib(tmp_path):
    (tmp_path / "people").mkdir()
    return Library(tmp_path)


def test_rejected_body_then_profile_save(lib, monkeypatch):
    p = lib.create_person("ada", "Ada")
    p.set_body("ORIGINAL\r\n")
    lib.save(p)
    session = LibraryAdapter()
    session.open(lib.root)
    session.contacts()
    assert session.load("ada") == p.body
    with monkeypatch.context() as patch:
        def fail(*args):
            raise PermissionError
        patch.setattr(Library, "save", fail)
        with pytest.raises(PermissionError):
            session.save("ada", "DISCARDED")
    draft = session.profile_draft("ada")
    draft.fields["location"] = "Shanghai"
    session.save_profile("ada", draft)
    assert lib.reload(p).body == p.body
    assert lib.reload(p).field("location") == "Shanghai"


def test_comment_inside_yaml_value():
    block = "tags:\n# colors\n- green\n- blue\n"
    doc = Document.parse("---\n" + block + "name: Ada\n---\n")
    with pytest.raises(NotEditable):
        doc.set("tags", ["red"])
    doc.set("name", "Bob")
    assert block in doc.render()
    assert yaml.safe_load(doc.render().split("---")[1]) == dict(tags=["green", "blue"], name="Bob")


@pytest.mark.parametrize("slashes", range(6))
def test_exchange_columns(slashes):
    value = "A" + "\\" * slashes + "|B"
    text = body.add_exchange("", DAY.isoformat(), "送礼", value, "visit", "note", "99")
    row, = body.list_exchanges(text)
    assert (row.kind, row.item, row.occasion, row.amount, row.note) == ("送礼", value, "visit", "99", "note")


@pytest.mark.parametrize("fence,end", [("```md", "```"), ("~~~~", "~~~~"), ("````", "```"), ("~~~", "")])
@pytest.mark.parametrize("prefix", ["", "## 待跟进事项\n", "## 待跟进事项\n### 我答应对方的\n"])
def test_fenced_tasks(prefix, fence, end):
    example = f"{fence}\n- [ ] Sample\n{end}"
    result = body.add_task(prefix + example, "Real")
    assert example in result
    assert [t.title for t in body.list_tasks(result)] == ["Real"]


def test_readonly_after_load(lib):
    p = lib.create_person("ada", "Ada")
    before = p.path.read_bytes()
    p.path.chmod(0o444)
    fresh = lib.reload(p)
    p.set_body("changed")
    with pytest.raises(ReadOnlyError):
        lib.save(p)
    assert fresh.read_only_reason
    assert p.path.read_bytes() == before and p.path.stat().st_mode & 0o777 == 0o444


def test_attachment_counts_and_failed_export(lib, tmp_path):
    lib.create_person("ada", "Ada")
    assets = lib.people_dir / "assets"
    assets.mkdir()
    (assets / "agenda.md").write_bytes(b"agenda")
    out = tmp_path / "test.forest"
    password = "example password"
    bad = lib.people_dir / "notes\\2027.txt"
    bad.touch()
    with pytest.raises(vaultcrypt.UnsafeArchive):
        vaultcrypt.export_library(lib.root, out, password)
    assert not out.exists()
    bad.unlink()
    result = vaultcrypt.export_library(lib.root, out, password)
    dest = tmp_path / "restored"
    restored = vaultcrypt.import_library(out, dest, password)
    assert restored.people == result.people == len(Library(dest).scan().people) == 1
    assert restored.files == result.files == 2
    assert (dest / "people/assets/agenda.md").read_bytes() == b"agenda"


@pytest.mark.parametrize("n", [19, 20, 21])
def test_merge_capacity(lib, n):
    old = [f"{i}@a.com" for i in range(n)]
    p = lib.create_person("ada", "Ada", [("email", old)])
    c = ci.Contact("Ada", emails=[old[0].upper(), "new@a.com"])
    r = ci.merge(p, c)
    assert p.emails == old + (["new@a.com"] if n < 20 else [])
    assert r.changed == (["email"] if n < 20 else [])
    assert r.overflow == ([] if n < 20 else ["email"])
    assert not ci.merge(p, ci.Contact("Ada", emails=[old[0]])).overflow


def test_today_marks_overflow_and_backdated_interaction(lib):
    p = lib.create_person("ada", "Ada")
    p.set("next_contact", DAY.isoformat())
    record = important_dates.ImportantDate("Team  Dinner", DAY, "once", 0)
    p.set(important_dates.KEY, [record.encode()])
    event, = today.build([p], DAY).upcoming
    assert event.title == record.title
    today.mark_date(p, event, today.DATES_DONE, DAY)
    p.record_contact(DAY, "", "New")
    capture.Change("interaction", "Old", "Old", False, DAY - timedelta(days=1)).apply(p)
    lib.save(p)
    bob = lib.create_person("bob", "Bob", [("last_contact", "9999-12-31"), ("contact_every", "1")])
    summary = today.build([lib.reload(p), bob], DAY)
    assert [item.person.name for item in summary.contacts] == ["Ada"]
    assert not summary.upcoming and summary.bad_fields == [(bob, "last_contact")]
    assert summary.recent[0].entry == "New"
    p.set("last_contact", "2027-03-03")
    assert today.build([p], DAY).recent[0].entry == ""


@pytest.mark.parametrize("source", ["Ada搬到上海", "听说Ada搬到上海。"])
def test_clause_keeps_hearsay(source):
    text = "听说Ada搬到上海。"
    change = capture.parse(dict(op="location", value="上海", source=source), text, DAY, None)
    assert change.op == "impression" and change.uncertain and change.value == text


@pytest.mark.parametrize("bad", [b"\xff", b"x" * (MAX_NOTE_BYTES + 1)], ids=["encoding", "size"])
def test_check_incomplete(lib, bad):
    lib.create_person("ada", "Ada")
    path = lib.people_dir / "bad.md"
    path.write_bytes(bad)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), LANG="C")
    result = subprocess.run([sys.executable, "-m", "forest.vault.check", str(lib.root)],
                            env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "1 / 2" in result.stdout and not result.stderr
    assert path.read_bytes() == bad


def test_review_trash_respects_retention_and_retries(lib, monkeypatch):
    session = LibraryAdapter()
    lib.set_retention(7)
    now = 1700000000
    monkeypatch.setattr("forest.vault.trash.time.time", lambda: now)
    old = lib.trash(lib.create_person("ada", "Ada"))
    now += 7 * 86400 - 1
    session.open(lib.root)
    assert not session.expired_entries()
    now += 1
    session.open(lib.root)
    reviewed = session.expired_entries()
    assert reviewed == {old}
    new = lib.trash(lib.create_person("bob", "Bob"))
    now += 8 * 86400
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise PermissionError
        patch.setattr(Library, "remove_entry", fail)
        with pytest.raises(PermissionError):
            session.clean_trash(reviewed)
    assert session.expired_entries() == {old, new}
    session.clean_trash(reviewed)
    assert lib.trashed() == [new]
    session.keep_trash()
    session.open(lib.root)
    assert lib.retention() == 0 and not session.expired_entries()
    session.clean_trash({new})
    assert lib.trashed() == [new]


def test_partial_capacity_and_large_csv(lib):
    old = [f"{i}@a.com" for i in range(19)]
    p = lib.create_person("ada", "Ada", [("email", old)])
    result = ci.merge(p, ci.Contact("Ada", emails=["a@b.org", "A@b.org", "b@b.org"]))
    assert p.emails == old + ["a@b.org"]
    assert result.overflow == result.changed == ["email"]
    source = "Name,Email\nAda," + ";".join(old + ["a@b.org", "b@b.org"])
    contact, = ci.parse(source.encode(), "contacts.csv").contacts
    assert contact.overflow == {"email"} and len(contact.emails) == 20


def test_ambiguous_or_negated_clause():
    raw = dict(op="location", value="上海", source="Ada搬到上海")
    with pytest.raises(capture.Rejected, match="uncertain"):
        capture.parse(raw, "据说Ada搬到上海。Ada搬到上海。", DAY, None)
    change = capture.parse(raw, "并不是Ada搬到上海。", DAY, None)
    assert change.uncertain and change.op == "impression"
    with pytest.raises(capture.Rejected, match="promise"):
        capture.parse(dict(op="mine", value="发报告", source="发报告"), "我没有答应发报告。", DAY, None)


def test_same_day_uses_first_entry_and_legacy_marks(lib):
    p = lib.create_person("ada", "Ada")
    p.record_contact(DAY, "", "First")
    p.record_contact(DAY, "", "Second")
    p.set(important_dates.KEY, [important_dates.ImportantDate("Team  Dinner", DAY + timedelta(days=d),
                                                            "once", 3).encode() for d in (0, 1)])
    p.set(today.DATES_DONE, [f"{DAY} Team   Dinner"])
    summary = today.build([p], DAY)
    assert summary.recent[0].entry == "Second"
    assert [(u.date, u.title) for u in summary.upcoming] == [(DAY + timedelta(days=1), "Team  Dinner")]


def test_cli_no_verified_files(lib, capsys):
    from forest.vault import check
    (lib.people_dir / "invalid.md").write_bytes(b"\xff")
    assert check.run(lib.root, False) == 2
    output = capsys.readouterr().out
    assert "0 / 1" in output and "检查不完整" in output and "通过" not in output
