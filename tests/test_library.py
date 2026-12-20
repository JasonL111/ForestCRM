import datetime as dt
import difflib
import os
import stat

import pytest

from forest.vault import ConflictError, Library, ReadOnlyError
from forest.vault.library import atomic_create, sha256


def snapshot(root):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (p.read_bytes(), st.st_mtime_ns, stat.S_IMODE(st.st_mode))
    return out


def test_scan_reads_everything_and_writes_nothing(lib_dir):
    before = snapshot(lib_dir)
    lib = Library(lib_dir)
    result = lib.scan()
    assert sorted(p.stem for p in result.people) == ["alex-morgan", "chen-yu", "lena-fischer", "wang-xiao"]
    assert result.errors == []
    for p in result.people:
        p.doc.render()
        lib.changed_on_disk(p)
    assert snapshot(lib_dir) == before


def test_save_without_edits_changes_nothing(lib_dir):
    lib = Library(lib_dir)
    before = snapshot(lib_dir)
    for p in lib.scan().people:
        assert lib.save(p) is False
    assert snapshot(lib_dir) == before


def test_edit_changes_only_edited_lines(lib_dir):
    lib = Library(lib_dir)
    path = lib_dir / "people" / "alex-morgan.md"
    original = path.read_text(encoding="utf-8")
    p = lib.load(path)
    p.set("org", "Oregon State University")
    p.record_contact(dt.date(2027, 3, 10), "office hour", "期中后讨论间伐数据")
    tasks = p.tasks()
    p.set_task(tasks[0], True)
    assert lib.save(p) is True
    new = path.read_text(encoding="utf-8")
    diff = [l for l in difflib.ndiff(original.splitlines(), new.splitlines()) if l[:1] in "+-"]
    assert diff == [
        "- org:",
        "+ org: Oregon State University",
        "- last_contact: 2027-02-06",
        "+ last_contact: 2027-03-10",
        "+ - 2027-03-10 office hour 期中后讨论间伐数据",
        "- - [ ] 把样地照片按编号整理好发给他",
        "+ - [x] 把样地照片按编号整理好发给他",
    ]


def test_conflict_when_file_changed_elsewhere(lib_dir):
    lib = Library(lib_dir)
    path = lib_dir / "people" / "wang-xiao.md"
    p = lib.load(path)
    p.set("role", "博士生")
    outside = path.read_text(encoding="utf-8").replace("说话直接", "说话直接，很靠谱")
    path.write_text(outside, encoding="utf-8")
    assert lib.changed_on_disk(p)
    with pytest.raises(ConflictError) as e:
        lib.save(p)
    assert e.value.reason == "modified"
    assert path.read_text(encoding="utf-8") == outside     # not overwritten


def test_conflict_when_file_deleted(lib_dir):
    lib = Library(lib_dir)
    path = lib_dir / "people" / "wang-xiao.md"
    p = lib.load(path)
    p.set("role", "博士生")
    path.unlink()
    with pytest.raises(ConflictError) as e:
        lib.save(p)
    assert e.value.reason == "deleted"
    assert not path.exists()


def test_editor_style_replace_is_detected(lib_dir):
    """Editors that save by writing a new file and renaming it over the old one."""
    lib = Library(lib_dir)
    path = lib_dir / "people" / "chen-yu.md"
    p = lib.load(path)
    tmp = path.with_name("chen-yu.md~new")
    tmp.write_bytes(path.read_bytes() + b"\n")
    os.replace(tmp, path)
    assert lib.changed_on_disk(p)
    with pytest.raises(ConflictError):
        p.set("role", "总经理")
        lib.save(p)


def test_save_keeps_permissions_and_leaves_no_temp_files(lib_dir):
    lib = Library(lib_dir)
    path = lib_dir / "people" / "lena-fischer.md"
    os.chmod(path, 0o640)
    p = lib.load(path)
    p.set("field", "LiDAR")
    lib.save(p)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert sorted(x.name for x in path.parent.iterdir()) == [
        "alex-morgan.md", "chen-yu.md", "lena-fischer.md", "wang-xiao.md"]
    # A second save after the first must not report a conflict.
    p.set("field", "LiDAR, GIS")
    assert lib.save(p) is True
    assert sha256(path.read_bytes()) == p.disk_hash


def test_verbatim_field_survives_other_edits(lib_dir):
    lib = Library(lib_dir)
    path = lib_dir / "people" / "chen-yu.md"
    p = lib.load(path)
    assert not p.doc.is_editable("aliases")
    assert p.aliases == ["雨哥", "Yu Chen"]   # readable, but not editable
    p.set("org", "某林业公司")
    lib.save(p)
    assert "aliases:\n  - 雨哥\n  - Yu Chen\n" in path.read_text(encoding="utf-8")


def test_create_person_from_template(lib_dir):
    lib = Library(lib_dir)
    p = lib.create_person("zhao-lin", "赵林")
    path = lib_dir / "people" / "zhao-lin.md"
    text = path.read_text(encoding="utf-8")
    template = (lib_dir / "_template.md").read_text(encoding="utf-8")
    assert "## 人物印象" in text and "## 一句话" not in text
    assert "## 待跟进事项" in text and "## 答应过的事" not in text
    from forest.vault.body import current_section_headings
    assert text == current_section_headings(template.replace("name:\n", "name: 赵林\n", 1))
    assert (lib_dir / "_template.md").read_text(encoding="utf-8") == template
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert p.name == "赵林"
    with pytest.raises(FileExistsError):
        lib.create_person("zhao-lin", "别人")
    with pytest.raises(ValueError):
        lib.create_person("赵林", "赵林")
    with pytest.raises(ValueError):
        lib.create_person("../escape", "x")


def test_atomic_create_never_overwrites(tmp_path):
    target = tmp_path / "a.md"
    target.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        atomic_create(target, b"new")
    assert target.read_bytes() == b"keep"
    assert [p.name for p in tmp_path.iterdir()] == ["a.md"]


def test_bad_files_are_reported_not_fatal(lib_dir):
    people = lib_dir / "people"
    (people / "broken.md").write_bytes(b"---\nname: \xff\xfe\n---\n")
    (people / ".hidden.md").write_text("---\nname: x\n---\n")
    (people / "notes.txt").write_text("not a person")
    (people / "unclosed.md").write_text("---\nname: x\n")
    lib = Library(lib_dir)
    res = lib.scan()
    assert [(p.name, kind) for p, kind in res.errors] == [("broken.md", "not-utf8")]
    stems = {p.stem for p in res.people}
    assert "unclosed" in stems and "hidden" not in stems and ".hidden" not in stems
    unclosed = next(p for p in res.people if p.stem == "unclosed")
    with pytest.raises(ReadOnlyError):
        lib.save(unclosed)


def test_symlinked_person_is_excluded(lib_dir, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("---\nname: x\n---\n")
    (lib_dir / "people" / "linked.md").symlink_to(outside)
    lib = Library(lib_dir)
    assert all(p.stem != "linked" for p in lib.scan().people)
    with pytest.raises(OSError):
        lib.load(lib.people_dir / "linked.md")
    assert outside.read_text() == "---\nname: x\n---\n"


def test_person_accessors(lib_dir):
    lib = Library(lib_dir)
    people = {p.stem: p for p in lib.scan().people}
    a = people["alex-morgan"]
    assert a.name == "Alex Morgan"
    assert a.aliases == ["Prof. Morgan", "摩根教授"]
    assert a.tags == ["osu", "forestry", "faculty", "warm"]
    assert a.date("met") == dt.date(2027, 1, 14)
    assert a.date("org") is None
    assert people["lena-fischer"].field("pronouns") == "she/her"
    assert people["lena-fischer"].field("role") == "GIS analyst"
    assert people["lena-fischer"].field("met_via") == "career fair: forestry booth"


def _write_person(lib_dir, stem, front):
    path = lib_dir / "people" / f"{stem}.md"
    path.write_text(f"---\nname: 测试人\n{front}---\n\n## 往来记录\n", encoding="utf-8")
    return Library(lib_dir).load(path)


def test_contact_clears_due_next_contact(lib_dir):
    lib = Library(lib_dir)
    path = lib_dir / "people" / "chen-yu.md"
    p = lib.load(path)                                   # next_contact 2027-03-01
    assert p.clear_due_next_contact(dt.date(2027, 3, 1)) is True    # same day counts
    assert p.field("next_contact") == "" and p.field("next_reason") == ""
    assert p.clear_due_next_contact(dt.date(2027, 3, 1)) is False   # nothing left to do


def test_contact_keeps_future_next_contact(lib_dir):
    p = Library(lib_dir).load(lib_dir / "people" / "lena-fischer.md")  # 2027-03-08
    assert p.clear_due_next_contact(dt.date(2027, 3, 5)) is False
    assert p.field("next_contact") == "2027-03-08" and not p.dirty


def test_contact_leaves_odd_next_contact_alone(lib_dir):
    bad = _write_person(lib_dir, "bad-date", "next_contact: 2027-02-30\nnext_reason: 问候\n")
    assert bad.clear_due_next_contact(dt.date(2027, 3, 5)) is None and not bad.dirty
    odd = _write_person(lib_dir, "odd-reason", "next_contact: 2027-03-01\nnext_reason: |\n  多行\n  理由\n")
    if not odd.doc.is_editable("next_reason"):
        assert odd.clear_due_next_contact(dt.date(2027, 3, 5)) is None and not odd.dirty
    empty = _write_person(lib_dir, "no-next", "next_contact:\n")
    assert empty.clear_due_next_contact(dt.date(2027, 3, 5)) is False


def test_unsafe_people_dir_and_oversize(lib_dir, monkeypatch):
    from forest.vault import library
    lib = Library(lib_dir)
    monkeypatch.setattr(library, "MAX_NOTE_BYTES", 8)
    assert not lib.scan().people
    elsewhere = lib_dir / "elsewhere"
    lib.people_dir.rename(elsewhere)
    lib.people_dir.symlink_to(elsewhere)
    assert not lib.is_library()
    assert not lib.person_paths()


def test_comment_scan_does_not_reparse_prefixes(monkeypatch):
    from forest.vault import frontmatter as fm
    original = fm._load
    calls = []
    def count(s):
        calls.append(1)
        return original(s)
    monkeypatch.setattr(fm, "_load", count)
    value = "a # " * 20
    assert fm._parse_value(' "' + value + '"  # keep') == (value, "  # keep")
    assert len(calls) <= 2


def test_unparseable_note_is_isolated(lib_dir, monkeypatch):
    from forest.vault import frontmatter as fm
    load = fm.yaml.load
    def limited(text, **kw):
        if text == "too-deep":
            raise RecursionError()
        return load(text, **kw)
    monkeypatch.setattr(fm.yaml, "load", limited)
    p = lib_dir / "people" / "extra.md"
    p.write_text("---\nname: too-deep\n---\n")
    result = Library(lib_dir).scan()
    assert (p, "frontmatter") in result.errors and len(result.people) == 4


def test_interrupted_save_is_not_silently_deleted(lib_dir):
    path = lib_dir / "people/.forest-test.tmp"
    path.write_bytes(b"unsaved")
    result = Library(lib_dir).scan()
    assert result.has_temporary_files and path.read_bytes() == b"unsaved"
    assert all(p.path != path for p in result.people)


# ------------------------------------------------- choosing a library folder
def test_choosing_the_people_folder_opens_its_library(lib_dir):
    assert Library.for_choice(lib_dir / "people").root == Library(lib_dir).root
    assert Library.for_choice(lib_dir).root == Library(lib_dir).root
    assert Library.for_choice(str(lib_dir / "people") + "/").root == Library(lib_dir).root


def test_a_symlinked_people_folder_is_still_refused(lib_dir):
    elsewhere = lib_dir / "elsewhere"
    (lib_dir / "people").rename(elsewhere)
    (lib_dir / "people").symlink_to(elsewhere)
    chosen = Library.for_choice(lib_dir / "people")
    assert chosen.root == lib_dir.resolve()      # so the refusal can say the people link is why
    assert not chosen.is_library()
    assert not Library.for_choice(lib_dir).is_library()
    assert not Library.for_choice(elsewhere).is_library()


def test_a_library_named_people_is_opened_as_itself(tmp_path):
    inner = tmp_path / "people"
    (inner / "people").mkdir(parents=True)
    assert Library.for_choice(inner).root == inner.resolve()


def test_people_of_an_encrypted_library_is_not_redirected(tmp_path):
    (tmp_path / "people").mkdir()
    (tmp_path / "vault.meta").write_text("{}")
    assert Library.for_choice(tmp_path / "people").root == (tmp_path / "people").resolve()


def test_any_other_folder_is_taken_as_picked(tmp_path):
    (tmp_path / "other").mkdir()
    assert Library.for_choice(tmp_path / "other").root == (tmp_path / "other").resolve()
    assert not Library.for_choice(tmp_path / "other").is_library()
