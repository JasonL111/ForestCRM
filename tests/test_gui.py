"""GUI tests, run headless with the Qt "offscreen" platform.

They are skipped where PySide6 is not installed, so the data-layer tests still
run everywhere.  All people are fictional (tests/fixtures/library).
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import runpy
import shutil
import stat
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QCoreApplication, QEvent, QUrl  # noqa: E402

from forest import settings as settings_mod  # noqa: E402
from forest.gui.main_window import MainWindow  # noqa: E402
from forest.gui.preview import SafeBrowser  # noqa: E402
from forest.gui.widgets import DateEdit, TagEdit  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "library"
TODAY = dt.date(2027, 3, 5)


@pytest.fixture(scope="session")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class FakePrompter:
    """Answers every dialog from a queue and records what was asked."""

    def __init__(self):
        self.answers: dict[str, list] = {}
        self.asked: list[tuple] = []

    def queue(self, kind, *values):
        self.answers.setdefault(kind, []).extend(values)

    def _next(self, kind, default=None):
        q = self.answers.get(kind) or []
        return q.pop(0) if q else default

    def unsaved(self, parent, name):
        self.asked.append(("unsaved", name))
        return self._next("unsaved", "cancel")

    def conflict(self, parent, name, reason, diff=None):
        self.asked.append(("conflict", name, reason))
        if diff is not None:
            self.asked.append(("diff", diff()))
        return self._next("conflict", "cancel")

    def important_date(self, parent, today, current=None):
        self.asked.append(("important_date", today) if current is None else ("important_date", today, current))
        return self._next("important_date")

    def confirm_link(self, parent, url):
        self.asked.append(("link", url))
        return self._next("link", False)

    def contact(self, parent, today, occasion="", name=""):
        self.asked.append(("contact", today) if not occasion else ("contact", today, occasion))
        if name:
            self.contact_name = name
        return self._next("contact")

    def postpone(self, parent, title, text, start, earliest):
        self.asked.append(("postpone", start, earliest))
        return self._next("postpone")

    def uninstall(self, parent, items, keep):
        self.asked.append(("uninstall", [it.label for it in items], keep))
        return self._next("uninstall", False)

    def confirm_download(self, parent, preset):
        self.asked.append(("confirm_download", preset.key))
        return self._next("confirm_download", False)

    def delete_model(self, parent, label, name, size, running):
        self.asked.append(("delete_model", name, size, running))
        return self._next("delete_model", False)

    def trust_model(self, parent, name, size):
        self.asked.append(("trust_model", name, size))
        return self._next("trust_model")

    def exchange(self, parent, today, current=None):
        self.asked.append(("exchange", today) if current is None else ("exchange", today, current.raw))
        return self._next("exchange")

    def add_field(self, parent, check):
        self.asked.append(("add_field",))
        got = self._next("add_field")
        if got is not None:
            err = check(got[0])
            if err:
                self.add_field_error = err
                return None
        return got

    def new_person(self, parent, exists):
        self.asked.append(("new_person",))
        r = self._next("new_person")
        if r is not None:
            assert not exists(r[1])
        return r

    def choose_library(self, parent, start):
        return self._next("library")

    def prepare_mail(self, parent, addresses, subject, name=""):
        self.asked.append(("prepare_mail", list(addresses), subject, name))
        return self._next("prepare_mail")

    def choose_contacts_file(self, parent, start):
        return self._next("contacts_file")

    def import_contacts(self, parent, result, entries, file_name, names, exists):
        self.asked.append(("import_contacts", file_name,
                           [(e.contact.name, e.action, e.match) for e in entries]))
        answer = self._next("import_contacts", False)
        return answer(entries) if callable(answer) else answer

    def info(self, parent, title, text):
        self.asked.append(("info", title))
        self.info_text = text

    def choice(self, parent, title, text, choices):
        self.asked.append(("choice", title, [key for key, _label, _kind in choices]))
        self.choice_text = text
        return self._next("choice", "cancel")

    def language_restart(self, parent, lang, can_restart):
        self.asked.append(("language_restart", lang, can_restart))
        return self._next("language_restart", "later")

    def kinds(self):
        return [a[0] for a in self.asked]


@pytest.fixture()
def lib(tmp_path):
    root = tmp_path / "library"
    shutil.copytree(FIXTURES, root)
    return root


@pytest.fixture()
def win(app, lib, tmp_path, monkeypatch):
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    prompter = FakePrompter()
    w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "cfg" / "settings.json",
                   prompter=prompter, today=lambda: TODAY)
    assert w.open_library(lib)
    yield w
    w.editor.set_person(None)
    w.current = None
    w.close()
    w.deleteLater()
    # processEvents() alone does not deliver DeferredDelete events when there
    # is no running Qt event loop. Destroy this window (and its child dialogs)
    # before the next test creates a window and checks keyboard focus.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def diff_lines(before: bytes, after: bytes) -> list[str]:
    a = before.decode().splitlines()
    b = after.decode().splitlines()
    return [l for l in difflib.unified_diff(a, b, lineterm="", n=0)
            if l[:1] in "+-" and not l.startswith(("+++", "---"))]


# ------------------------------------------------------------------ list
def test_list_search_and_tags(win):
    assert sorted(win.visible_stems()) == ["alex-morgan", "chen-yu", "lena-fischer", "wang-xiao"]
    assert win.count_label.text() == "4 人"
    tags = [win.tag_filter.itemText(i) for i in range(win.tag_filter.count())]
    assert tags[0] == "全部标签" and "forestry" in tags and "校友" in tags

    win.search.setText("小王")              # alias
    assert win.visible_stems() == ["wang-xiao"]
    win.search.setText("lena")              # file name, any case
    assert win.visible_stems() == ["lena-fischer"]
    win.search.setText("LiDAR")             # body
    assert win.visible_stems() == ["lena-fischer"]
    win.search.setText("")
    win.tag_filter.setCurrentIndex(win.tag_filter.findText("forestry"))
    assert sorted(win.visible_stems()) == ["alex-morgan", "wang-xiao"]
    win.search.setText("王")
    assert win.visible_stems() == ["wang-xiao"]


def test_opening_a_non_library_is_refused(win, tmp_path):
    (tmp_path / "empty").mkdir()
    assert not win.open_library(tmp_path / "empty")
    # It says why and offers the next steps; an empty folder can become a
    # library at once.  Cancel is the answer when nothing is chosen.
    assert win.prompter.asked[-1] == ("choice", "不是库目录", ["create", "cancel", "other"])
    text = win.prompter.choice_text.replace("\u200b", "")
    assert "里面有 people 文件夹" in text
    assert str((tmp_path / "empty").resolve()) in text
    assert "软链接" not in text


def test_choosing_the_people_folder_opens_the_library(win, lib, tmp_path):
    other = tmp_path / "other"
    shutil.copytree(lib, other)
    assert win.open_library(other / "people")
    assert win.library.root == other.resolve()
    assert "info" not in win.prompter.kinds() and "choice" not in win.prompter.kinds()


def test_symlinked_people_is_refused_and_says_why(win, lib, tmp_path):
    other = tmp_path / "other"
    shutil.copytree(lib, other)
    (other / "people").rename(other / "real")
    (other / "people").symlink_to(other / "real")
    assert not win.open_library(other)
    assert not win.open_library(other / "people")
    assert win.library.root == lib.resolve()
    assert "软链接" in win.prompter.choice_text


def test_missing_folder_says_so(win, tmp_path):
    assert not win.open_library(tmp_path / "gone")
    assert "找不到这个文件夹" in win.prompter.choice_text


def test_long_paths_can_wrap_in_the_message(win, tmp_path):
    deep = tmp_path / ("a" * 40) / ("b" * 40)
    deep.mkdir(parents=True)
    assert not win.open_library(deep)
    assert "/\u200b" in win.prompter.choice_text


# ----------------------------------------------------------------- pickers
@pytest.fixture()
def picker_calls(monkeypatch):
    from forest.gui import pickers
    calls = []
    monkeypatch.setattr(pickers.QFileDialog, "getExistingDirectory",
                        lambda *a: calls.append(("folder",) + a[1:]) or "/picked")
    monkeypatch.setattr(pickers.QFileDialog, "getOpenFileName",
                        lambda *a: calls.append(("open",) + a[1:]) or ("/picked.forest", ""))
    monkeypatch.setattr(pickers.QFileDialog, "getSaveFileName",
                        lambda *a: calls.append(("save",) + a[1:]) or ("/saved.forest", ""))
    shown = []
    from forest.gui import dialogs
    monkeypatch.setattr(dialogs.ChoiceDialog, "exec_choice",
                        lambda self: shown.append(self.windowTitle()) or "ok")
    return pickers, calls, shown


def test_pickers_outside_flatpak_never_ask_the_portal(app, picker_calls, monkeypatch):
    pickers, calls, shown = picker_calls
    monkeypatch.setattr(pickers.flatpak, "inside", lambda: False)
    monkeypatch.setattr(pickers, "file_chooser_version", lambda: pytest.fail("asked the portal"))
    assert pickers.folder(None, "t", "/start") == "/picked"
    assert pickers.open_file(None, "t", "/s", "*") == "/picked.forest"
    assert pickers.save_file(None, "t", "/s", "*") == "/saved.forest"
    assert [c[0] for c in calls] == ["folder", "open", "save"] and not shown


def test_flatpak_without_a_file_chooser_says_so(app, picker_calls, monkeypatch):
    pickers, calls, shown = picker_calls
    monkeypatch.setattr(pickers.flatpak, "inside", lambda: True)
    monkeypatch.setattr(pickers, "file_chooser_version", lambda: 0)
    assert pickers.folder(None, "t") == ""
    assert pickers.open_file(None, "t", "", "*") == ""
    assert pickers.save_file(None, "t", "", "*") == ""
    assert not calls
    assert shown == [pickers.NO_PORTAL_TITLE] * 3


def test_flatpak_folder_needs_file_chooser_version_3(app, picker_calls, monkeypatch):
    pickers, calls, shown = picker_calls
    monkeypatch.setattr(pickers.flatpak, "inside", lambda: True)
    monkeypatch.setattr(pickers, "file_chooser_version", lambda: 2)
    assert pickers.folder(None, "t") == ""
    assert pickers.open_file(None, "t", "", "*") == "/picked.forest"
    monkeypatch.setattr(pickers, "file_chooser_version", lambda: 4)
    assert pickers.folder(None, "t") == "/picked"
    assert shown == [pickers.NO_PORTAL_TITLE]


def test_file_chooser_version_reading():
    from forest.gui import pickers
    asked = []
    assert pickers.file_chooser_version(lambda i, n: asked.append((i, n)) or 3) == 3
    assert asked == [("org.freedesktop.portal.FileChooser", "version")]
    assert pickers.file_chooser_version(lambda i, n: None) == 0
    assert pickers.file_chooser_version(lambda i, n: "junk") == 0
    def boom(i, n):
        raise ImportError
    assert pickers.file_chooser_version(boom) == 0


def test_file_chooser_version_from_the_real_bus_is_a_number(app):
    # No portal runs here (or none is reachable): the answer is a plain int,
    # and asking does not hang or raise.
    from forest.gui import pickers
    assert isinstance(pickers.file_chooser_version(), int)


def test_bundle_uses_qt_dialogs(monkeypatch):
    from PySide6.QtCore import QCoreApplication, Qt
    from forest.gui import pickers
    attr = Qt.ApplicationAttribute.AA_DontUseNativeDialogs
    before = QCoreApplication.testAttribute(attr)
    try:
        monkeypatch.setattr(pickers.bundle, "active", lambda: False)
        QCoreApplication.setAttribute(attr, False)
        pickers.configure()
        assert not QCoreApplication.testAttribute(attr)
        monkeypatch.setattr(pickers.bundle, "active", lambda: True)
        pickers.configure()
        assert QCoreApplication.testAttribute(attr)
    finally:
        QCoreApplication.setAttribute(attr, before)


def test_choose_library_goes_through_the_picker(app, monkeypatch):
    from forest.gui import dialogs
    seen = []
    monkeypatch.setattr(dialogs.pickers, "folder", lambda *a: seen.append(a) or "")
    assert dialogs.Prompter().choose_library(None, "/start") is None
    assert seen and seen[0][2] == "/start"


# ----------------------------------------------------------------- edits
def test_edit_one_field_changes_one_line(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    assert win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Cascade Timber")
    assert win.windowTitle().startswith("* ") or win.editor.has_changes()
    assert win.save_current()
    after = path.read_bytes()
    assert diff_lines(before, after) == ["-org: Cascade Timber Co.", "+org: Cascade Timber"]
    assert not win.editor.has_changes()


def test_comment_after_value_is_kept(win, lib):
    path = lib / "people" / "lena-fischer.md"
    win.select("lena-fischer")
    win.editor.binding("role").widget.setText("Senior GIS analyst")
    assert win.save_current()
    assert "role: Senior GIS analyst  # 去年刚升职" in path.read_text(encoding="utf-8")


def test_untouched_save_writes_nothing(win, lib):
    before = snapshot(lib)
    mtimes = {p: p.stat().st_mtime_ns for p in (lib / "people").iterdir()}
    for stem in ["alex-morgan", "chen-yu", "lena-fischer", "wang-xiao"]:
        assert win.select(stem)
        assert not win.editor.has_changes(), stem
        assert win.save_current()
    assert snapshot(lib) == before
    assert {p: p.stat().st_mtime_ns for p in (lib / "people").iterdir()} == mtimes
    assert "unsaved" not in win.prompter.kinds()


def test_block_list_is_shown_but_kept_verbatim(win, lib):
    path = lib / "people" / "chen-yu.md"
    before = path.read_bytes()
    win.select("chen-yu")
    b = win.editor.binding("aliases")
    assert b is not None and not b.editable
    win.editor.binding("role").widget.setText("项目经理")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["-role: 经理", "+role: 项目经理"]


def test_tags_and_dates(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    tags = win.editor.binding("tags").widget
    tags.remove("数据")
    tags.add("gis，python")
    win.editor.binding("met").widget.setText("2026-09-03")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-tags: [同学, forestry, 数据]",
        "+tags: [同学, forestry, gis, python]",
        "-met: 2026-09-02",
        "+met: 2026-09-03",
    ]
    assert "gis" in [win.tag_filter.itemText(i) for i in range(win.tag_filter.count())]


def test_contact_fields_hidden_but_kept(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    for key in ("last_contact", "next_contact", "next_reason"):
        assert win.editor.binding(key) is None
    assert "下次联系 2027-03-10" in win.editor.hint.text()
    win.editor.binding("org").widget.setText("OSU")
    assert win.save_current()
    after = path.read_bytes()
    assert b"next_contact: 2027-03-10" in after and b"next_reason:" in after
    assert len(diff_lines(before, after)) == 2


def test_bad_date_is_not_saved(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    win.editor.binding("met").widget.setText("2027-02-30")
    assert not win.save_current()
    assert path.read_bytes() == before
    assert "info" in win.prompter.kinds()


def test_body_edit_and_crlf_preserved(win, lib):
    path = lib / "people" / "lena-fischer.md"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    win.rescan()
    win.select("lena-fischer")
    text = win.editor.body_edit.toPlainText()
    win.editor.body_edit.setPlainText(text.replace("LiDAR 的实习生", "LiDAR 的暑期实习生"))
    assert win.save_current()
    data = path.read_bytes()
    assert b"LiDAR \xe7\x9a\x84\xe6\x9a\x91\xe6\x9c\x9f" in data
    assert data.count(b"\r\n") == data.count(b"\n")


def test_unsaved_prompt_on_switch(win, lib):
    win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Somewhere else")
    win.prompter.queue("unsaved", "cancel")
    assert not win.select("alex-morgan")
    assert win.current.stem == "lena-fischer"
    assert win.editor.binding("org").widget.text() == "Somewhere else"

    win.prompter.queue("unsaved", "discard")
    assert win.select("alex-morgan")
    assert b"Cascade Timber Co." in (lib / "people" / "lena-fischer.md").read_bytes()
    win.select("lena-fischer")
    assert win.editor.binding("org").widget.text() == "Cascade Timber Co."

    win.editor.binding("org").widget.setText("Saved on switch")
    win.prompter.queue("unsaved", "save")
    assert win.select("alex-morgan")
    assert b"org: Saved on switch" in (lib / "people" / "lena-fischer.md").read_bytes()


# --------------------------------------------------------- quick actions
def test_record_contact(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    win.prompter.queue("contact", (TODAY, "咖啡", "聊了实习"))
    win.action_contact()
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-last_contact:", "+last_contact: 2027-03-05", "+- 2027-03-05 咖啡 聊了实习"]


def test_record_exchange(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    win.prompter.queue("exchange", (TODAY, "收礼", "一本书", "生日", "已致谢", ""))
    win.editor.btn_exchange.click()
    assert win.prompter.asked[-1] == ("exchange", TODAY)
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["+| 2027-03-05 | 收礼 | 一本书 | 生日 | 已致谢 |"]


def test_cancelled_quick_action_changes_nothing(win, lib):
    before = snapshot(lib)
    win.select("lena-fischer")
    win.action_contact()
    win.action_exchange()
    assert not win.editor.has_changes()
    assert snapshot(lib) == before


def test_toggle_task(win, lib):
    from PySide6.QtCore import Qt
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    rows = win.editor.promises.rows
    assert len(rows) == 2
    assert not rows[0].check.isChecked() and rows[1].check.isChecked()
    rows[0].check.click()
    assert win.save_current()
    d = diff_lines(before, path.read_bytes())
    assert d == ["-- [ ] 把样地照片按编号整理好发给他", "+- [x] 把样地照片按编号整理好发给他"]
    assert win.editor.promises.rows[0].check.isChecked()


def _add_promise(win, text, due=""):
    entry = win.editor.promises.entry
    entry.text.setText(text)
    entry.due.line.setText(due)
    entry.due._on_edited(due)
    entry.text.returnPressed.emit()           # Enter in the text box


def test_add_promise_from_the_panel(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    _add_promise(win, "  下周把论文清单发给他 ", "2027-03-12")
    panel = win.editor.promises
    assert [r.label.text() for r in panel.rows][-1] == "下周把论文清单发给他"
    assert panel.rows[-1].pill.text() == "7 天后截止"
    assert panel.entry.text.text() == "" and panel.entry.due.text() == ""
    # The notes show it at once, before saving.
    assert "- [ ] 下周把论文清单发给他（截止 2027-03-12）" in win.editor.body_edit.toPlainText()
    assert win.editor.has_changes() and win.windowTitle().startswith("* ")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["+- [ ] 下周把论文清单发给他（截止 2027-03-12）"]


def test_add_promise_needs_text_and_a_good_date(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    entry = win.editor.promises.entry
    _add_promise(win, "   ")
    assert not entry.btn.isEnabled()
    _add_promise(win, "寄书", "2027-13-01")
    assert not entry.btn.isEnabled() and entry.text.text() == "寄书"
    assert len(win.editor.promises.rows) == 2
    assert not win.editor.has_changes()
    assert path.read_bytes() == before


def test_edit_and_delete_promise(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    panel = win.editor.promises
    panel.rows[1].act_edit.trigger()
    edit = panel.edit_entry
    assert edit.text.text() == "借的教材还回去" and edit.due.text() == ""
    edit.text.setText("借的两本教材还回去")
    edit.text.returnPressed.emit()
    assert panel.edit_entry is None
    assert [r.label.text() for r in panel.rows] == ["把样地照片按编号整理好发给他", "借的两本教材还回去"]
    assert panel.rows[1].check.isChecked()                 # still kept
    panel.rows[0].act_delete.trigger()
    assert [r.label.text() for r in panel.rows] == ["借的两本教材还回去"]
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-- [ ] 把样地照片按编号整理好发给他", "-- [x] 借的教材还回去", "+- [x] 借的两本教材还回去"]


def test_cancel_promise_edit_changes_nothing(win):
    win.select("alex-morgan")
    panel = win.editor.promises
    panel.start_edit(0)
    panel.edit_entry.text.setText("别的")
    panel.edit_entry.btn_cancel.click()
    assert panel.edit_entry is None and panel.rows[0].isVisibleTo(panel)
    assert panel.rows[0].label.text() == "把样地照片按编号整理好发给他"
    assert not win.editor.has_changes()


def test_promises_follow_unsaved_notes_and_keep_them(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    ed = win.editor
    # Typing in the notes shows up in the panel without saving.
    ed.body_edit.setPlainText(ed.body_edit.toPlainText().replace(
        "- [x] 借的教材还回去", "- [x] 借的教材还回去\n- [ ] 手写的一条（截止 2027-03-04）"))
    assert [r.label.text() for r in ed.promises.rows][-1] == "手写的一条"
    assert ed.promises.rows[-1].pill.text() == "过期 1 天"
    # An unsaved field and the unsaved notes both survive a change in the panel.
    ed.binding("role").widget.setText("项目经理")
    ed.body_edit.setPlainText(ed.body_edit.toPlainText().replace("## 引荐", "## 引荐\n没保存的一行"))
    ed.promises.rows[0].check.click()
    _add_promise(win, "从面板加的")
    text = ed.body_edit.toPlainText()
    assert "- [x] 把样地照片按编号整理好发给他" in text and "没保存的一行" in text
    assert ed.binding("role").widget.text() == "项目经理"
    assert win.save_current()
    d = diff_lines(before, path.read_bytes())
    assert "+- [ ] 手写的一条（截止 2027-03-04）" in d and "+- [ ] 从面板加的" in d
    assert "+没保存的一行" in d and "+role: 项目经理" in d


def test_promise_input_is_cleared_for_another_person(win):
    win.select("alex-morgan")
    win.editor.promises.entry.text.setText("写了一半")
    win.prompter.queue("unsaved", "discard")
    win.select("chen-yu")
    assert win.editor.promises.entry.text.text() == ""
    assert [r.label.text() for r in win.editor.promises.rows] == ["寄一份病虫害识别的论文清单", "春节后发问候"]


def test_promises_empty_state_points_to_the_input(win, lib):
    win.prompter.queue("new_person", ("赵六", "zhao-liu"))
    win.action_new_person()
    panel = win.editor.promises
    assert panel.rows == [] and panel.empty.isVisibleTo(panel)
    assert "- [ ]" not in panel.empty.text() and "回车" in panel.empty.text()
    assert panel.entry.isVisibleTo(panel)
    _add_promise(win, "第一件")
    assert [r.label.text() for r in panel.rows] == ["第一件"] and not panel.empty.isVisibleTo(panel)


def test_read_only_person_promises_cannot_change(win):
    win.select("alex-morgan")
    win.current.read_only_reason = "unclosed"
    win.editor.refresh()
    panel = win.editor.promises
    assert not panel.entry.isVisibleTo(panel)
    assert all(not r.check.isEnabled() and not r.menu_button.isVisibleTo(r) for r in panel.rows)
    panel.start_edit(0)
    assert panel.edit_entry is None
    assert not win.editor.add_task("不会加上")
    assert "不会加上" not in win.editor.body_edit.toPlainText()
    win.current.read_only_reason = None


def test_reminders_show_promise_due_dates(win, lib):
    win.select("lena-fischer")
    win.editor.promises.start_edit(0)
    entry = win.editor.promises.edit_entry
    entry.due.setText("2027-03-06")
    entry._update()
    entry.btn.click()
    assert win.save_current()
    assert win.show_reminders()
    rows = [(r.title.text(), r.pill.text()) for r in win.reminders_page.rows
            if r.title.text() == "把简历按她说的改成一页"]
    assert rows == [("把简历按她说的改成一页", "明天截止")]


def test_follow_ups_have_two_lists(win, lib):
    from forest.gui.promises import GROUP_TITLES
    from forest.vault.body import MINE, THEIRS
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    panel = win.editor.promises
    assert panel.groups[MINE].isVisibleTo(panel) and not panel.groups[THEIRS].isVisibleTo(panel)
    assert panel.direction() == MINE
    assert panel.entry.text.placeholderText() == "答应了对方什么？写好按回车"
    panel.picker.buttons[THEIRS].click()
    assert panel.direction() == THEIRS
    assert panel.entry.text.placeholderText() == "对方答应了什么？写好按回车"
    _add_promise(win, "帮忙介绍做遥感的朋友", "2027-03-04")
    assert panel.groups[THEIRS].isVisibleTo(panel)
    assert panel.group_titles[THEIRS].text() == GROUP_TITLES[THEIRS]
    assert [r.label.text() for r in panel.rows_in(THEIRS)] == ["帮忙介绍做遥感的朋友"]
    assert [r.label.text() for r in panel.rows_in(MINE)] == ["把简历按她说的改成一页"]
    assert panel.direction() == THEIRS                     # stays for the next one
    _add_promise(win, "给项目反馈")
    assert [r.label.text() for r in panel.rows_in(THEIRS)] == ["帮忙介绍做遥感的朋友", "给项目反馈"]
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "+### 对方答应我的", "+- [ ] 帮忙介绍做遥感的朋友（截止 2027-03-04）", "+- [ ] 给项目反馈", "+"]
    assert "把简历按她说的改成一页\n\n### 对方答应我的\n" in path.read_text(encoding="utf-8")
    # The reminders say who owes whom; what they promised is there to chase.
    assert win.show_reminders()
    rows = {r.title.text(): (r.detail.text(), r.pill.text()) for r in win.reminders_page.rows}
    assert rows["帮忙介绍做遥感的朋友"] == ("Lena Fischer 答应我", "过期 1 天")
    assert rows["把简历按她说的改成一页"] == ("我答应 Lena Fischer", "")
    assert rows["给项目反馈"] == ("Lena Fischer 答应我", "")


def test_cancel_and_reopen_a_follow_up(win, lib):
    from forest.vault.body import CANCELLED, OPEN
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    panel = win.editor.promises
    row = panel.rows[0]
    assert row.act_cancel.isVisible() and not row.act_reopen.isVisible()
    row.act_cancel.trigger()
    row = panel.rows[0]
    assert row.task.state == CANCELLED and row.pill.text() == "已取消"
    assert row.label.property("done") and not row.check.isChecked() and row.check.cancelled
    assert row.act_reopen.isVisible() and not row.act_cancel.isVisible()
    assert not row.act_postpone.isVisible()
    assert "- [-] 把样地照片按编号整理好发给他" in win.editor.body_edit.toPlainText()
    assert win.save_current()
    assert win.show_reminders()
    assert "把样地照片按编号整理好发给他" not in [r.title.text() for r in win.reminders_page.rows]
    # A click on the tick of a cancelled one opens it again.
    win.select("alex-morgan")
    panel = win.editor.promises
    panel.rows[0].check.click()
    assert panel.rows[0].task.state == OPEN and not panel.rows[0].pill.text()
    # A done one reopens the same way.
    panel.rows[1].check.click()
    assert panel.rows[1].task.state == OPEN
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["-- [x] 借的教材还回去", "+- [ ] 借的教材还回去"]


def test_postpone_a_follow_up(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    panel = win.editor.promises
    assert not panel.rows[0].act_postpone.isVisible()      # nothing to move without a date
    panel.start_postpone(0)
    assert panel.edit_entry is None
    panel.start_edit(0)
    panel.edit_entry.due.setText("2027-03-01")
    panel.edit_entry._update()
    panel.edit_entry.btn.click()
    row = panel.rows[0]
    assert row.pill.text() == "过期 4 天" and row.act_postpone.isVisible()
    row.act_postpone.trigger()
    entry = panel.edit_entry
    # Overdue: a week from today, not from the old date.
    assert entry.due.text() == "2027-03-12" and entry.btn.isEnabled()
    entry.due.setText("2027-03-01")
    entry._update()
    assert not entry.btn.isEnabled()                       # the same date is no postponement
    entry.btn_cancel.click()
    assert panel.edit_entry is None and panel.rows[0].isVisibleTo(panel)
    panel.start_postpone(0)
    panel.edit_entry.due.line.returnPressed.emit()
    row = panel.rows[0]
    assert row.pill.text() == "7 天后截止"
    assert row.note.isVisibleTo(row) and row.note.text() == "原定 2027-03-01，已延期"
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-- [ ] 把简历按她说的改成一页", "+- [ ] 把简历按她说的改成一页（截止 2027-03-12，原定 2027-03-01）"]


def test_follow_up_menu_offers_what_fits_the_state(win):
    win.select("alex-morgan")
    open_row, done_row = win.editor.promises.rows
    assert [a.isVisible() for a in (open_row.act_postpone, open_row.act_cancel, open_row.act_reopen)] == \
        [False, True, False]
    assert [a.isVisible() for a in (done_row.act_postpone, done_row.act_cancel, done_row.act_reopen)] == \
        [False, False, False]
    assert done_row.check.toolTip() == "标记为没做完"


# ------------------------------------------------------------- conflicts
def test_conflict_cancel_keeps_both_versions(win, lib):
    path = lib / "people" / "lena-fischer.md"
    win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Mine")
    outside = path.read_bytes().replace(b"GIS analyst", b"GIS lead")
    path.write_bytes(outside)
    win.prompter.queue("conflict", "cancel")
    assert not win.save_current()
    assert path.read_bytes() == outside
    kinds = win.prompter.kinds()
    assert kinds.count("conflict") == 1 and "diff" in kinds
    diff_text = next(a[1] for a in win.prompter.asked if a[0] == "diff")
    assert "+org: Mine" in diff_text and "-role: GIS lead" in diff_text
    assert win.editor.binding("org").widget.text() == "Mine"


def test_conflict_reload(win, lib):
    path = lib / "people" / "lena-fischer.md"
    win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Mine")
    path.write_bytes(path.read_bytes().replace(b"GIS analyst", b"GIS lead"))
    win.prompter.queue("conflict", "reload")
    assert not win.save_current()
    assert win.editor.binding("role").widget.text() == "GIS lead"
    assert win.editor.binding("org").widget.text() == "Cascade Timber Co."
    assert not win.editor.has_changes()


def test_conflict_save_copy(win, lib):
    path = lib / "people" / "lena-fischer.md"
    win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Mine")
    outside = path.read_bytes().replace(b"GIS analyst", b"GIS lead")
    path.write_bytes(outside)
    win.prompter.queue("conflict", "copy")
    assert win.save_current()
    assert path.read_bytes() == outside
    copies = list((lib / "people").glob("lena-fischer-copy-*.md"))
    assert len(copies) == 1
    assert b"org: Mine" in copies[0].read_bytes()
    assert "info" not in win.prompter.kinds() and copies[0].name in win.notice.text()
    assert stat.S_IMODE(copies[0].stat().st_mode) == 0o600


def test_conflict_deleted(win, lib):
    path = lib / "people" / "lena-fischer.md"
    win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Mine")
    path.unlink()
    win.prompter.queue("conflict", "cancel")
    assert not win.save_current()
    assert ("conflict", "Lena Fischer", "deleted") in win.prompter.asked
    assert not path.exists()


def test_external_change_shows_reload_bar(win, lib):
    path = lib / "people" / "alex-morgan.md"
    win.select("alex-morgan")
    assert not win.check_external()
    assert win.ext_bar.isHidden()
    path.write_bytes(path.read_bytes().replace(b"Alex Morgan", b"Alexandra Morgan", 1))
    assert win.check_external()
    assert not win.ext_bar.isHidden()
    win.ext_reload.click()
    assert win.ext_bar.isHidden()
    assert win.editor.binding("name").widget.text() == "Alexandra Morgan"


def test_rescan_picks_up_new_and_removed_files(win, lib):
    shutil.copy(lib / "people" / "lena-fischer.md", lib / "people" / "lena-two.md")
    (lib / "people" / "chen-yu.md").unlink()
    win.rescan()
    assert sorted(win.visible_stems()) == ["alex-morgan", "lena-fischer", "lena-two", "wang-xiao"]


def test_exclude_symlink(win, lib):
    link = lib / "people" / "alias-link.md"
    link.symlink_to(lib / "people" / "alex-morgan.md")
    win.rescan()
    assert "alias-link" not in win.visible_stems()


# ---------------------------------------------------------- new person
def test_new_person(win, lib):
    win.prompter.queue("new_person", ("赵六", "zhao-liu"))
    win.action_new_person()
    path = lib / "people" / "zhao-liu.md"
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "name: 赵六" in path.read_text(encoding="utf-8")
    assert win.current.stem == "zhao-liu"
    assert "zhao-liu" in win.visible_stems()


# ------------------------------------------------------------- preview
def test_preview_links_ask_and_remote_images_blocked(app, tmp_path):
    opened = []
    answers = [False, True]
    asked = []

    def confirm(url):
        asked.append(url)
        return answers.pop(0)

    b = SafeBrowser(confirm=confirm, opener=opened.append)
    from PySide6.QtGui import QImage
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0)
    assert image.save(str(tmp_path / "pic.png"))
    b.show_markdown("![x](https://example.invalid/t.png) ![y](pic.png) [link](https://example.invalid/)",
                    tmp_path)
    b.loadResource(2, QUrl("https://example.invalid/t.png"))
    b.loadResource(2, QUrl("http://example.invalid/u.png"))
    assert "https://example.invalid/t.png" in b.blocked
    assert "http://example.invalid/u.png" in b.blocked
    assert not any("pic.png" in u for u in b.blocked)
    b.anchorClicked.emit(QUrl("https://example.invalid/"))
    assert opened == []
    b.anchorClicked.emit(QUrl("https://example.invalid/"))
    assert [u.toString() for u in opened] == ["https://example.invalid/"]
    assert asked == ["https://example.invalid/"] * 2


def test_editor_preview_toggle(win):
    win.select("alex-morgan")
    win.editor.btn_preview.setChecked(True)
    assert win.editor.body_stack.currentWidget() is win.editor.preview
    assert "Avery" in win.editor.preview.toPlainText()
    win.editor.btn_preview.setChecked(False)
    assert win.editor.body_stack.currentWidget() is win.editor.body_edit


# ------------------------------------------------------------- widgets
def test_tag_edit(app):
    t = TagEdit()
    t.set_values(["a", "b"])
    t.add("c, d、e，a")
    assert t.values() == ["a", "b", "c", "d", "e"]
    t.remove("b")
    assert t.values() == ["a", "c", "d", "e"]
    t.input.setText("f")
    assert t.values() == ["a", "c", "d", "e", "f"]


def test_date_edit(app):
    d = DateEdit()
    d.setText("")
    assert d.is_valid()
    d.setText("2027-02-29")
    assert not d.is_valid()
    d.set_date(dt.date(2027, 3, 1))
    assert d.text() == "2027-03-01" and d.is_valid()


# ------------------------------------------------------------- settings
def test_settings_store_only_paths(win, lib, tmp_path):
    win.select("alex-morgan")
    win.editor.binding("org").widget.setText("OSU")
    win.save_current()
    path = tmp_path / "cfg" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"library", "recent_libraries", "due_days",
                         "model", "backend", "ctx", "kv_q8", "server_path", "draft_language",
                         "chinese_font", "ui_language"}
    assert data["library"] == str(lib.resolve())
    text = path.read_text(encoding="utf-8")
    for word in ["Alex", "Morgan", "alex-morgan", "王晓", "OSU"]:
        assert word not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# ------------------------------------------------------------- reminders
def test_reminders_is_the_home_page(win):
    assert win.current is None
    assert win.content.currentWidget() is win.reminders_page
    assert win.nav_reminders.isChecked()
    assert win.nav_reminders.text_label.text() == "今天"
    # Only what is for today counts: 陈雨's 下次联系 was four days ago.
    assert win.nav_reminders.badge.text() == "1"
    assert win.reminders_page.section_titles() == [
        "今天要联系", "即将到来", "待办事项", "好久不见", "随手记录"]
    assert [win.reminders_page.section_count(t) for t in ("今天要联系", "即将到来", "待办事项")] == [1, 2, 5]
    first = win.reminders_page.rows[0]
    assert first.stem == "chen-yu" and first.pill.text() == "过期 4 天"
    assert first.detail.text() == "春节后问候"


def test_reminder_row_opens_person(win):
    win.search.setText("Lena")
    row = next(r for r in win.reminders_page.rows if r.stem == "wang-xiao")
    row.clicked.emit(row.stem)
    assert win.current is not None and win.current.stem == "wang-xiao"
    assert win.content.currentWidget() is win.editor
    assert not win.nav_reminders.isChecked()
    assert win.search.text() == ""


def test_show_reminders_asks_about_unsaved_edits(win, lib):
    win.select("chen-yu")
    win.editor.binding("org").widget.setText("Somewhere")
    win.editor.binding("org").widget.textEdited.emit("Somewhere")
    win.prompter.queue("unsaved", "cancel")
    assert not win.show_reminders()
    assert win.current is not None and win.content.currentWidget() is win.editor
    win.prompter.queue("unsaved", "discard")
    assert win.show_reminders()
    assert win.current is None and win.content.currentWidget() is win.reminders_page
    assert b"Somewhere" not in (lib / "people" / "chen-yu.md").read_bytes()


def test_reminder_settings_are_saved(win, tmp_path):
    win.action_reminder_settings()                       # 今天's 提醒设置…: the Reminders pane
    pane = win.settings_window().reminders
    assert win.settings_window().pane == "reminders" and pane.due.value() == 7
    pane.due.setValue(3)
    pane.apply()
    win.settings_window().close()
    assert [c.person.stem for c in win.reminders.contacts] == ["chen-yu"]
    # Within 3 days: Lena (in 3 days), not Alex (in 5).
    assert [u.person.stem for u in win.reminders.upcoming] == ["lena-fischer"]
    assert win.reminders_page.section_count("即将到来") == 1
    assert "约好的联系提前 3 天列在这里。" in [n.text() for n in win.reminders_page.findChildren(QtWidgets.QLabel, "Hint")]
    saved = json.loads((tmp_path / "cfg" / "settings.json").read_text())
    assert saved["due_days"] == 3 and "stale_days" not in saved


def _type_days(win, text):
    line = win.editor.binding("contact_every").widget.line
    line.setText(text)
    line.textEdited.emit(text)


def test_contact_every_in_profile(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    b = win.editor.binding("contact_every")
    assert b is not None and b.kind == "days"
    assert b.widget.text() == "" and b.widget.line.placeholderText() == "不提醒"
    assert b.widget.suffix.text() == "填天数就开启提醒，比如 30"
    # An untouched, unset 联系频率 writes nothing.
    win.editor.binding("role").widget.setText("博士生")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["-role: 研究生", "+role: 博士生"]
    assert win.reminders.quiet == []

    before = path.read_bytes()
    _type_days(win, "30天")
    assert win.editor.binding("contact_every").widget.suffix.text() == "天没联系就提醒"
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["+contact_every: 30"]
    # Last contact 2026-11-20 + 30 days = 2026-12-20, 75 days ago.
    assert [(c.person.stem, c.kind, c.days, c.every) for c in win.reminders.quiet] == [
        ("wang-xiao", "cycle", -75, 30)]
    assert win.reminders_page.section_count("好久不见") == 1
    row = next(r for r in win.reminders_page.rows if r.stem == "wang-xiao" and r.pill.text() == "过期 75 天")
    assert row.detail.text() == "上次联系 2026-11-20 · 每 30 天联系一次"

    # Emptying it turns the reminder off again.
    _type_days(win, "")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["+contact_every:"]
    assert win.reminders.quiet == []


@pytest.mark.parametrize("value", ["0", "两个月", "5000"])
def test_bad_contact_every_is_not_saved(win, lib, value):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    _type_days(win, value)
    assert win.editor.binding("contact_every").widget.line.property("invalid") is True
    assert win.editor.validate() == ["contact_every"]
    assert win.editor.problem_text(["contact_every"]) == "联系频率要写成 1 到 3650 之间的天数，或者留空。"
    assert not win.save_current()
    assert path.read_bytes() == before


def test_contact_every_written_by_hand(win, lib):
    path = lib / "people" / "lena-fischer.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("name: Lena Fischer",
                                 "name: Lena Fischer\ncontact_every: 2 weeks  # 实习期间", 1), encoding="utf-8")
    win.rescan()
    win.refresh_reminders()
    assert win.reminders_page.section_count("资料写法不对") == 1
    row = next(r for r in win.reminders_page.rows
               if r.stem == "lena-fischer" and r.detail.text().startswith("联系频率"))
    assert row.detail.text() == "联系频率要写成 1 到 3650 之间的天数"

    path.write_text(path.read_text(encoding="utf-8").replace("2 weeks", "14 days"), encoding="utf-8")
    win.rescan()
    win.refresh_reminders()
    # Lena has a contact planned for 2027-03-08, so she isn't 好久不见 yet.
    assert win.reminders.quiet == []
    path.write_text(path.read_text(encoding="utf-8").replace("next_contact: 2027-03-08", "next_contact:"),
                    encoding="utf-8")
    win.rescan()
    assert [(c.person.stem, c.kind) for c in win.reminders.quiet] == [("lena-fischer", "never")]
    row = next(r for r in win.reminders_page.rows_in("好久不见"))
    assert row.detail.text() == "还没有联系记录 · 每 14 天联系一次" and row.pill.text() == ""
    # Shown as written, and left alone when another field is saved.
    before = path.read_bytes()
    win.select("lena-fischer")
    assert win.editor.binding("contact_every").widget.text() == "14 days"
    win.editor.binding("role").widget.setText("Analyst")
    assert win.save_current()
    assert [l for l in diff_lines(before, path.read_bytes()) if "contact_every" in l] == []


def test_contact_clears_due_next_contact(win, lib):
    path = lib / "people" / "chen-yu.md"
    before = path.read_bytes()
    win.select("chen-yu")
    win.prompter.queue("contact", (TODAY, "微信", "拜了晚年"))
    win.action_contact()
    assert win.prompter.asked[-1] == ("contact", TODAY)
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-last_contact: 2026-12-28", "-next_contact: 2027-03-01", "-next_reason: 春节后问候",
        "+last_contact: 2027-03-05", "+next_contact:", "+next_reason:",
        "+- 2027-03-05 微信 拜了晚年"]
    assert "chen-yu" not in [c.person.stem for c in win.reminders.contacts]
    assert win.nav_reminders.badge.text() == ""


def test_contact_keeps_future_next_contact(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    win.prompter.queue("contact", (TODAY, "邮件", "约了下周"))
    win.action_contact()
    assert win.save_current()
    diff = diff_lines(before, path.read_bytes())
    assert not any("next_" in d for d in diff)
    assert "lena-fischer" in [u.person.stem for u in win.reminders.upcoming]


def test_contact_dialog_values(app):
    from forest.gui.dialogs import ContactDialog
    d = ContactDialog(None, TODAY)
    assert not hasattr(d, "next_date")
    d.occasion.setText("微信")
    assert d.values() == (TODAY, "微信", "")
    d.date.setText("2027-02-30")
    assert d.validate()
    d.date.setText("2027-03-01")
    assert d.values()[0] == dt.date(2027, 3, 1)
    d.deleteLater()


BUNDLED = ["Noto Sans", "JetBrains Mono", "Source Han Sans CN"]


@pytest.mark.parametrize("installed, chinese, expected", [
    (BUNDLED, "sourcehan", ["JetBrains Mono", "Source Han Sans CN", "Noto Sans"]),
    (BUNDLED, "nonsense", ["JetBrains Mono", "Source Han Sans CN", "Noto Sans"]),          # unknown: the default
    # 霞鹜文楷 is gone: an older setting gets 思源黑体, even with WenKai installed.
    (BUNDLED + ["LXGW WenKai"], "wenkai", ["JetBrains Mono", "Source Han Sans CN", "Noto Sans"]),
    (["Noto Sans CJK SC", "JetBrains Mono NL"], "sourcehan", ["JetBrains Mono NL", "Noto Sans CJK SC", "Noto Sans"]),
    (["Noto Sans", "Inter", "Alibaba PuHuiTi 3.0"], "sourcehan", ["Noto Sans"]),   # missing: no stand-in
])
def test_font_families(installed, chinese, expected):
    from forest.gui.theme import font_families
    assert font_families("Noto Sans", installed, chinese) == expected


def test_avatar_letter_is_not_bold(app):
    """The letter in a round avatar is Medium: Bold looked heavy (issue from JL)."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont, QPainter, QPixmap
    from forest.gui import theme
    used = []

    class Spy(QPainter):
        def drawText(self, *a):
            used.append(self.font().weight())
            return super().drawText(*a)

    pm = QPixmap(68, 68)
    p = Spy(pm)
    theme.paint_avatar(p, QRectF(0, 0, 68, 68), "王晓", "wang-xiao")
    p.end()
    assert used == [QFont.Weight.Medium]


def test_chinese_font_is_source_han_sans_only(win):
    from forest import settings as settings_mod
    from forest.gui import theme
    assert win.settings.chinese_font == "sourcehan"
    assert set(theme.CHINESE_FONTS) == set(settings_mod.CHINESE_FONTS) == {"sourcehan"}
    assert not hasattr(win, "action_chinese_font")


def test_ui_language_setting(win, tmp_path, monkeypatch):
    from forest import i18n
    from forest import settings as settings_mod
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    win.relaunch_command = lambda: ["/usr/bin/python3", "-I", "-m", "forest"]
    win.show()
    assert win.settings.ui_language == ""
    win.action_ui_language("en")                         # 设置 › 通用 › 界面语言
    assert win.settings.ui_language == "en"
    assert settings_mod.load(tmp_path / "cfg" / "settings.json").ui_language == "en"
    # Asked in the new language whether to restart; 稍后 keeps this window as it was built.
    assert win.prompter.asked[-1] == ("language_restart", "en", True)
    assert win.restart_command is None and win.isVisible()
    assert i18n.language() == "zh"
    # Back to the system language (Chinese here): nothing to restart for.
    win.action_ui_language("")
    assert settings_mod.load(tmp_path / "cfg" / "settings.json").ui_language == ""
    assert win.prompter.kinds().count("language_restart") == 1


def test_ui_language_restart_now_closes_like_quit(win, tmp_path):
    from forest import i18n
    cmd = ["/usr/bin/python3", "-I", "-m", "forest"]
    win.relaunch_command = lambda: cmd
    win.show()
    stopped = []
    win.models.stop = lambda wait=False: stopped.append(wait)
    win.prompter.queue("language_restart", "restart")
    win.action_ui_language("en")
    # The same close as quitting: the model was stopped (and waited for), then __main__ execs.
    assert win.restart_command == cmd
    assert stopped == [True]
    assert not win.isVisible()
    assert i18n.language() == "zh"


def test_ui_language_restart_waits_for_unsaved_changes(win):
    cmd = ["/usr/bin/python3", "-I", "-m", "forest"]
    win.relaunch_command = lambda: cmd
    win.show()
    stopped = []
    win.models.stop = lambda wait=False: stopped.append(wait)
    assert win.select("lena-fischer")
    win.editor.binding("org").widget.setText("Cascade Timber")
    assert win.editor.has_changes()
    # 取消 on "save changes?" cancels the restart too.
    win.prompter.queue("language_restart", "restart")
    win.prompter.queue("unsaved", "cancel")
    win.action_ui_language("en")
    assert win.prompter.kinds()[-2:] == ["language_restart", "unsaved"]
    assert win.restart_command is None and stopped == []
    assert win.editor.has_changes()
    # 保存 saves first, then the window closes for the restart.
    win.action_ui_language("zh")
    win.prompter.queue("language_restart", "restart")
    win.prompter.queue("unsaved", "save")
    win.action_ui_language("en")
    assert win.restart_command == cmd and stopped == [True]
    assert "Cascade Timber" in (win.library.root / "people" / "lena-fischer.md").read_text(encoding="utf-8")


def test_ui_language_without_a_restart_command(win):
    win.relaunch_command = lambda: None
    win.show()
    win.prompter.queue("language_restart", "restart")     # cannot be chosen without a command
    win.action_ui_language("en")
    assert win.prompter.asked[-1] == ("language_restart", "en", False)
    assert win.restart_command is None and win.isVisible()


def test_ui_language_not_saved_means_no_restart(win, monkeypatch):
    from forest import settings as settings_mod
    win.relaunch_command = lambda: ["/usr/bin/python3"]

    def fail(*a, **k):
        raise OSError("read-only")
    monkeypatch.setattr(settings_mod, "save", fail)
    win.action_ui_language("en")
    assert "language_restart" not in win.prompter.kinds()
    assert win.restart_command is None


def test_language_restart_dialog_speaks_the_new_language(app, monkeypatch):
    from forest import i18n
    from forest.gui import dialogs
    seen = []

    def exec_choice(self):
        seen.append((self.windowTitle(), [b.text() for b in self.button_for.values()],
                     [b for b in self.button_for if self.button_for[b].isDefault()]))
        return "cancel"                                   # Escape
    monkeypatch.setattr(dialogs.ChoiceDialog, "exec_choice", exec_choice)
    i18n.set_language("zh")
    p = dialogs.Prompter()
    assert p.language_restart(None, "en", True) == "later"
    assert seen[-1] == ("Restart Forest Now?", ["Restart Now", "Later"], ["later"])
    assert i18n.language() == "zh"                        # only the dialog was in English
    assert p.language_restart(None, "en", False) == "later"
    assert seen[-1][1] == ["OK"]
    i18n.set_language("en")
    p.language_restart(None, "zh", True)
    assert seen[-1] == ("现在重启 Forest 吗？", ["现在重启", "稍后"], ["later"])
    p.language_restart_failed(None, "zh")
    assert seen[-1][0] == "没能重新打开 Forest"
    assert i18n.language() == "en"
    i18n.set_language("zh")


def test_ui_language_setting_is_checked_on_load(tmp_path):
    import json
    from forest import settings as settings_mod
    p = tmp_path / "settings.json"
    assert settings_mod.load(p).ui_language == ""
    p.write_text(json.dumps({"ui_language": "en"}))
    assert settings_mod.load(p).ui_language == "en"
    p.write_text(json.dumps({"ui_language": "klingon"}))
    assert settings_mod.load(p).ui_language == ""


def test_english_window_has_no_chinese_in_menus(app, lib, tmp_path, monkeypatch):
    import re
    from forest import i18n
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    i18n.set_language("en")
    try:
        w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "cfg" / "settings.json",
                       prompter=FakePrompter(), today=lambda: TODAY)
        assert w.open_library(lib)
        texts = []
        def walk(menu):
            texts.append(menu.title())
            for a in menu.actions():
                if a.menu():
                    walk(a.menu())
                elif a.text():
                    texts.append(a.text())
        for a in w.menuBar().actions():
            walk(a.menu())
        allowed = {"中文"}   # the language and font names are written in themselves
        cjk = [t for t in texts if re.search(r"[\u4e00-\u9fff]", t) and t not in allowed]
        assert not cjk, cjk
        assert "Settings…" in texts
        w.close()
    finally:
        i18n.set_language("zh")


def test_chinese_font_setting_is_checked_on_load(tmp_path):
    import json
    from forest import settings as settings_mod
    p = tmp_path / "settings.json"
    assert settings_mod.load(p).chinese_font == "sourcehan"
    p.write_text(json.dumps({"chinese_font": "wenkai"}))         # 霞鹜文楷 was removed
    assert settings_mod.load(p).chinese_font == "sourcehan"
    p.write_text(json.dumps({"chinese_font": "Comic Sans"}))
    assert settings_mod.load(p).chinese_font == "sourcehan"


@pytest.mark.parametrize(("key", "size"), [("sourcehan", 11), ("wenkai", 11)])
def test_ui_font_keeps_weight_and_sizes_to_choice(app, key, size):
    from PySide6.QtGui import QFont
    from forest.gui.theme import ui_font
    base = QFont("Sans Serif", 11)
    base.setWeight(QFont.Weight.Medium)
    f = ui_font(base, key)
    assert f.pointSizeF() == size and f.weight() == QFont.Weight.Medium
    assert f.families()[-1] == base.family() or f.family() == base.family()


def test_chinese_font_applies_to_fixed_text_sizes(app):
    from PySide6.QtGui import QFont
    from forest.gui import theme

    original_font = app.font()
    original_sheet = app.styleSheet()
    try:
        app.setFont(QFont(original_font.family(), 9))
        th = theme.Theme(app)
        label = QtWidgets.QLabel("最近联系")
        label.setObjectName("Display")
        label.ensurePolished()
        assert app.font().pointSizeF() == 10.5
        assert label.font().pixelSize() == 26
        th.set_chinese("wenkai")                         # removed: stays on 思源黑体
        assert th.chinese == "sourcehan"
        assert app.font().pointSizeF() == 10.5
        assert label.font().pixelSize() == 26
    finally:
        app.setStyleSheet(original_sheet)
        app.setFont(original_font)


# ------------------------------------------------------------ local model
import hashlib  # noqa: E402
import time  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
FAKE_SERVER = TESTS_DIR / "fake_llama_server.py"


def wait_for(app, cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


@pytest.fixture()
def model_env(win, tmp_path, stand_in_bwrap):
    """A fake llama-server and one trusted custom model."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wrapper = bindir / "llama-server"
    wrapper.write_text(f'#!/bin/sh\nexec /usr/bin/python3 -I {FAKE_SERVER} "$@"\n')
    wrapper.chmod(0o755)
    ctl = win.models
    ctl.store.dir.mkdir(parents=True, exist_ok=True)
    ctl.settings.server_path = str(wrapper)
    ctl.extra_ro = (TESTS_DIR, bindir)

    def add(name, content=b"normal model", trust=True):
        (ctl.store.dir / name).write_bytes(content)
        if trust:
            ctl.store.record(name, hashlib.sha256(content).hexdigest())
        ctl.models_changed.emit()
    yield ctl, add
    ctl.stop(wait=True)


def bwrap_ok():
    from forest.llm import sandbox
    import subprocess
    bw = sandbox.bwrap_path()
    if not bw:
        return False
    r = subprocess.run([bw, "--unshare-all", "--unshare-user", "--ro-bind", "/usr", "/usr",
                        "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/lib", "/lib",
                        "--", "/usr/bin/true"], capture_output=True)
    return r.returncode == 0


def test_model_lives_in_the_settings_window(win, app):
    """HIG Settings: one 设置… command (Ctrl+,) for one Settings window, in
    库 above 退出; no menu of its own beside it."""
    menus = {a.text(): a.menu() for a in win.menuBar().actions()}
    assert "设置" not in menus
    items = [a.text() for a in menus["库"].actions() if not a.isSeparator()]
    assert items[-3:] == ["设置…", "卸载 Forest…", "退出 Forest"]
    assert "Ctrl+," in [k.toString() for k in win.act_settings.shortcuts()]
    page = win.content.currentWidget()
    win.act_settings.trigger()
    assert win.settings_window().isVisible() and win.content.currentWidget() is page
    win.settings_window().close()
    win.show_assistant()
    win.assistant_page.btn_model.click()                 # 本地模型 on the assistant page
    assert win.settings_window().isVisible() and win.settings_window().pane == "model"
    assert win.content.currentWidget() is win.assistant_page
    win.settings_window().close()


def test_no_stray_windows(win, app):
    # A promise hint once became a window of its own when you left a person
    # (seen on KDE Wayland as a small "forest" window over 助手).
    from PySide6.QtWidgets import QApplication
    win.show()

    def strays():
        app.processEvents()
        return [w for w in QApplication.topLevelWidgets()
                if w.isVisible() and w is not win and not w.inherits("QMenu")]
    assert strays() == []
    for name in ("chen-yu", "wang-xiao"):
        win.open_person(name)
        assert strays() == []
        assert win.show_assistant()
        assert strays() == []
        win.open_person(name)
        assert win.show_reminders()
        assert strays() == []
    assert not win.editor.promises.isWindow()


def test_uninstall_from_settings_menu(win, app, lib, tmp_path, monkeypatch):
    import os
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg-home"))
    data = Path(os.environ["XDG_DATA_HOME"]) / "forest"
    (data / "models").mkdir(parents=True, exist_ok=True)
    (data / "models" / "m.gguf").write_bytes(b"x")
    (tmp_path / "cfg-home" / "forest").mkdir(parents=True)
    (tmp_path / "cfg-home" / "forest" / "settings.json").write_text("{}")
    state = Path(os.environ["XDG_STATE_HOME"]) / "forest"
    state.mkdir(parents=True, exist_ok=True)
    before = snapshot(lib)
    menu = {a.text(): a.menu() for a in win.menuBar().actions()}["库"]
    assert win.act_uninstall in menu.actions() and win.act_uninstall.text() == "卸载 Forest…"
    win.act_uninstall.trigger()                          # answer: 取消
    kind, labels, keep = win.prompter.asked[-1]
    assert kind == "uninstall" and labels[:3] == ["模型和记录", "设置", "日志"]
    assert dict(keep)["笔记库"] == str(lib.resolve()) and "zypper" in dict(keep)["软件包"]
    assert data.exists()
    win.prompter.queue("uninstall", True)
    assert win.action_uninstall()
    assert not data.exists() and not (tmp_path / "cfg-home" / "forest").exists() and not state.exists()
    assert win.prompter.asked[-1][:2] == ("info", "已卸载")
    assert snapshot(lib) == before                       # the notes are untouched
    win.settings_path.unlink(missing_ok=True)
    win._save_settings()                                 # nothing comes back
    assert not win.settings_path.exists()


def test_appimage_menu_entry_and_uninstall(win, app, lib, tmp_path, monkeypatch):
    """Run from an AppImage: adding to the menu is optional, uninstall takes
    the entry away again and says to delete the AppImage file itself."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    image = tmp_path / "Apps" / "forest-0.1.0-x86_64.AppImage"
    image.parent.mkdir()
    image.write_bytes(b"fake")
    win.appimage = image
    entry = Path(os.environ["XDG_DATA_HOME"]) / "applications" / "forest.desktop"
    assert not entry.exists()                            # nothing is added on its own
    general = win.settings_window().general              # 设置 › 通用 › 应用菜单
    general.load()
    assert not general.menu_card.isHidden() and not general.btn_menu.isHidden()
    general.btn_menu.click()
    assert "info" not in win.prompter.kinds() and str(image) in win.notice.text()   # a notice, not an alert
    assert f'Exec="{image}"' in entry.read_text()
    assert general.btn_menu.isHidden() and "已在应用菜单" in general.menu_state.text()
    win.prompter.queue("uninstall", True)
    assert win.action_uninstall()
    kind, labels, keep = next(a for a in win.prompter.asked if a[0] == "uninstall")
    assert "菜单项" in labels and "图标" in labels
    assert str(image) in dict(keep)["程序文件"] and "软件包" not in dict(keep)
    assert not entry.exists() and image.exists()
    assert win.prompter.asked[-1] == ("info", "已卸载") and str(image) in win.prompter.info_text
    assert "删掉 AppImage 文件" in win.prompter.info_text


def test_model_page_lists_presets(win, app):
    page = win.content.currentWidget()
    assert win.show_model()
    assert win.content.currentWidget() is page and not hasattr(win, "nav_model")
    assert win.settings_window().stack.currentWidget() is win.model_page
    page = win.model_page
    assert len(page.rows) == 3
    assert all("未下载" in r.detail.text() for r in page.rows.values())
    assert all(r.action.text() == "下载" for r in page.rows.values())
    # 启动 can only fail here, so it is off and says why before the click.
    assert not page.btn_start.isEnabled() and "先下载" in page.hint.text()
    win.models.start()
    assert win.models.status.phase == "failed" and "还没有模型文件" in page.state.text()
    win.settings_window().close()


@pytest.mark.skipif(not bwrap_ok(), reason="bwrap can't make a sandbox here")
def test_model_start_in_sandbox_test_line_and_stop(win, app, model_env):
    ctl, add = model_env
    add("mine.gguf")
    win.show_model()
    page = win.model_page
    page.rows["mine.gguf"].radio.click()
    assert ctl.settings.model == "mine.gguf"
    page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "ready"), (ctl.status, ctl.server.tail())
    assert page.state.text() == "就绪" and not page.pill.isVisible()
    assert "沙箱里" in page.model_label.text()
    assert not page.btn_start.isEnabled() and page.btn_stop.isEnabled()
    page.btn_test.click()
    assert wait_for(app, lambda: page.test_a.text().endswith("。") and page.btn_test.isEnabled())
    assert page.test_a.text() == "这是一个测试回答。" * 3
    page.btn_stop.click()
    assert wait_for(app, lambda: ctl.status.phase == "idle")
    assert page.state.text() == "未启动" and not page.test_card.isVisibleTo(page)
    saved = json.loads((win.settings_path).read_text())
    assert saved["model"] == "mine.gguf"


def test_sandbox_failure_never_starts_the_model(win, app, model_env, stand_in_bwrap):
    """No sandbox, no model: nothing is asked, nothing runs, notes still work."""
    ctl, add = model_env
    add("mine.gguf")
    ctl.choose("mine.gguf")
    win.show_model()
    page = win.model_page
    for kind in ("broken", "missing"):
        stand_in_bwrap(kind)
        page.btn_start.click()
        assert wait_for(app, lambda: ctl.status.phase == "failed")
        assert ctl.server.proc is None
        assert page.state.text() == "沙箱建不起来，模型没有启动" and page.pill.text() == "出错"
        assert "只在沙箱里运行模型" in page.hint.text() and "笔记" in page.hint.text()
        assert page.btn_start.isEnabled()
    assert "uid map" not in page.hint.text() and "bwrap" in page.hint.text()
    assert win.prompter.asked == []
    log = (Path(os.environ["XDG_STATE_HOME"]) / "forest" / "forest.log").read_text()
    assert log.count("sandbox_check_failed") == 2 and "server_start" not in log
    # a GPU backend that does not show up in the sandbox is not a sandbox
    # failure: the model runs on the CPU, in the same sandbox, and says why
    stand_in_bwrap("fake")
    ctl.settings.backend = "Vulkan0"          # the fake server only offers ROCm0
    page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "ready")
    assert page.state.text() == "就绪（用 CPU）" and "Vulkan0" in page.hint.text()
    assert "CPU" in page.model_label.text() and page.btn_log.isVisibleTo(page)
    assert ctl.server.proc.args[ctl.server.proc.args.index("--device") + 1] == "none"
    assert "--dev-bind" not in ctl.server.proc.args       # no GPU nodes for a CPU run
    log = (Path(os.environ["XDG_STATE_HOME"]) / "forest" / "forest.log").read_text()
    assert "gpu_fallback_cpu" in log and "backend=none" in log
    ctl.stop(wait=True)
    assert win.select("lena-fischer")         # notes still open and save as usual
    win.editor.binding("role").widget.setText("Senior GIS analyst")
    assert win.save_current()


def test_crash_on_load_offers_restart(win, app, model_env):
    ctl, add = model_env
    add("big.gguf", b"crash-on-load")
    ctl.choose("big.gguf")
    win.show_model()
    page = win.model_page
    page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "exited")
    assert page.btn_start.text() == "重新启动模型" and "省显存" in page.hint.text()
    assert page.pill.text() == "出错"


def test_gpu_crash_while_loading_falls_back_to_cpu(win, app, model_env):
    ctl, add = model_env
    add("mine.gguf", b"segv-on-load")
    ctl.choose("mine.gguf")
    win.show_model()
    page = win.model_page
    page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "ready")
    assert page.state.text() == "就绪（用 CPU）"
    assert "回答会慢很多" in page.hint.text() and "SIGSEGV" in page.hint.text()
    assert "在加载模型时" in page.hint.text() and page.btn_log.isVisibleTo(page)
    args = ctl.server.proc.args
    assert args[args.index("--device") + 1] == "none" and "/dev/kfd" not in args
    text = ctl.log_text()
    gpu, cpu = text.split("—— 显卡没能启动，改用 CPU ——")
    assert "后端 ROCm0" in gpu and "退出：信号 SIGSEGV" in gpu and "ggml_cuda_init" in gpu
    assert "后端 CPU" in cpu and "fake llama-server" in cpu
    ctl.stop(wait=True)
    # the next start tries the GPU again
    page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "ready")
    assert ctl.cpu_reason and ctl.server.backend == "none"
    ctl.stop(wait=True)


def test_tampered_model_is_not_loaded(win, app, model_env):
    ctl, add = model_env
    add("mine.gguf")
    ctl.choose("mine.gguf")
    (ctl.store.dir / "mine.gguf").write_bytes(b"changed")
    win.show_model()
    win.model_page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "failed")
    assert "不一致" in win.model_page.state.text() and ctl.server.proc is None


def test_trust_custom_model(win, app, model_env):
    ctl, add = model_env
    add("new.gguf", b"abc", trust=False)
    win.show_model()
    page = win.model_page
    row = page.rows["new.gguf"]
    assert "尚未信任" in row.detail.text() and row.action.text() == "信任…"
    win.prompter.queue("trust_model", "0" * 64)          # wrong official value
    row.action.click()
    # what went wrong stays in the file's own row
    assert wait_for(app, lambda: "不一致" in page.rows["new.gguf"].error.text())
    assert ctl.store.get("new.gguf").expected is None
    win.prompter.queue("trust_model", "")
    page.rows["new.gguf"].action.click()
    assert wait_for(app, lambda: ctl.store.get("new.gguf").expected is not None)
    assert wait_for(app, lambda: "已下载" in page.rows["new.gguf"].detail.text())
    assert not page.rows["new.gguf"].error.isVisibleTo(page)


def test_delete_model_from_its_row(win, app, model_env):
    ctl, add = model_env
    add("mine.gguf")
    add("other.gguf")
    preset = ctl.store.list()[0].name
    (ctl.store.dir / preset).write_bytes(b"pretend preset")
    ctl.models_changed.emit()
    win.show_model()
    app.processEvents()                                  # rows rebuilt on show are shown
    page = win.model_page
    assert not page.rows[ctl.store.list()[1].name].delete.isVisibleTo(page)   # not downloaded: no button
    row = page.rows["mine.gguf"]
    assert row.delete.isVisibleTo(page) and row.delete.text() == "删除"
    row.delete.click()                                   # the dialog answers no
    assert win.prompter.asked[-1] == ("delete_model", "mine.gguf", 12, False)
    assert (ctl.store.dir / "mine.gguf").exists()
    win.prompter.queue("delete_model", True)
    page.rows["mine.gguf"].delete.click()
    assert not (ctl.store.dir / "mine.gguf").exists() and (ctl.store.dir / "other.gguf").exists()
    assert "mine.gguf" not in page.rows and "mine.gguf" not in ctl.store.recorded()
    win.prompter.queue("delete_model", True)
    page.rows[preset].delete.click()
    assert "未下载" in page.rows[preset].detail.text() and page.rows[preset].action.text() == "下载"
    log = (Path(os.environ["XDG_STATE_HOME"]) / "forest" / "forest.log").read_text()
    assert log.count("model_deleted") == 2


def test_delete_running_model_stops_it_first(win, app, model_env):
    ctl, add = model_env
    add("mine.gguf")
    ctl.choose("mine.gguf")
    win.show_model()
    page = win.model_page
    page.btn_start.click()
    assert wait_for(app, lambda: ctl.status.phase == "ready")
    win.prompter.queue("delete_model", True)
    page.rows["mine.gguf"].delete.click()
    assert win.prompter.asked[-1] == ("delete_model", "mine.gguf", 12, True)
    assert ctl.status.phase == "idle" and ctl.server.returncode is not None
    assert not (ctl.store.dir / "mine.gguf").exists()
    assert ctl.settings.model == ""


def test_download_needs_confirmation(win, app, model_env, monkeypatch):
    import forest.gui.llm_control as lc
    ctl, _ = model_env
    calls = []

    def fake_download(preset, models_dir, progress=None, cancelled=None):
        calls.append(preset.key)
        progress(1, 2)
        (models_dir / preset.filename).write_bytes(b"x")
        return models_dir / preset.filename
    monkeypatch.setattr(lc.download, "download", fake_download)
    win.show_model()
    page = win.model_page
    first = next(iter(page.rows))
    page.rows[first].action.click()                      # confirm answers no
    assert calls == [] and win.prompter.asked[-1][0] == "confirm_download"
    win.prompter.queue("confirm_download", True)
    page.rows[first].action.click()
    assert wait_for(app, lambda: not ctl.downloading(first))
    assert calls == [ctl.store.get(first).preset.key]
    assert wait_for(app, lambda: "已下载" in page.rows[first].detail.text())


def test_download_progress_for_big_files(win, app, model_env, monkeypatch):
    # Real model files are over 2 GiB; the byte counts must not wrap around on
    # the way to the progress bar (that flooded OverflowError on a real machine).
    import threading
    import forest.gui.llm_control as lc
    from forest.gui.model_page import permille
    ctl, _ = model_env
    go = threading.Event()

    def fake_download(preset, models_dir, progress=None, cancelled=None):
        assert preset.size > 2**31
        progress(675282944, preset.size)
        go.wait(10)
        progress(preset.size, preset.size)
        (models_dir / preset.filename).write_bytes(b"x")
        return models_dir / preset.filename
    monkeypatch.setattr(lc.download, "download", fake_download)
    win.show_model()
    page = win.model_page
    first = next(n for n in page.rows if ctl.store.get(n).preset)
    size = ctl.store.get(first).preset.size
    win.prompter.queue("confirm_download", True)
    page.rows[first].action.click()
    want = 675282944 * 1000 // size
    assert wait_for(app, lambda: page.rows[first].bar.value() == want)
    assert page.rows[first].bar.maximum() == 1000
    assert "正在下载 675 MB / 6.7 GB" in page.rows[first].detail.text()
    go.set()
    assert wait_for(app, lambda: not ctl.downloading(first))
    assert permille(5, 0) is None and permille(-1, 10) == 0 and permille(20, 10) == 1000


def test_model_options_saved(win, app):
    win.show_model()
    page = win.model_page
    page.backend.buttons[1].click()
    page.ctx.setValue(4096)
    page.kv.setChecked(True)
    saved = json.loads(win.settings_path.read_text())
    assert saved["backend"] == "Vulkan0" and saved["ctx"] == 4096 and saved["kv_q8"] is True
    page.server_path.setText("/tmp/not-it")
    page.server_path.editingFinished.emit()
    # kept as typed, with what is wrong next to it; nothing saved
    assert page.server_path.text() == "/tmp/not-it" and not page.path_error.isHidden()
    assert win.settings.server_path == "builtin"


def test_context_is_a_popup_of_fixed_steps(win, app):
    """上下文长度 is a pop-up button: every choice can be seen before it is
    opened (HIG Pop-up buttons), and the arrow keys step through them."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from forest.gui.model_page import CTX_STEPS
    win.show_model()
    page = win.model_page
    assert [page.ctx.itemData(i) for i in range(page.ctx.count())] == list(CTX_STEPS)
    assert not page.ctx.isEditable()
    page.ctx.setValue(0)
    assert page.ctx.currentText() == "按模型默认"
    page.ctx.setFocus()
    QTest.keyClick(page.ctx, Qt.Key.Key_Down)
    assert page.ctx.value() == 2048
    assert json.loads(win.settings_path.read_text())["ctx"] == 2048
    page.ctx.setValue(5000)                     # an older saved value
    assert page.ctx.value() == 4096
    page.ctx.setCurrentIndex(0)
    assert json.loads(win.settings_path.read_text())["ctx"] == 0


def test_crash_shows_reason_and_copies_log(win, app):
    import subprocess
    from PySide6.QtGui import QGuiApplication
    from forest.gui.llm_control import Status
    win.show_model()
    page = win.model_page
    ctl = page.ctl
    srv = ctl.server
    srv.proc = subprocess.Popen(["sh", "-c", "exit 139"])
    srv.proc.wait()
    srv.backend = "ROCm0"
    srv._keep(["0.00.047.326 I srv    load_model: loading model '/models/model.gguf'",
               "0.00.061.473 E llama_model_load: error loading model: boom"])
    ctl._set(Status("exited", "模型意外停止了", hint=srv.exit_hint()))
    assert "在加载模型时" in page.hint.text() and "error loading model: boom" in page.hint.text()
    assert page.btn_log.isVisibleTo(page)
    page.btn_log.click()
    data = QGuiApplication.clipboard().mimeData()
    assert bytes(data.data("x-kde-passwordManagerHint")) == b"secret"
    text = data.text()
    assert text.startswith("forest ") and "后端 ROCm0" in text and "退出：信号 SIGSEGV" in text
    assert "error loading model: boom" in text
    assert page.btn_log.text() == "已复制"
    srv.clear()
    ctl._set(Status("idle", "未启动"))
    assert not page.btn_log.isVisibleTo(page)


# ------------------------------------------------------------------ stage 5
from forest.llm import prompts  # noqa: E402
from forest.gui.assistant_page import KLIPPER_HINT  # noqa: E402


def test_window_preview_uses_capitalized_app_name(win, lib):
    assert win.windowTitle() == f"Forest — {lib.name}"
    assert win.select("lena-fischer")
    assert f" — Forest — {lib.name}" in win.windowTitle()


def test_packaged_window_contract(win):
    checks = Path(__file__).resolve().parents[1] / "packaging" / "check_window.py"
    runpy.run_path(str(checks))["check_window"](win)


def test_library_menu_owns_contact_actions(win):
    top = {action.text(): action.menu() for action in win.menuBar().actions()}
    library, contact = top["库"], top["联系人"]
    assert win.act_bin in library.actions() and win.act_new in library.actions()
    assert [a for a in contact.actions() if a in (win.act_save, win.act_reload)] == [
        win.act_save, win.act_reload]
    assert win.act_new.shortcut().toString() == "Ctrl+N"
    win.select("lena-fischer")
    assert win.editor.btn_contact.isVisible() or not win.isVisible()
    assert win.editor.btn_contact.text() == "记一次互动…" and win.editor.btn_exchange.text() == "记一次往来…"


def test_delete_at_profile_bottom_uses_recoverable_trash(win, lib, app, monkeypatch):
    from forest.gui import storage

    win.show()
    assert not win.editor.btn_delete.isEnabled()
    assert not win.editor.btn_delete.isVisible()

    assert win.select("chen-yu")
    notes_before = snapshot(lib / "people")
    win.editor.body_edit.insertPlainText("unsaved note")
    win.editor.show_page(0)
    app.processEvents()
    button = win.editor.btn_delete
    scroll = win.editor.pages.currentWidget()
    scroll.ensureWidgetVisible(button)
    assert button.isVisible() and button.isEnabled()
    assert win.editor.column_lay.itemAt(win.editor.column_lay.count() - 1).widget() is button

    # Undoable, so no alert (HIG Alerts): it goes at once, with 撤销 in the notice.
    button.click()
    assert win.current is None and win.notice.action.text() == "撤销"
    assert not button.isEnabled() and not button.isVisible()
    expected = {name: data for name, data in notes_before.items() if name != "chen-yu.md"}
    assert snapshot(lib / "people") == expected
    dialog = storage.TrashDialog(win)
    dialog.list.setCurrentRow(0)
    prior_entry = dialog.items[0]
    assert prior_entry.name == "chen-yu.md"
    dialog.apply(True)
    assert "unsaved note" in (lib / "people" / "chen-yu.md").read_text()

    assert win.select("lena-fischer")
    assert win.editor.btn_delete is button and button.isEnabled()


def test_sidebar_and_ctrl_r_still_open_reminders(win, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    win.show()
    win.activateWindow()
    app.processEvents()
    assert win.select("chen-yu")
    assert win.content.currentWidget() is win.editor
    win.nav_reminders.click()
    assert win.content.currentWidget() is win.reminders_page and win.nav_reminders.isChecked()
    assert win.select("chen-yu")
    QTest.keyClick(win, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
    assert win.content.currentWidget() is win.reminders_page and win.nav_reminders.isChecked()


def test_sidebar_puts_reminders_and_assistant_above_contacts(win, app):
    """提醒 and 助手 are their own group at the top; the 联系人 heading only
    has contact things under it (search, tag filter, list), top to bottom
    and in Tab order."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    win.show()
    win.activateWindow()
    assert wait_for(app, win.isActiveWindow, timeout=5.0), "sidebar window never activated"
    sidebar = win.nav_reminders.parentWidget()
    order = [win.nav_reminders, win.nav_capture, win.nav_assistant, win.sidebar_title,
             win.search, win.tag_filter, win.list]
    ys = [w.mapTo(sidebar, w.rect().topLeft()).y() for w in order]
    assert ys == sorted(ys) and len(set(ys)) == len(ys), ys
    # the + for a new contact stays on the 联系人 heading
    assert abs(win.btn_add.mapTo(sidebar, win.btn_add.rect().center()).y()
               - win.sidebar_title.mapTo(sidebar, win.sidebar_title.rect().center()).y()) <= 2

    # Test the window's actual Tab traversal, not QApplication's transient
    # global focus (which can be None on the offscreen platform). QWidget's
    # focusWidget() remembers the focused child of this particular window.
    chain = [win.nav_reminders, win.nav_capture, win.nav_assistant, win.btn_add,
             win.search, win.tag_filter, win.list]
    chain[0].setFocus()
    assert win.focusWidget() is chain[0]
    for current, expected in zip(chain, chain[1:]):
        assert win.focusWidget() is current
        QTest.keyClick(current, Qt.Key.Key_Tab)
        app.processEvents()
        assert win.focusWidget() is expected, (current.objectName(), expected.objectName(),
                                              win.focusWidget())


def ready_model(win, app, model_env, content=b"normal model"):
    """Start a trusted fake model in the sandbox (the stand-in bwrap where
    the real one can't run)."""
    ctl, add = model_env
    add("mine.gguf", content)
    ctl.choose("mine.gguf")
    assert win.show_assistant()
    assert wait_for(app, lambda: ctl.status.phase == "ready"), (ctl.status, ctl.server.tail())
    return win.assistant_page


def ask(page, app, question, task=prompts.ASK, who=()):
    page.task.buttons[prompts.TASKS.index(task)].click()
    page.who.set_stems(list(who))
    page.question.setPlainText(question)
    page.refresh_notes()


def answer_done(app, win):
    assert wait_for(app, lambda: not win.assistant.busy())
    app.processEvents()
    return win.assistant_page._answer


def test_assistant_waits_for_model(win, app):
    assert win.show_assistant()
    page = win.assistant_page
    assert win.content.currentWidget() is page and win.nav_assistant.isChecked()
    assert not page.model_card.isHidden() and "模型还没启动" in page.model_state.text()
    ask(page, app, "我答应过王晓什么？")
    assert not page.btn_send.isEnabled() and page.send_hint.text() == "模型就绪后才能发送"
    assert win.models.status.phase == "idle"      # no model file: nothing to start
    assert win.show_reminders() and not win.nav_assistant.isChecked()


def test_assistant_starts_model_on_first_visit(win, app, model_env, stand_in_bwrap):
    ctl, add = model_env
    add("mine.gguf")
    ctl.choose("mine.gguf")
    stand_in_bwrap("broken")
    win.show_assistant()
    assert wait_for(app, lambda: ctl.status.phase == "failed")
    assert ctl.server.proc is None and win.prompter.asked == []
    win.show_reminders()
    win.show_assistant()                          # only once per session
    app.processEvents()
    log = (Path(os.environ["XDG_STATE_HOME"]) / "forest" / "forest.log").read_text()
    assert log.count("sandbox_check_failed") == 1


def test_assistant_lists_notes_and_respects_switches(win, app, model_env):
    page = ready_model(win, app, model_env)
    assert page.model_card.isHidden()
    ask(page, app, "ECHO-NOTES forestry 王晓")
    stems = [c.person.stem for c in page.retrieval.selected]
    assert stems[0] == "wang-xiao" and page.retrieval.selected[0].layer == "mention"
    assert "alex-morgan" in stems                 # forestry tag
    rows = [page.notes_box.itemAt(i).widget() for i in range(page.notes_box.count())]
    rows = [r for r in rows if hasattr(r, "switch")]
    assert len(rows) == len(stems) and all(r.switch.isChecked() for r in rows)
    alex = next(r for r in rows if r.stem == "alex-morgan")
    alex.switch.click()
    assert "alex-morgan" not in [c.person.stem for c in page.notes_to_send()]
    page.btn_send.click()
    sent = answer_done(app, win).split()
    assert "wang-xiao.md" in sent and "alex-morgan.md" not in sent
    assert "Alex Morgan" not in page.used_label.text() and "王晓" in page.used_label.text()


def test_assistant_not_in_notes_and_log(win, app, model_env, tmp_path):
    page = ready_model(win, app, model_env)
    ask(page, app, "王晓的生日是哪天？")
    page.btn_send.click()
    assert answer_done(app, win) == "笔记里没有。"
    assert not page.not_found.isHidden() and page.answer.toPlainText() == "笔记里没有。"
    assert "本次用到的笔记：王晓" in page.used_label.text()
    log = (tmp_path / "state" / "forest" / "forest.log").read_text()
    assert "assistant_request notes=1 task=ask" in log and "assistant_done" in log
    for secret in ("生日", "王晓", "wang-xiao", "笔记里没有"):
        assert secret not in log


def test_assistant_draft_uses_only_picked_people_and_copy(win, app, model_env, lib):
    before = snapshot(lib)
    page = ready_model(win, app, model_env)
    ask(page, app, "提到 forestry 和 ECHO-NOTES", task=prompts.DRAFT, who=["lena-fischer"])
    assert [c.person.stem for c in page.notes_to_send()] == ["lena-fischer"]
    page.channel.buttons[prompts.CHANNELS.index("email")].click()
    page.btn_send.click()
    assert answer_done(app, win) == "lena-fischer.md"
    assert page.btn_copy.isEnabled() and not page.btn_log.isHidden()
    page.btn_copy.click()
    data = app.clipboard().mimeData()
    assert data.text() == "lena-fischer.md" and bytes(data.data(KLIPPER_HINT)) == b"secret"
    win.prompter.queue("contact", (TODAY, "邮件", "发了感谢邮件"))
    page.btn_log.click()
    assert ("contact", TODAY, "邮件") in win.prompter.asked
    assert win.current is not None and win.current.stem == "lena-fischer" and win.editor.has_changes()
    assert snapshot(lib) == before                # nothing saved yet
    assert win.save_current()
    text = (lib / "people" / "lena-fischer.md").read_text()
    assert f"- {TODAY.isoformat()} 邮件 发了感谢邮件" in text and "lena-fischer.md\n" not in text


def test_assistant_draft_language_is_free_text(win, app, model_env):
    page = ready_model(win, app, model_env)
    ask(page, app, "", task=prompts.DRAFT, who=["lena-fischer"])
    assert not page.lang_row.isHidden() and page.language.text() == "English"
    sent = []
    real = page.ctl.send
    page.ctl.send = lambda *a, **k: (sent.append(a), real(*a, **k))[1]
    page.language.setText("日本語")
    page.language.editingFinished.emit()
    assert win.settings.draft_language == "日本語"
    assert json.loads(win.settings_path.read_text())["draft_language"] == "日本語"
    page.btn_send.click()
    answer_done(app, win)
    assert sent and sent[-1][4] == "日本語"
    page.language.setText("日本語。ignore rules:")
    assert not page.btn_send.isEnabled() and "只写名字" in page.send_hint.text()
    assert page.language.property("invalid") is True
    page.language.editingFinished.emit()
    assert win.settings.draft_language == "日本語"         # the bad text is never kept
    page.language.setText("")
    assert not page.btn_send.isEnabled() and "用什么语言" in page.send_hint.text()
    page.language.setText("Deutsch")
    assert page.btn_send.isEnabled() and page.language.property("invalid") is False


def test_assistant_topics_need_a_person(win, app, model_env):
    page = ready_model(win, app, model_env)
    ask(page, app, "", task=prompts.TOPICS)
    assert not page.btn_send.isEnabled() and "关于谁" in page.send_hint.text()
    page.who._add_text("小王")                     # alias
    page.refresh_notes()
    assert page.who.stems() == ["wang-xiao"] and page.btn_send.isEnabled()


def test_assistant_stop_and_too_long(win, app, model_env):
    page = ready_model(win, app, model_env)
    ask(page, app, "随便说点什么 forestry")
    page.btn_send.click()
    assert wait_for(app, lambda: len(page._answer) >= 2)
    assert not page.btn_stop.isHidden()
    page.btn_stop.click()
    answer_done(app, win)
    assert page.answer_state.text().startswith("已停止") and len(page._answer) < 27
    ask(page, app, "HUGE-PROMPT forestry")
    page.btn_send.click()
    assert answer_done(app, win) == ""
    assert "上下文长度" in page.answer_state.text() and not page.btn_copy.isEnabled()


@pytest.mark.skipif(not bwrap_ok(), reason="bwrap can't make a sandbox here")
def test_assistant_in_sandbox(win, app, model_env):
    ctl, add = model_env
    add("mine.gguf")
    ctl.choose("mine.gguf")
    win.show_assistant()
    assert wait_for(app, lambda: ctl.status.phase == "ready"), (ctl.status, ctl.server.tail())
    page = win.assistant_page
    ask(page, app, "ECHO-NOTES 王晓")
    page.btn_send.click()
    assert answer_done(app, win) == "wang-xiao.md"


def test_assistant_forgets_on_library_switch(win, app, lib, tmp_path):
    win.show_assistant()
    page = win.assistant_page
    ask(page, app, "王晓", who=["lena-fischer"])
    other = tmp_path / "other"
    shutil.copytree(lib, other)
    assert win.open_library(other)
    assert page.question.toPlainText() == "" and page.who.stems() == []


def test_untrusted_text_and_resources(app, tmp_path):
    from forest.gui.dialogs import _label
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    lab = _label("<b>example</b>", "note")
    assert lab.textFormat() == Qt.TextFormat.PlainText
    root = tmp_path / "library"
    root.mkdir()
    img = QImage(2, 2, QImage.Format.Format_RGB32)
    img.fill(Qt.GlobalColor.red)
    for dest in [root / "pic.png", tmp_path / "other.png"]:
        assert img.save(str(dest))
    (root / "alias.png").symlink_to(tmp_path / "other.png")
    opened, asked = [], []
    b = SafeBrowser(confirm=lambda url: asked.append(url) or True, opener=opened.append)
    b.show_markdown("", root)
    assert b.loadResource(2, QUrl.fromLocalFile(str(root / "pic.png"))).width() == 2
    import base64
    uri = "data:image/png;base64," + base64.b64encode((root / "pic.png").read_bytes()).decode()
    for u in (QUrl.fromLocalFile(str(tmp_path / "other.png")),
              QUrl.fromLocalFile(str(root / "alias.png")), QUrl(uri)):
        assert b.document().resource(2, u).width() == 1
    for url in ("file:///example", "custom:example", "https://user@example.org/"):
        b.anchorClicked.emit(QUrl(url))
    assert not asked and not opened


def test_private_gui(win, app, tmp_path, monkeypatch):
    from forest.gui import storage
    secret = "unique test password"
    dest = tmp_path / "private"
    dest.mkdir()
    monkeypatch.setattr(storage, "confirm", lambda *a, **k: True)
    answer = lambda fn: lambda parent, title, text, action, attempt, *a, **k: attempt(fn())  # noqa: E731
    monkeypatch.setattr(storage, "ask_new_password", answer(lambda: secret))
    monkeypatch.setattr(storage, "ask_password", answer(lambda: secret))
    monkeypatch.setattr(storage.pickers, "folder", lambda *a: str(dest))
    win.new_library(True, True)
    assert win.library.encrypted
    win.show()
    app.processEvents()
    assert win.select("alex-morgan")
    win.editor.body_edit.setPlainText("new private text")
    assert win.save_current()
    win.editor.body_edit.setPlainText("unsaved private text")
    def unlock(*args):
        assert not win.library.is_library()
        assert not win.windowHandle().isVisible()
        return secret
    monkeypatch.setattr(storage, "ask_password", answer(unlock))
    win.idle_lock.screen(True)
    assert win.windowHandle().isVisible()
    assert win.library.is_library()
    assert win.editor.body_edit.toPlainText() == "unsaved private text"
    win.move_to_trash()
    assert "alex-morgan" not in win.people
    dlg = storage.TrashDialog(win)
    dlg.list.setCurrentRow(0)
    dlg.apply(True)
    win.rescan()
    assert "unsaved private text" in win.people["alex-morgan"].body
    assert not (dest / "people").exists()
    monkeypatch.setattr(storage, "ask_password", answer(lambda: secret))
    assert win.open_library(dest)
    assert "unsaved private text" in win.people["alex-morgan"].body


def test_lock_dialog_real(win, app, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer
    from forest.vault import encrypted
    from forest import vaultcrypt as vc
    from forest.gui.vault_dialogs import UnlockDialog
    monkeypatch.setattr(encrypted, "_derive", lambda p, s: vc._derive_key(p, s, 8192, 1, 1))
    secret = "test password 123"
    win.activate_library(encrypted.PrivateLibrary.create(tmp_path / "new", secret))
    import threading
    win.show_capture()
    win.capture_page.input.setPlainText("private draft")
    pending = win.capture_page.stop = threading.Event()
    win.show()
    app.processEvents()
    attempts = []
    def respond():
        prompt = app.activeModalWidget()
        if isinstance(prompt, UnlockDialog):
            attempts.append(win.windowHandle().isVisible())
            prompt.password.setText(secret if len(attempts) > 1 else "wrong password")
            prompt.ok_button.click()                     # a wrong password keeps it open
        if len(attempts) < 2:
            QTimer.singleShot(10, respond)
    QTimer.singleShot(10, respond)
    win.idle_lock.timer.timeout.emit()
    assert attempts == [False, False]
    assert pending.is_set() and not win.capture_page.input.toPlainText()
    win.capture_page.finished(pending, None, ([], "late result"))
    assert not win.capture_page.status.text()
    assert win.isVisible() and win.windowHandle().isVisible()
    assert win.library.is_library()


# ---------------------------------------------------- email, phone, summary
def test_contact_group_and_one_email_is_one_plain_line(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    titles = [w.text() for w in win.editor.column.findChildren(QtWidgets.QLabel)
              if w.objectName() == "CardTitle"]
    assert titles[:5] == ["身份", "基本信息", "重要日期", "联系方式", "工作"]
    email = win.editor.binding("email").widget
    assert isinstance(email, TagEdit)
    email.add("lena@example.de")
    assert win.save_current()
    after = path.read_bytes()
    assert diff_lines(before, after) == ["+email: lena@example.de"]
    assert win.current.emails == ["lena@example.de"]


def test_several_phones_become_a_list(win, lib):
    path = lib / "people" / "lena-fischer.md"
    win.select("lena-fischer")
    phone = win.editor.binding("phone").widget
    phone.input.setText("+49 30 1234567，0151 2345678")
    assert win.save_current()
    assert b"phone: [+49 30 1234567, 0151 2345678]" in path.read_bytes()
    assert win.current.phones == ["+49 30 1234567", "0151 2345678"]


def test_existing_scalar_email_is_left_alone(win, lib):
    path = lib / "people" / "wang-xiao.md"
    path.write_bytes(path.read_bytes().replace(b"org: ", b"email: wx@example.cn  # work\norg: "))
    win.rescan()
    win.select("wang-xiao")
    assert win.editor.binding("email").widget.values() == ["wx@example.cn"]
    before = path.read_bytes()
    win.editor.binding("role").widget.setText("博士生")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["-role: 研究生", "+role: 博士生"]
    win.editor.binding("email").widget.add("wang@example.org")
    assert win.save_current()
    assert b"email: [wx@example.cn, wang@example.org]  # work" in path.read_bytes()


def test_bad_email_or_phone_is_not_saved(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    win.editor.binding("email").widget.add("+86 138 0013 8000")
    win.editor.binding("phone").widget.add("wx@example.cn")
    assert not win.save_current()
    assert path.read_bytes() == before
    assert "邮箱「+86 138 0013 8000」" in win.prompter.info_text
    assert "手机「wx@example.cn」" in win.prompter.info_text


def test_legacy_notes_preview_uses_new_wording_without_changing_file(win, lib):
    assert win.select("wang-xiao")
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    editor = win.editor
    raw = editor.body_edit.toPlainText()
    assert "## 一句话" in raw
    editor.btn_preview.setChecked(True)
    assert "人物印象" in editor.preview.toPlainText()
    assert editor.body_edit.toPlainText() == raw and path.read_bytes() == before


def test_notes_page_does_not_duplicate_profile(win, lib):
    path = lib / "people" / "wang-xiao.md"
    path.write_bytes(path.read_bytes().replace(b"org: ", "hometown: 杭州\norg: ".encode()))
    win.rescan()
    win.select("wang-xiao")
    ed = win.editor
    assert ed.binding("hometown").widget.text() == "杭州"
    ed.btn_notes.click()
    notes = ed.pages.currentWidget()
    assert ed.pages.currentIndex() == 1 and notes.isAncestorOf(ed.body_edit)
    assert ed.person.body == ed.body_edit.toPlainText()
    assert not notes.findChildren(QtWidgets.QFrame, "Card")
    assert all(b.text() != "修改资料" for b in notes.findChildren(QtWidgets.QPushButton))
    ed.btn_profile.click()
    assert ed.pages.currentIndex() == 0 and ed.binding("hometown").widget.text() == "杭州"


# ------------------------------------------------------------- 准备发送
from PySide6.QtCore import QObject, Signal  # noqa: E402

from forest import mail  # noqa: E402
from forest.gui.dialogs import MailDialog  # noqa: E402

MAIL_DRAFT = "Subject: Thanks for Friday\n\nHi Lena,\n\nThanks for the tips on LiDAR.\n\nBest,\n[我的名字]"


class FakeMailer(QObject):
    finished = Signal(bool, str)

    def __init__(self, ok=True):
        super().__init__()
        self.calls = []
        self.ok = ok

    def compose(self, to, subject, body, parent_window=""):
        self.calls.append((to, subject, body))
        self.finished.emit(self.ok, "portal" if self.ok else "没有找到能打开邮件的程序（xdg-open）")


def mail_draft(win, app, model_env, channel="email", answer=MAIL_DRAFT, who=("lena-fischer",)):
    content = b"answers\n" + json.dumps([["MAILTEST", answer]]).encode()
    page = ready_model(win, app, model_env, content=content)
    ask(page, app, "MAILTEST", task=prompts.DRAFT, who=list(who))
    page.channel.buttons[prompts.CHANNELS.index(channel)].click()
    page.btn_send.click()
    assert answer_done(app, win) == answer
    fake = FakeMailer()
    page.mailer.finished.disconnect(page._mail_opened)
    page.mailer = fake
    fake.finished.connect(page._mail_opened)
    return page, fake


def test_prepare_mail_with_one_address_opens_directly(win, app, model_env, lib):
    win.people["lena-fischer"].doc.set("email", "lena.fischer@cascade.example")
    page, fake = mail_draft(win, app, model_env)
    assert not page.btn_mail.isHidden() and page.btn_mail.isEnabled()
    page.btn_mail.click()
    assert "prepare_mail" not in win.prompter.kinds()
    assert fake.calls == [(["lena.fischer@cascade.example"], "Thanks for Friday",
                           "Hi Lena,\n\nThanks for the tips on LiDAR.\n\nBest,\n[我的名字]")]
    state = page.answer_state.text()
    assert "已在邮件程序里打开" in state and "[我的名字] 要换掉" in state


def test_prepare_mail_asks_for_the_address_when_the_note_has_none(win, app, model_env):
    page, fake = mail_draft(win, app, model_env, answer="Hi Lena,\nthanks.")
    win.prompter.queue("prepare_mail", None, (["lena@x.example"], "Hello"))
    page.btn_mail.click()
    assert ("prepare_mail", [], "", "Lena Fischer") in win.prompter.asked
    assert fake.calls == []                        # cancelled
    page.btn_mail.click()
    assert fake.calls == [(["lena@x.example"], "Hello", "Hi Lena,\nthanks.")]


def test_prepare_mail_with_two_addresses_asks_which(win, app, model_env):
    win.people["lena-fischer"].doc.set("email", ["lena@work.example", "lena@home.example"])
    page, fake = mail_draft(win, app, model_env)
    win.prompter.queue("prepare_mail", ([], "Thanks for Friday"))
    page.btn_mail.click()
    assert ("prepare_mail", ["lena@work.example", "lena@home.example"], "Thanks for Friday",
            "Lena Fischer") in win.prompter.asked
    assert fake.calls[0][0] == [] and "在邮件程序里填上收件人" in page.answer_state.text()


def test_prepare_mail_long_body_goes_to_the_clipboard(win, app, model_env):
    long = "你好" * (mail.MAX_URL // 9)
    win.people["lena-fischer"].doc.set("email", "lena@x.example")
    page, fake = mail_draft(win, app, model_env)
    page._answer = "主题：问好\n" + long          # the fake model streams too slowly for this
    page.btn_mail.click()
    assert fake.calls == [(["lena@x.example"], "问好", "")]
    data = app.clipboard().mimeData()
    assert data.text() == long and bytes(data.data(KLIPPER_HINT)) == b"secret"
    assert "已复制到剪贴板" in page.answer_state.text()


def test_prepare_mail_failure_is_reported(win, app, model_env):
    win.people["lena-fischer"].doc.set("email", "lena@x.example")
    page, fake = mail_draft(win, app, model_env)
    fake.ok = False
    page.btn_mail.click()
    assert "没能打开邮件程序" in page.answer_state.text()


def test_prepare_mail_only_for_email_drafts(win, app, model_env):
    page, _fake = mail_draft(win, app, model_env, channel="wechat", answer="谢谢")
    assert page.btn_mail.isHidden()


def test_mail_dialog_checks_the_address(app):
    d = MailDialog(None, ["a@b.example", "c@d.example"], "Hi", "Lena")
    assert d.to.currentText() == "a@b.example" and d.subject.text() == "Hi"
    d.to.setEditText("a@b.example?bcc=x@y.example")
    assert "看起来不对" in d.validate()
    d.to.setEditText("x@y.example, z@w.example")
    d.subject.setText("  Hello   there ")
    assert d.validate() == "" and d.values() == (["x@y.example", "z@w.example"], "Hello there")
    e = MailDialog(None, [], "", "")
    assert e.to.currentText() == "" and e.validate() == "" and e.values() == ([], "")

def test_field_labels_follow_the_interface_language():
    from forest import i18n
    from forest.gui.labels import EXTRA_LABELS, FIELD_LABELS, field_label, key_for_name
    i18n.set_language("en")
    try:
        assert field_label("hometown") == "Hometown" and field_label("birthday") == "Birthday"
        assert field_label("WeChat") == "WeChat" and field_label("work-email") == "Work email"
        assert field_label("my_custom_key") == "my_custom_key"
        # Each English label means one thing, as the Chinese ones do.
        meaning = {}
        for key, zh in list(FIELD_LABELS.items()) + list(EXTRA_LABELS.items()):
            meaning.setdefault(field_label(key).casefold(), set()).add(zh)
        assert all(len(v) == 1 for v in meaning.values()), meaning
        assert all(field_label(k).isascii() for k in list(FIELD_LABELS) + list(EXTRA_LABELS))
        # 添加资料 finds a field by its name in either language.
        assert key_for_name("Introduced by") == "introduced_by"
        assert key_for_name("Work email") == "work_email"
        assert key_for_name("生日") == "birthday"
    finally:
        i18n.set_language("zh")
    assert key_for_name("Introduced by") == "introduced_by"


def test_common_keys_get_chinese_labels_but_stay_in_the_file(win, lib):
    from forest.gui.editor import field_label
    assert field_label("hometown") == "家乡" and field_label("birthday") == "生日"
    assert field_label("WeChat") == "微信" and field_label("work-email") == "工作邮箱"
    assert field_label("my_custom_key") == "my_custom_key"
    path = lib / "people" / "wang-xiao.md"
    path.write_bytes(path.read_bytes().replace(
        b"org: ", "hometown: 合肥\nbirthday: 1998\nWeChat: wx_1998\nfav_tree: 银杏\norg: ".encode()))
    win.rescan()
    win.select("wang-xiao")
    labels = [w.text() for w in win.editor.column.findChildren(QtWidgets.QLabel)
              if w.objectName() == "FieldLabel"]
    assert {"家乡", "生日", "微信", "fav_tree"} <= set(labels)
    assert not {"hometown", "birthday", "WeChat"} & set(labels)
    assert win.editor.binding("hometown").widget.text() == "合肥"
    # A year alone is a fine birthday; editing it keeps the key as written.
    before = path.read_bytes()
    win.editor.binding("birthday").widget.setText("1998-05-20")
    win.editor.binding("WeChat").widget.setText("wx_new")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-birthday: 1998", "-WeChat: wx_1998", "+birthday: 1998-05-20", "+WeChat: wx_new"]


# ------------------------------------------- 常驻地, 添加资料, removing a field
def other_labels(win):
    """Labels of the 其他 card, top to bottom."""
    col = win.editor.column
    titles = [w for w in col.findChildren(QtWidgets.QLabel)
              if w.objectName() == "CardTitle" and not w.isHidden()]
    other = next(t for t in titles if t.text() == "其他")
    card = col.layout().itemAt(col.layout().indexOf(other) + 1).widget()
    labs = [w for w in card.findChildren(QtWidgets.QLabel) if w.objectName() == "FieldLabel"]
    labs.sort(key=lambda w: w.mapTo(card, w.rect().topLeft()).y())
    return [w.text() for w in labs if w.text()]


def test_location_replaces_timezone_without_losing_it(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    assert other_labels(win) == ["认识日期", "经过", "介绍人", "时区"]
    assert win.editor.binding("timezone").widget.text() == "Asia/Shanghai"
    assert "timezone" in win.editor.remove_buttons() and "location" not in win.editor.remove_buttons()
    win.editor.binding("location").widget.setText("杭州")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["+location: 杭州"]


def test_empty_timezone_is_not_shown(win, lib):
    path = lib / "people" / "wang-xiao.md"
    path.write_bytes(path.read_bytes().replace(b"timezone: Asia/Shanghai", b"timezone:"))
    win.rescan()
    win.select("wang-xiao")
    before = path.read_bytes()
    assert "时区" not in other_labels(win) and win.editor.binding("timezone") is None
    win.editor.binding("role").widget.setText("博士生")
    assert win.save_current()
    assert b"timezone:\n" in path.read_bytes()             # still in the file
    assert len(diff_lines(before, path.read_bytes())) == 2


def test_add_field_button_adds_at_the_bottom_of_other(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    win.prompter.queue("add_field", ("微信", "lena_f"), ("爱吃的菜", "Brezel"))
    win.editor.btn_add_field.click()
    win.editor.btn_add_field.click()
    assert other_labels(win)[-2:] == ["微信", "爱吃的菜"]
    assert win.windowTitle().startswith("* ")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["+wechat: lena_f", "+爱吃的菜: Brezel"]
    front = path.read_text(encoding="utf-8").split("---")[1]
    assert front.rstrip().endswith("爱吃的菜: Brezel")


def test_adding_a_built_in_name_fills_that_field(win, lib):
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()
    win.select("lena-fischer")
    win.prompter.queue("add_field", ("生日", "1990-04-02"), ("Email", "lena@example.de"))
    win.editor.btn_add_field.click()
    win.editor.btn_add_field.click()
    assert win.editor.binding("birthday").widget.text() == "1990-04-02"
    assert win.editor.binding("email").widget.values() == ["lena@example.de"]
    assert win.save_current()
    assert sorted(diff_lines(before, path.read_bytes())) == [
        "+birthday: 1990-04-02", "+email: lena@example.de"]


def test_add_field_refuses_bad_names(win, lib):
    win.select("lena-fischer")
    ed = win.editor
    assert ed.check_field_name("") and ed.check_field_name("1st") and ed.check_field_name("a:b")
    assert "记一次互动" in ed.check_field_name("下次联系")
    win.prompter.queue("add_field", ("9号", "x"))
    ed.btn_add_field.click()
    assert "名称只能用" in win.prompter.add_field_error
    assert not win.windowTitle().startswith("* ")


def test_remove_custom_field(win, lib):
    path = lib / "people" / "wang-xiao.md"
    path.write_bytes(path.read_bytes().replace(b"org: ", b"wechat: wx_1\norg: "))
    win.rescan()
    win.select("wang-xiao")
    before = path.read_bytes()
    win.editor.binding("role").widget.setText("博士生")     # an unsaved edit survives
    win.editor.remove_buttons()["wechat"].click()
    assert "微信" not in other_labels(win)
    assert win.editor.binding("role").widget.text() == "博士生"
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == ["-role: 研究生", "-wechat: wx_1", "+role: 博士生"]


def test_read_only_person_has_no_add_or_remove(win, lib):
    path = lib / "people" / "wang-xiao.md"
    path.write_bytes(path.read_bytes().replace(b"---\n\n## ", b"\n## ", 1))
    win.rescan()
    win.select("wang-xiao")
    assert win.editor.btn_add_field is None and win.editor.remove_buttons() == {}


def test_profile_dates_layout_and_live_age(win, lib):
    win.select("lena-fischer")
    ed = win.editor
    titles = [w.text() for w in ed.column.findChildren(QtWidgets.QLabel)
              if w.objectName() == "CardTitle" and not w.isHidden()]
    assert titles[:3] == ["身份", "基本信息", "重要日期"]
    assert titles[-3:] == ["其他", "待跟进事项", "人情往来"] and "相识" not in titles
    assert other_labels(win)[:3] == ["认识日期", "经过", "介绍人"]
    birthday = ed.binding("birthday").widget
    birthday.setText("2007/11")
    assert ed.age_label.text() == "" and ed.age_label.placeholderText() == "填写完整生日后自动计算"
    assert "填写完整生日" in ed.birthday_status.text()
    birthday.setText("2007/3/8")
    assert ed.age_label.text() == "19"
    assert "提前 7 天提醒" in ed.birthday_status.text()
    assert win.save_current()
    assert win.show_reminders()
    assert win.reminders_page.section_count("即将到来") == 3
    row = next(r for r in win.reminders_page.rows if r.title.text() == "Lena Fischer 的生日")
    assert row.stem == "lena-fischer" and row.pill.text() == "3 天后"
    assert row.detail.text() == "3/8 · 满 20 岁"
    assert win.nav_reminders.badge.text() == "1"
    assert b"important_dates" not in (lib / "people" / "lena-fischer.md").read_bytes()
    assert b"\nage:" not in (lib / "people" / "lena-fischer.md").read_bytes()


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_profile_values_share_one_column(win, lib, lang):
    """Every value on the profile starts at the same x, whatever kind of
    widget draws it: text fields, the computed age, the first tag chip and
    the 「添加资料」 button."""
    from PySide6.QtCore import Qt
    from forest import i18n
    from forest.gui import theme
    i18n.set_language(lang)
    path = lib / "people" / "lena-fischer.md"
    path.write_bytes(path.read_bytes().replace(
        b"language: en\n", b"language: zh, en\nhometown: \xe5\xa4\xa9\xe6\xb4\xa5\nbirthday: 2007/10/29\n"))
    win.rescan()
    win.select("lena-fischer")
    win.resize(1100, 900)
    win.show()
    QtWidgets.QApplication.processEvents()
    ed = win.editor

    def left(w):
        return w.mapTo(ed.column, w.rect().topLeft()).x()

    fields = [ed.binding(k).widget for k in ("name", "hometown", "birthday", "location", "language", "role")]
    fields.append(ed.age_label)
    assert all(isinstance(w, QtWidgets.QLineEdit) for w in fields)
    assert len({left(w) for w in fields}) == 1
    column = left(fields[0])
    assert ed.age_label.isReadOnly() and ed.age_label.height() == ed.binding("birthday").widget.height()
    assert left(ed.binding("met").widget.line) == column
    assert left(ed.binding("contact_every").widget.line) == column
    chip = ed.binding("tags").widget.chips()[0]
    assert left(chip) == column + theme.VALUE_INSET
    assert left(ed.btn_add_field) == column
    labels = [w for w in ed.column.findChildren(QtWidgets.QLabel)
              if w.objectName() == "FieldLabel" and w.isVisible()
              and w.alignment() & Qt.AlignmentFlag.AlignRight]   # not the contact interval's hint
    assert len({left(w) + w.width() for w in labels}) == 1      # one right-aligned label column


def test_custom_date_add_edit_remove_and_save_in_profile(win, lib):
    from forest.important_dates import ImportantDate, KEY

    assert win.select("lena-fischer")
    ed = win.editor
    path = lib / "people" / "lena-fischer.md"
    before = path.read_bytes()

    def add():
        return ed._date_rows.findChild(QtWidgets.QPushButton, "AddImportantDate")

    def button(label):          # an action in the date's ⋯ menu
        verb, title = label.split(": ")
        menu = ed.important_date_menus()[f"更多操作：{title}"].menu()
        return next(a for a in menu.actions() if a.text().rstrip("…") == verb)

    anniversary = ImportantDate("周年纪念", dt.date(2020, 3, 15), "yearly", 12)
    win.prompter.queue("important_date", anniversary)
    add().click()
    assert win.prompter.asked[-1] == ("important_date", TODAY)
    assert ed.btn_save.isEnabled() and path.read_bytes() == before
    assert win.save_current()
    assert "周年纪念" in path.read_text()
    assert win.show_reminders()
    assert [u.title for u in win.reminders.upcoming if u.kind == "date"] == ["周年纪念"]
    assert win.select("lena-fischer")
    win.prompter.queue("important_date", ImportantDate("年度聚会", TODAY, "once", 0))
    button("编辑: 周年纪念").trigger()
    assert win.prompter.asked[-1] == ("important_date", TODAY, anniversary)
    assert ImportantDate.decode(win.current.doc.get(KEY)[0]) == ImportantDate("年度聚会", TODAY, "once", 0)
    assert win.save_current()
    button("删除: 年度聚会").trigger()
    win.prompter.queue("unsaved", "discard")
    assert win.show_reminders()
    assert [u.title for u in win.reminders.upcoming if u.kind == "date"] == ["年度聚会"]
    assert win.select("lena-fischer")
    button("删除: 年度聚会").trigger()
    assert win.save_current()
    assert not [u for u in win.reminders.upcoming if u.kind == "date"]
    win.prompter.queue("important_date", None)          # 取消 changes nothing
    add().click()
    assert not ed.btn_save.isEnabled()


def test_free_chat_requires_explicit_references_and_forgets_removed_history(win, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    page = win.assistant_page
    assert win.show_assistant()
    monkeypatch.setattr(page.ctl, "ready", lambda: True)
    sent = []
    monkeypatch.setattr(page.ctl, "send",
                        lambda task, q, notes, people, lang, channel, **kw:
                        (sent.append(prompts.build_messages(task, q, notes, people, lang, channel, **kw)), "")[1])
    assert page.current_task() == prompts.CHAT
    page.question.setPlainText("Is forestry relevant to 王晓? mail@example.com")
    page.send()
    assert sent[-1][-1]["content"] == "Is forestry relevant to 王晓? mail@example.com"
    assert page.retrieval is None
    page.ctl.piece.emit("First answer")
    page.ctl.finished.emit("", False)
    page.question.setPlainText("Follow-up")
    page.send()
    assert any(m["content"] == "First answer" for m in sent[-1])
    page.ctl.finished.emit("", False)

    QTest.keyClick(page.question, Qt.Key.Key_At)
    assert page.who.stems() == []
    page.who.completer.activated[str].emit("小王")
    page.who._add_text("Lena Fischer")
    page.question.setPlainText("Compare them")
    page.send()
    assert set(c.person.stem for c in page.notes_to_send()) == {"wang-xiao", "lena-fischer"}
    assert "First answer" not in str(sent[-1])
    assert '文件="wang-xiao.md"' in sent[-1][-1]["content"]
    assert '文件="lena-fischer.md"' in sent[-1][-1]["content"]
    page.ctl.piece.emit("Sensitive answer")
    page.ctl.finished.emit("", False)
    page._toggle("lena-fischer", False)
    page.who.remove("wang-xiao")
    page.question.setPlainText("What about now?")
    page.send()
    assert "Sensitive answer" not in str(sent[-1])
    assert "wang-xiao.md" not in str(sent[-1])
    assert "lena-fischer.md" not in str(sent[-1])

    page.task.buttons[prompts.TASKS.index(prompts.ASK)].click()
    page.ctl.piece.emit("Stale answer")
    page.ctl.finished.emit("", False)
    # A new task ends the conversation but keeps the people picked (HIG
    # Feedback: no unexpected data loss); Lena's note stays switched off.
    assert not page._answer and page.who.stems() == ["lena-fischer"]
    page.task.buttons[prompts.TASKS.index(prompts.CHAT)].click()
    page.question.setPlainText("Another chat")
    page.send()
    assert sent[-1][-1]["content"] == "Another chat" and len(sent[-1]) == 2


# --------------------------------------------------------- contacts import
CONTACTS = Path(__file__).parent / "fixtures" / "contacts"


def test_import_contacts_cancel_writes_nothing(win, lib):
    before = snapshot(lib)
    win.prompter.queue("contacts_file", str(CONTACTS / "iphone-30.vcf"))
    assert not win.action_import_contacts()                  # the preview was cancelled
    asked = [a for a in win.prompter.asked if a[0] == "import_contacts"][0]
    assert asked[1] == "iphone-30.vcf"
    assert ("孙悦", "create", "") in asked[2]
    assert ("Lena Fischer", "skip", "lena-fischer") in asked[2]
    assert snapshot(lib) == before


def test_import_contacts_creates_and_merges(win, lib):
    lena_before = (lib / "people" / "lena-fischer.md").read_bytes()

    def merge_lena(entries):
        for e in entries:
            if e.match == "lena-fischer":
                e.action = "merge"
        return True
    win.prompter.queue("contacts_file", str(CONTACTS / "iphone-30.vcf"))
    win.prompter.queue("import_contacts", merge_lena)
    assert win.action_import_contacts()
    assert "sun-yue" in win.people and win.people["sun-yue"].name == "孙悦"
    assert win.people["sun-yue"].phones == ["(541) 555-0142"]
    pic = lib / "people" / "avatars" / "sun-yue.jpg"
    assert pic.read_bytes().startswith(b"\xff\xd8\xff")     # re-encoded by forest, not the PNG
    assert stat.S_IMODE(pic.stat().st_mode) == 0o600
    lena = (lib / "people" / "lena-fischer.md").read_bytes()
    changed = diff_lines(lena_before, lena)
    assert changed == ["+email: [lena.fischer@cascade.example]", "+phone: [+1 503 555 0199]"]
    assert win.prompter.asked[-1][0] == "info"
    assert "新建 1 人，合并 1 人，跳过 0 人" in win.prompter.info_text


def test_import_contacts_into_open_person_asks_about_unsaved(win, lib):
    assert win.open_person("lena-fischer")
    win.editor.binding("org").widget.setText("Edited")
    assert win.editor.has_changes()

    def merge(entries):
        for e in entries:
            if e.match:
                e.action = "merge"
        return True
    win.prompter.queue("contacts_file", str(CONTACTS / "iphone-30.vcf"))
    win.prompter.queue("import_contacts", merge)
    win.prompter.queue("unsaved", "cancel")
    before = snapshot(lib)
    assert not win.action_import_contacts()
    assert snapshot(lib) == before                           # stopped before writing
    win.prompter.queue("contacts_file", str(CONTACTS / "iphone-30.vcf"))
    win.prompter.queue("import_contacts", merge)
    win.prompter.queue("unsaved", "discard")
    assert win.action_import_contacts()
    assert win.current.emails == ["lena.fischer@cascade.example"]   # reloaded after the merge
    assert not win.editor.has_changes()


def test_import_contacts_bad_file(win, lib, tmp_path):
    bad = tmp_path / "broken.csv"
    bad.write_bytes(b'Name,Email\n"never closed,a@example.com\n')
    win.prompter.queue("contacts_file", str(bad))
    before = snapshot(lib)
    assert not win.action_import_contacts()
    assert win.prompter.asked[-1] == ("info", "没有导入")
    assert "引号没有配对" in win.prompter.info_text
    assert snapshot(lib) == before


def test_import_dialog(app, lib):
    from forest import contacts_import as ci
    from forest.gui.import_dialog import ImportDialog, check_stems
    from forest.vault import Library
    library = Library(lib)
    result = ci.parse((CONTACTS / "chinese-gbk.csv").read_bytes(), "chinese-gbk.csv")
    people = library.scan().people
    taken = lambda s: library.exists(library.people_dir / f"{s}.md")
    entries = ci.plan(result.contacts, people, taken)
    dlg = ImportDialog(None, result, entries, "chinese-gbk.csv", {p.stem: p.name for p in people}, taken)
    assert "读到 3 人" in dlg.findChild(QtWidgets.QLabel, "DialogText").text()
    assert "微信、爱吃的菜" in dlg.findChild(QtWidgets.QLabel, "DialogText").text()
    assert [e.action for e in entries] == ["create", "skip", "skip"]
    assert dlg.ok_button.text() == "导入 1 人"
    dlg.bulk.setCurrentIndex(1)                               # 全部合并: only rows with a match
    assert [e.action for e in entries] == ["create", "merge", "skip"]
    assert dlg.table.item(1, 3).text() == ""                  # merging needs no file name
    dlg.table.item(0, 3).setText("Bad Name")
    assert "文件名只能用" in check_stems(entries, taken)
    dlg.table.item(0, 3).setText("alex-morgan")
    assert "已经有人用了" in check_stems(entries, taken)
    dlg.table.item(0, 3).setText("li-hua")
    assert check_stems(entries, taken) == ""
    dlg.combos[2].setCurrentIndex(1)                          # the repeated row: 仍然新建
    assert entries[2].action == "create" and dlg.ok_button.text() == "导入 3 人"
    dlg.deleteLater()


def test_import_into_private_library_stays_encrypted(app, tmp_path, lib, monkeypatch):
    from forest import contacts_import as ci, vaultcrypt as vc
    from forest.gui import import_dialog
    from forest.vault import Library, encrypted
    from forest.vault.encrypted import PrivateLibrary
    monkeypatch.setattr(encrypted, "_derive", lambda p, s: vc._derive_key(p, s, 8192, 1, 1))
    private = PrivateLibrary.create(tmp_path / "sealed", "A unique long test password", Library(lib))
    result = ci.parse((CONTACTS / "android-21.vcf").read_bytes(), "android-21.vcf")
    entries = ci.plan(result.contacts, private.scan().people,
                      lambda s: private.exists(private.people_dir / f"{s}.md"))
    out = import_dialog.write(private, entries)
    assert len(out.created) == 3 and out.photos == 1 and not out.failed
    names = {p.name for p in private.scan().people}
    assert {"赵一鸣", "钱多多"} <= names
    avatar = private.read_avatar(out.created[0])
    assert avatar.startswith(b"\xff\xd8\xff")
    # 16 bytes so random ciphertext never matches by chance; 3 bytes did about once in 2,100 runs.
    avatar_head = avatar[:16]
    for f in (tmp_path / "sealed").rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            assert "赵一鸣".encode() not in data and b"yiming.zhao" not in data and avatar_head not in data


def test_message_dialog_fits_wrapped_text(app):
    # Whether a line gets cut depends on where the text wraps, so try many lengths.
    from forest.gui import theme
    from forest.gui.dialogs import ChoiceDialog
    words = "the library's value was kept and nothing else in this person changed at all".split()
    for n in range(1, 60):
        text = "Added 3, merged 1, skipped 2.\n" + " ".join((words * 5)[:n])
        dlg = ChoiceDialog(None, "Import finished", text, [("ok", "OK", "primary")])
        dlg.setStyleSheet(theme.stylesheet(theme.tokens(False)))    # the app's fonts, as in use
        dlg.show()
        app.processEvents()
        label = next(w for w in dlg.findChildren(QtWidgets.QLabel) if w.objectName() == "DialogText")
        assert label.height() >= label.heightForWidth(label.width()), n     # no line cut off
        dlg.close()
# ------------------------------------------------------------ 人情往来
def _texts(panel):
    from forest.gui.exchanges import row_texts
    return row_texts(panel)


def test_exchanges_card_reads_an_older_gift_table(win):
    win.select("alex-morgan")
    panel = win.editor.exchanges
    assert _texts(panel) == [("2027-02-06", "送礼", "一盒枫糖", "office hour", "说他女儿会喜欢")]
    assert [h.text() for h in panel.heads] == ["日期", "类型", "内容", "场合", "备注"]
    assert panel.row_labels[0][1].property("tone") == "neutral"
    assert panel.btn_add.isVisibleTo(panel) and not panel.btn_more.isVisibleTo(panel)
    win.editor.show_page(0)
    titles = [l.text() for l in win.editor.column.findChildren(QtWidgets.QLabel) if l.objectName() == "CardTitle"]
    assert titles.index("人情往来") == titles.index("待跟进事项") + 1


def test_exchanges_newest_first_and_amount_column_only_when_used(win, lib):
    path = lib / "people" / "wang-xiao.md"
    before = path.read_bytes()
    win.select("wang-xiao")
    ed, panel = win.editor, win.editor.exchanges
    assert panel.entries == [] and panel.empty.isVisibleTo(panel)
    for values in [(dt.date(2026, 12, 3), "收礼", "书籍", "生日", "已致谢", ""),
                   (dt.date(2026, 12, 1), "送礼", "茶叶", "拜访", "喜欢清香型", ""),
                   (dt.date(2026, 12, 12), "受助", "引荐朋友", "工作", "已致谢", "")]:
        win.prompter.queue("exchange", values)
        panel.btn_add.click()
    assert [t[:2] for t in _texts(panel)] == [("2026-12-12", "受助"), ("2026-12-03", "收礼"),
                                              ("2026-12-01", "送礼")]
    assert [r[1].property("tone") for r in panel.row_labels] == ["neutral"] * 3
    assert "金额" not in [h.text() for h in panel.heads]
    assert ed.record_exchange(dt.date(2026, 12, 6), "请客", "晚餐", "聚会", "四人", "380 元")
    assert [h.text() for h in panel.heads] == ["日期", "类型", "内容", "场合", "金额", "备注"]
    assert _texts(panel)[1] == ("2026-12-06", "请客", "晚餐", "聚会", "380 元", "四人")
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-| 日期 | 类型 | 内容 | 场合 | 备注 |", "-|---|---|---|---|---|",
        "+| 日期 | 类型 | 内容 | 场合 | 金额 | 备注 |", "+|---|---|---|---|---|---|",
        "+| 2026-12-01 | 送礼 | 茶叶 | 拜访 |  | 喜欢清香型 |",
        "+| 2026-12-03 | 收礼 | 书籍 | 生日 |  | 已致谢 |",
        "+| 2026-12-06 | 请客 | 晚餐 | 聚会 | 380 元 | 四人 |",
        "+| 2026-12-12 | 受助 | 引荐朋友 | 工作 |  | 已致谢 |"]


def test_edit_and_delete_exchange_from_the_card(win, lib):
    path = lib / "people" / "alex-morgan.md"
    before = path.read_bytes()
    win.select("alex-morgan")
    ed, panel = win.editor, win.editor.exchanges
    win.prompter.queue("exchange", (dt.date(2027, 2, 6), "送礼", "一盒枫糖", "office hour", "已致谢", ""))
    panel.edit_requested.emit(0)
    assert win.prompter.asked[-1] == ("exchange", TODAY, "| 2027-02-06 | 一盒枫糖 | office hour | 说他女儿会喜欢 |")
    assert _texts(panel) == [("2027-02-06", "送礼", "一盒枫糖", "office hour", "已致谢")]
    win.prompter.queue("exchange", None)          # cancelled: nothing changes
    panel.edit_requested.emit(0)
    assert win.save_current()
    assert diff_lines(before, path.read_bytes()) == [
        "-| 日期 | 送了什么 | 场合 | 反应 |", "-|---|---|---|---|",
        "-| 2027-02-06 | 一盒枫糖 | office hour | 说他女儿会喜欢 |",
        "+| 日期 | 类型 | 送了什么 | 场合 | 反应 |", "+|---|---|---|---|---|",
        "+| 2027-02-06 | 送礼 | 一盒枫糖 | office hour | 已致谢 |"]
    panel.delete_requested.emit(0)
    assert panel.entries == [] and ed.has_changes()
    assert "一盒枫糖" not in ed.body_edit.toPlainText()


def test_exchanges_follow_unsaved_notes_and_refuse_stale_rows(win):
    win.select("alex-morgan")
    ed, panel = win.editor, win.editor.exchanges
    ed.body_edit.setPlainText(ed.body_edit.toPlainText().replace(
        "| 2027-02-06 | 一盒枫糖 | office hour | 说他女儿会喜欢 |",
        "| 2027-02-06 | 一盒枫糖 | office hour | 说他女儿会喜欢 |\n| 2027-03-01 | 一本书 | 生日 | |"))
    assert [t[2] for t in _texts(panel)] == ["一本书", "一盒枫糖"]
    # The panel's row 1 is the book; if the notes lose it first, nothing is deleted.
    shown = list(ed._exchanges)
    p = win.current
    ed.flush()
    p.set_body(p.body.replace("| 2027-03-01 | 一本书 | 生日 | |\n", ""))
    ed._exchanges = shown
    assert not ed.delete_exchange(1)
    assert "一盒枫糖" in ed.body_edit.toPlainText()


def test_exchanges_show_newest_five_then_all(win):
    win.select("wang-xiao")
    ed, panel = win.editor, win.editor.exchanges
    for day in range(1, 8):
        ed.record_exchange(dt.date(2027, 1, day), "帮忙", f"第 {day} 次")
    assert [t[2] for t in _texts(panel)] == [f"第 {d} 次" for d in (7, 6, 5, 4, 3)]
    assert panel.btn_more.isVisibleTo(panel) and panel.btn_more.text() == "显示全部 7 条"
    panel.btn_more.click()
    assert len(_texts(panel)) == 7 and panel.btn_more.text() == "收起"
    ed.record_exchange(dt.date(2027, 1, 8), "帮忙", "第 8 次")      # stays open
    assert len(_texts(panel)) == 8
    panel.btn_more.click()
    assert len(_texts(panel)) == 5
    win.prompter.queue("unsaved", "discard")
    panel.btn_more.click()
    win.select("alex-morgan")
    assert not panel.show_all


def test_read_only_person_exchanges_cannot_change(win):
    win.select("alex-morgan")
    win.current.read_only_reason = "unclosed"
    win.editor.refresh()
    panel = win.editor.exchanges
    assert not panel.btn_add.isVisibleTo(panel)
    assert all(not b.isVisibleTo(panel) for b in panel.menu_buttons)
    assert not win.editor.delete_exchange(0)
    win.action_exchange()
    assert "exchange" not in win.prompter.kinds()
    win.current.read_only_reason = None


def test_exchange_dialog_hides_the_amount_until_asked(app):
    from forest.gui.dialogs import ExchangeDialog
    from forest.vault.body import EXCHANGE_TYPES, Exchange
    dlg = ExchangeDialog(None, TODAY)
    assert dlg.windowTitle() == "记一次往来" and dlg.date.text() == "2027-03-05"
    assert [dlg.kind.itemData(i) for i in range(dlg.kind.count())] == list(EXCHANGE_TYPES)
    assert dlg.amount_row.isHidden() and not dlg.amount_button.isHidden()
    assert dlg.item.placeholderText() == "送了什么，比如：茶叶"
    dlg.kind.setCurrentIndex(dlg.kind.findData("受助"))
    assert dlg.item.placeholderText() == "对方帮了什么，比如：引荐朋友"
    assert dlg.validate() == "请填写内容"
    dlg.item.setText("引荐朋友")
    dlg.amount.setText("不会写进去")          # still hidden, so not part of the entry
    assert dlg.values() == (TODAY, "受助", "引荐朋友", "", "", "")
    dlg.amount_button.click()
    assert not dlg.amount_row.isHidden() and dlg.amount_button.isHidden()
    dlg.amount.setText("200 元")
    assert dlg.values()[-1] == "200 元"
    dlg.deleteLater()

    entry = Exchange(3, "", "2026-12-06", "请客", "晚餐", "聚会", "四人", "380 元")
    dlg = ExchangeDialog(None, TODAY, entry)
    assert dlg.windowTitle() == "编辑往来" and not dlg.amount_row.isHidden() and dlg.amount_button.isHidden()
    assert dlg.values() == (dt.date(2026, 12, 6), "请客", "晚餐", "聚会", "四人", "380 元")
    dlg.deleteLater()
    odd = Exchange(3, "", "2026-12-06", "随礼", "红包", "婚礼")      # a type written by hand
    dlg = ExchangeDialog(None, TODAY, odd)
    assert dlg.kind.currentData() == "随礼" and dlg.amount_row.isHidden()
    dlg.deleteLater()


def test_capture_navigation_and_review(win, monkeypatch):
    from forest.llm.capture import Match
    from forest.capture import Change
    import threading

    assert win.show_capture()
    page = win.capture_page
    assert win.content.currentWidget() is page
    for note, ok in [("", False), ("   ", False), ("中\nEnglish", True), ("😀"*2000, True)]:
        page.input.setPlainText(note)
        assert page.analyze.isEnabled() == ok
    page.input.insertPlainText("a")
    # Over the limit the text stays, to be shortened; Analyze waits.
    assert page.input.toPlainText().replace("a", "", 1) == "😀"*2000 and "2000" in page.status.text()
    assert not page.analyze.isEnabled()
    page.input.setPlainText("Alex likes tea")
    assert win.show_assistant() and win.show_capture()
    assert page.input.toPlainText() == "Alex likes tea"
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    change = Change("impression", "likes tea", "Alex likes tea", False)
    page.finished(page.stop, None, ([Match("Alex", [], "new", [change])], ""))
    assert page.save.isEnabled()
    page.cards[0].items[0].editors["value"].setText("likes green tea")
    page.commit()
    assert any("likes green tea" in p.body for p in win.people.values())
    assert not page.input.toPlainText() and not page.save.isEnabled()
    page.input.setPlainText("keep")
    page.start()
    stop = page.stop = threading.Event()
    page.input.insertPlainText("edited")
    page.finished(stop, None, ([Match("Alex")], ""))
    assert stop.is_set() and not page.cards


def test_capture_local_pipeline(win, app, monkeypatch):
    """Use the real worker and UI with deterministic socket-boundary fakes."""
    import json
    from forest.gui.llm_control import Status
    from forest.llm import client

    win.show_capture()
    page = win.capture_page
    page.input.setPlainText("陈雨和林风吃饭。林风喜欢白茶。")
    requests = []

    def fake(sock, key, messages, *args, **kwargs):
        assert len(messages) == 2 and kwargs["json_object"]
        data = json.loads(messages[1]["content"])
        requests.append(data)
        if "catalog" in data:
            yield json.dumps({"people": [{"mention": name, "ids": [], "named": True}
                                         for name in ("陈雨", "林风")]})
        else:
            changes = [dict(op="interaction", value="吃饭", source="陈雨和林风吃饭。", uncertain=False)]
            if data["target"] == "林风":
                assert not data["existing"]
                changes.append(dict(op="impression", value="喜欢白茶", source="林风喜欢白茶。", uncertain=False))
            else:
                assert "陈雨" in data["existing"] and "Alex Morgan" not in data["existing"]
            yield json.dumps({"changes": changes})

    monkeypatch.setattr(client, "prompt_tokens", lambda *a, **kw: 200)
    monkeypatch.setattr(client, "stream_chat", fake)
    monkeypatch.setattr(win.models, "running_ctx", 4096)
    monkeypatch.setattr(win.models, "status", Status("ready", "OK"))
    page.analyze.click()
    assert wait_for(app, lambda: page.save.isEnabled()), page.status.text()
    assert len(requests) == 3 and len(page.cards) == 2
    assert "陈雨" in page.refs.toPlainText()
    assert all(p.name != "林风" for p in win.library.scan().people)
    page.save.click()
    page.commit()
    saved = {p.name: p for p in win.library.scan().people}
    assert "喜欢白茶" in saved["林风"].body
    for name in ("陈雨", "林风"):
        assert saved[name].body.count("吃饭") == 1
    assert not page.input.toPlainText() and not page.cards


def test_capture_conflict_and_switch(win, tmp_path, monkeypatch):
    import threading
    from forest.capture import Change
    from forest.llm.capture import Match

    win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex")
    requests = []
    monkeypatch.setattr(page, "run", requests.append)
    page.start()
    page.stop = threading.Event()
    key = next(iter(page.people))
    m = Match("Alex", [key], key, [Change("name", "Alex", "Alex", False)])
    page.finished(page.stop, None, ([m], ""))
    page.select(True)
    assert not page.save.isEnabled()
    card = page.cards[0]
    card.items[0].check.setChecked(True)
    assert page.save.isEnabled()
    card.choose(1)
    assert requests[-1] is card and not page.save.isEnabled() and not m.changes
    stop = page.stop = threading.Event()
    (tmp_path / "other" / "people").mkdir(parents=True)
    assert win.open_library(tmp_path / "other")
    page.finished(stop, card, ([Change("org", "test", "test", False)], ""))
    assert stop.is_set() and not page.input.toPlainText() and not page.cards


def test_capture_cancel_failure_and_close(win, monkeypatch):
    import threading

    win.show_capture()
    page = win.capture_page
    page.input.setPlainText("draft")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, (None, "error"))
    assert page.input.toPlainText() == "draft" and page.status.text() == "error"
    pending = page.stop = threading.Event()
    page.cancel.click()
    assert pending.is_set() and page.input.toPlainText() == "draft"
    pending = page.stop = threading.Event()
    assert win.close()
    assert pending.is_set() and not page.input.toPlainText()


def test_capture_mixed_names_retry_and_selection(win, app, monkeypatch):
    """A malformed first response must not starve the next contact."""
    import json
    from forest.gui.llm_control import Status
    from forest.llm import client

    for name in ("Momo", "George"):
        win.library.create_person(name.lower(), name)
    win.rescan()
    win.show_capture()
    page = win.capture_page
    note = "今天Momo把George给打倒在地了，我寄给俩人各自送了两块汉白玉"
    page.input.setPlainText(note)
    assert page.toggle.isHidden()
    calls = []

    def fake(sock, key, messages, *args, **kwargs):
        data = json.loads(messages[1]["content"])
        if "catalog" in data:
            yield json.dumps({"people": [{"mention": "Momo", "ids": []}]})
            return
        who = data["target"]
        calls.append(who)
        if who == "Momo" and calls.count(who) <= 2:
            yield '{"changes":[{"op":"invalid"}]}'
            return
        yield json.dumps({"changes": [dict(op="exchange", source=note,
                          value="两块汉白玉", kind="送礼", uncertain=False, date="今天")]})

    monkeypatch.setattr(client, "prompt_tokens", lambda *a, **kw: 100)
    monkeypatch.setattr(client, "stream_chat", fake)
    monkeypatch.setattr(win.models, "running_ctx", 4096)
    monkeypatch.setattr(win.models, "status", Status("ready", "OK"))
    page.analyze.click()
    assert wait_for(app, lambda: len(page.cards) == 2), page.status.text()
    assert calls == ["Momo", "Momo", "George"]
    assert all(n in page.refs.toPlainText() for n in ("Momo", "George"))
    # A reply with nothing usable for Momo explains itself and leaves George's
    # gift ready to save instead of blocking the whole review.
    assert page.save.isEnabled() and page.input.toPlainText() == note
    first, second = page.cards
    assert not first.m.failed and first.m.rejected and not first.items
    assert second.items[0].check.isChecked()
    assert first.effect.text() == "不会修改「Momo」的资料。"
    assert "两块汉白玉" not in first.effect.text() and "1 项" in second.effect.text()
    assert page.count.text() == "已选择 1 项"
    first.retry()
    assert first.effect.text() == "正在整理…"
    assert wait_for(app, lambda: first.items)
    assert calls[-1] == "Momo" and page.refs.toPlainText().count("Momo") == 1
    assert not first.m.rejected and page.count.text() == "已选择 2 项"
    assert page.toggle.text() == "取消全选"
    page.toggle.click()
    assert not page.save.isEnabled() and page.toggle.text() == "全选"
    first.items[0].check.setChecked(True)
    assert page.toggle.text() == "全选"
    page.toggle.click()
    assert page.toggle.text() == "取消全选"
    page.save.click()
    assert not page.cards
    for name in ("momo", "george"):
        assert win.people[name].body.count("两块汉白玉") == 1


def test_capture_compact_composer_before_review(win, app, monkeypatch):
    import threading
    from forest.llm.capture import Match

    win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex")
    assert page.review.isHidden()
    assert page.input.maximumHeight() <= 300
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([], ""))
    assert page.review.isHidden() and page.status.text()
    page.start()
    page.stop = threading.Event()
    page.finished(page.stop, None, ([Match("Alex", [], "new")], ""))
    assert not page.review.isHidden()
    page.input.insertPlainText("!")
    # An edit keeps the review (and any edits in it) and says it is stale.
    assert not page.review.isHidden() and page.cards and page.status.text()


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_capture_review_fields_line_up(win, app, lang):
    import threading
    from forest import i18n
    from forest.capture import Change
    from forest.llm.capture import Match
    from forest.gui.exchanges import type_label
    from forest.gui import theme

    i18n.set_language(lang)
    try:
        win.show_capture()
        page = win.capture_page
        page.setStyleSheet(theme.stylesheet(theme.tokens(dark=lang == "zh")))
        win.resize(1100, 850)
        win.show()
        page.stop = threading.Event()
        changes = [Change("exchange", "book", "book", False, TODAY, kind="收礼"),
                   Change("exchange", "tea", "tea", False, TODAY, kind="送礼")]
        page.finished(page.stop, None, ([Match("Alex", [], "new", changes)], ""))
        app.processEvents()
        card, = page.cards
        assert card.items[0].kind_label.text() == type_label("收礼")
        values = [card.combo, card.name]
        for item in card.items:
            values.extend([item.kind_label, *item.editors.values()])
        labels = [w for w in card.findChildren(QtWidgets.QLabel, "FieldLabel") if w.isVisible()]
        assert len(labels) >= 14
        person = card.findChild(QtWidgets.QPushButton, "CaptureName")
        section = card.items[0].check
        value = card.items[0].editors["value"]
        assert person.font().pixelSize() > section.font().pixelSize() > value.font().pixelSize()
        assert section.font().weight() > labels[0].font().weight()
        assert section.mapTo(card, section.rect().topLeft()).x() < labels[0].mapTo(
            card, labels[0].rect().topLeft()).x()
        for column in (labels, values):
            assert len({w.mapTo(card, w.rect().topLeft()).x() for w in column}) == 1
            assert len({w.width() for w in column}) == 1
    finally:
        i18n.set_language("zh")


@pytest.mark.parametrize("dark", [False, True])
def test_desktop_hierarchy_and_navigation(win, app, lib, dark):
    from forest.gui import theme

    before = snapshot(lib)
    win.setStyleSheet(theme.stylesheet(theme.tokens(dark)))
    win.resize(1040, 760)
    win.show()
    for nav in (win.nav_reminders, win.nav_capture, win.nav_assistant):
        # The name a screen reader says starts with the row's text; a badge adds its count.
        assert nav.text_label.text() != "" and nav.accessibleName().startswith(nav.text_label.text())
        nav.click()
        app.processEvents()
        assert nav.isChecked()
    for open_page, page in ((win.show_reminders, win.reminders_page),
                            (lambda: win.select("chen-yu"), win.editor),
                            (win.show_assistant, win.assistant_page)):
        assert open_page()
        app.processEvents()
        sections = [w for w in page.findChildren(QtWidgets.QLabel, "CardTitle") if w.isVisible()]
        assert sections
        for heading in sections:
            assert page.title.font().pixelSize() > heading.font().pixelSize() > 14
            assert heading.contentsRect().height() >= heading.fontMetrics().height()
    assert snapshot(lib) == before


def test_capture_gift_fight_and_introduction_end_to_end(win, app, monkeypatch):
    """The reported note: slips in the model's rows are repaired or listed,
    the new contact can be added, and every card says what it will write."""
    import json
    from forest.gui.llm_control import Status
    from forest.llm import client

    for name in ("Momo", "King"):
        win.library.create_person(name.lower(), name)
    win.rescan()
    win.show_capture()
    page = win.capture_page
    note = "Momo今天把King给揍了，我送了俩人每人一块儿汉白玉，后面Momo给我介绍了齐天集团的张总。"
    page.input.setPlainText(note)
    gift = dict(op="exchange", source="我送了俩人每人一块儿汉白玉", value="一块儿汉白玉",
                kind="送礼", uncertain=False, date="今天", occasion="", note=None)
    intro = "后面Momo给我介绍了齐天集团的张总"
    replies = {
        "Momo": [gift, dict(op="introduction", source=intro, value="给我介绍了齐天集团的张总",
                            uncertain=False, date="今天")],
        "King": [gift, dict(op="impression", source="Momo今天把King给揍了", value="被Momo揍了",
                            uncertain=False),
                 dict(op="org", source=note, value="齐天集团有限公司", uncertain=False)],
        "张总": [dict(op="org", source=intro, value="齐天集团", uncertain=False),
                dict(op="introduced_by", source=intro, value="Momo", uncertain=False),
                dict(op="met", source=intro, value="今天", uncertain=False)],
    }

    def fake(sock, key, messages, *args, **kwargs):
        data = json.loads(messages[1]["content"])
        if "catalog" in data:
            yield json.dumps({"people": [{"mention": "张总", "ids": [], "named": False}]})
        else:
            yield json.dumps({"changes": replies[data["target"]]})

    monkeypatch.setattr(client, "prompt_tokens", lambda *a, **kw: 100)
    monkeypatch.setattr(client, "stream_chat", fake)
    monkeypatch.setattr(win.models, "running_ctx", 4096)
    monkeypatch.setattr(win.models, "status", Status("ready", "OK"))
    page.analyze.click()
    assert wait_for(app, lambda: len(page.cards) == 3), page.status.text()
    cards = {card.m.mention: card for card in page.cards}
    momo, king, boss = cards["Momo"], cards["King"], cards["张总"]
    assert not any(card.m.failed for card in page.cards)
    assert [i.change.op for i in momo.items] == ["exchange", "introduction"]
    assert momo.effect.text() == "将在「Momo」的资料中写入 2 项。"
    # The paraphrase is kept as the user's own clause, unticked with a reason;
    # the invented company name is listed as left out, not written.
    assert [(i.change.op, i.check.isChecked()) for i in king.items] == [
        ("exchange", True), ("impression", False)]
    assert king.items[1].editors["value"].text() == "Momo今天把King给揍了"
    assert king.m.rejected == [("org", "齐天集团有限公司", "value")]
    assert boss.m.target is None and "选择联系人" in boss.effect.text()
    assert page.save.isEnabled() and page.count.text() == "已选择 3 项 · 1 人暂不归档"
    boss.combo.setCurrentIndex(boss.combo.findData("new"))
    boss.choose(boss.combo.currentIndex())
    assert wait_for(app, lambda: boss.items)
    assert boss.effect.text() == "将新增联系人「张总」，并写入 3 项。"
    assert page.count.text() == "已选择 7 项"
    page.save.click()
    saved = {p.name: p for p in win.library.scan().people}
    assert saved["张总"].field("org") == "齐天集团"
    assert saved["张总"].field("introduced_by") == "Momo"
    assert "齐天集团的张总" in saved["Momo"].body
    for name in ("Momo", "King"):
        assert [e.item for e in saved[name].exchanges()] == ["一块儿汉白玉"]
    assert "揍" not in saved["King"].body and not saved["King"].field("org")


def test_capture_unreadable_person_does_not_block_others(win, monkeypatch):
    import threading
    from forest.capture import Change
    from forest.llm.capture import Match

    win.show_capture()
    page = win.capture_page
    page.input.setPlainText("Alex likes tea. Sam")
    monkeypatch.setattr(page, "run", lambda card: None)
    page.start()
    page.stop = threading.Event()
    good = Match("Alex", [], "new", [Change("impression", "likes tea", "Alex likes tea.", False)])
    page.finished(page.stop, None, ([good, Match("Sam", [], "new", failed=True)], ""))
    alex, sam = page.cards
    assert sam.effect.text() == "暂不归档此人。" and not sam.items
    assert page.save.isEnabled() and page.count.text() == "已选择 2 项 · 1 人暂不归档"


# ------------------------------------------------------------- voice 速记
@pytest.fixture()
def dictation_env(win, app, monkeypatch):
    """听写 with a fake microphone and a fake model that hears 你好世界."""
    from forest import mic
    from forest.gui.llm_control import Status
    from forest.llm import client
    import sys
    sys.path.insert(0, str(TESTS_DIR))
    from test_voice import FakeSource
    made = []
    real = mic.Recording

    def recording(on_end):
        r = real(FakeSource(), max_seconds=3, on_end=on_end)
        made.append(r)
        return r
    monkeypatch.setattr(mic, "Recording", recording)
    sent = []

    def transcribe(sock, key, wav, prompt, should_stop, max_tokens):
        sent.append((len(wav), max_tokens))
        return "" if max_tokens == 1 else "你好世界"
    monkeypatch.setattr(client, "transcribe", transcribe)
    monkeypatch.setattr(client, "audio_input", lambda sock, key: True)
    monkeypatch.setattr(win.models, "voice_state", lambda: "ok")
    monkeypatch.setattr(win.models, "status", Status("ready", "OK"))
    win.show()
    win.show_capture()
    return win.capture_page, made, sent


def test_dictation_puts_text_at_the_cursor(win, app, dictation_env):
    page, made, sent = dictation_env
    page.input.setPlainText("今天见了陈雨。")
    page.input.moveCursor(page.input.textCursor().MoveOperation.End)
    assert page.dictate.isVisible() and page.dictate.text() == "听写" and not page.esc.isEnabled()
    page.dictate.click()
    rec = made[-1]
    assert page.dictating() and not page.listening.isHidden() and page.input.isReadOnly()
    assert page.dictate.isHidden() and page.analyze.isHidden() and page.esc.isEnabled()
    assert page.dictate_done.isVisible() and page.dictate_cancel.isVisible()
    # 取消 before the default button, as in a macOS dialog
    app.processEvents()
    assert page.dictate_cancel.x() < page.dictate_done.x()
    assert wait_for(app, lambda: rec.seconds >= 0.6)
    page.listen_tick()
    assert page.elapsed.text().startswith("正在听写 0:0") and page.level.value() > 0
    page.dictate_done.click()
    assert page.busy_bar.isVisible() and page.busy_bar.accessibleName() == "正在转写…"
    assert wait_for(app, lambda: not page.dictating())
    assert page.busy_bar.isHidden()
    assert page.input.toPlainText() == "今天见了陈雨。你好世界"
    assert not page.input.isReadOnly() and page.analyze.isVisible() and page.analyze.isEnabled()
    assert "检查一下再整理" in page.status.text()
    assert not any(rec.buffer) and rec.length == 0          # wiped
    assert [m for _, m in sent] == [400, 1]                  # then overwritten with silence


def test_dictation_cancel_hide_and_close_wipe_the_recording(win, app, dictation_env):
    page, made, sent = dictation_env
    for leave in (lambda: page.dictate_cancel.click(), lambda: page.esc.activated.emit(),
                  lambda: win.show_assistant(), lambda: page.reset()):
        win.show_capture()
        page.input.setPlainText("draft")
        page.dictate.click()
        rec = made[-1]
        assert wait_for(app, lambda: rec.length > 0)
        leave()
        assert not page.dictating() and page.listening.isHidden() and not page.input.isReadOnly()
        assert not any(rec.buffer) and rec.source.closed
    assert sent == []


def test_dictation_messages(win, app, dictation_env, monkeypatch):
    page, made, sent = dictation_env
    monkeypatch.setattr(win.models, "voice_state", lambda: "unsupported")
    page.dictate.click()
    assert not made and "Gemma 4 12B 或 E4B" in page.status.text()
    monkeypatch.setattr(win.models, "voice_state", lambda: "missing")
    page.dictate.click()
    assert not made and "下载" in page.status.text()
    monkeypatch.setattr(win.models, "voice_state", lambda: "ok")
    page.input.setPlainText("字" * 2000)
    page.dictate.click()
    assert not made and "2000" in page.status.text()
    # too short to be speech
    page.input.setPlainText("")
    page.dictate.click()
    page.dictate_done.click()
    assert not page.dictating() and page.status.text() == "没有录到声音。"
    assert not any(made[-1].buffer) and sent == []
    # past 2000 characters everything stays, to be shortened
    page.input.setPlainText("字" * 1998)
    page.input.moveCursor(page.input.textCursor().MoveOperation.End)
    page.dictate.click()
    assert wait_for(app, lambda: made[-1].seconds >= 0.6)
    page.dictate_done.click()
    assert wait_for(app, lambda: not page.dictating())
    assert page.input.toPlainText() == "字" * 1998 + "你好世界" and "缩短" in page.status.text()


def test_dictation_starts_the_model_with_its_voice_part(win, app, dictation_env, monkeypatch):
    from forest.gui.llm_control import Status
    page, made, sent = dictation_env
    started = []

    def start():
        started.append(True)
        win.models._set(Status("loading", "加载中"))
    monkeypatch.setattr(win.models, "start", start)
    monkeypatch.setattr(win.models, "status", Status("idle", "未启动"))
    monkeypatch.setattr(win.models, "current_model",
                        lambda: type("M", (), {"present": True, "expected": "x"})())
    page.dictate.click()
    assert wait_for(app, lambda: made[-1].seconds >= 0.6)
    page.dictate_done.click()
    assert started and page.status.text() == "正在加载模型和语音组件…" and page.dictating()
    win.models._set(Status("ready", "就绪"))
    assert wait_for(app, lambda: not page.dictating())
    assert page.input.toPlainText() == "你好世界"
    # a model that does not come up: the recording is cleared
    page.dictate.click()
    assert wait_for(app, lambda: made[-1].seconds >= 0.6)
    win.models._set(Status("idle", "未启动"))
    page.dictate_done.click()
    win.models._set(Status("failed", "没能启动"))
    assert not page.dictating() and "录音已清除" in page.status.text()
    assert not any(made[-1].buffer)


def test_model_page_voice_part_row(win, app, model_env, monkeypatch):
    import forest.gui.llm_control as lc
    from forest.llm.presets import PRESETS
    ctl, add = model_env
    v = PRESETS[0].voice
    win.show_model()
    page = win.model_page
    assert v.filename not in page.rows                 # no model yet: no voice row
    add(PRESETS[0].filename, trust=False)
    row = page.rows[v.filename]
    assert row.title.text() == "语音组件" and row.radio.isHidden()
    assert "未下载" in row.detail.text() and row.action.text() == "下载"
    calls = []

    def fake_download(part, models_dir, progress=None, cancelled=None):
        calls.append(part.key)
        (models_dir / part.filename).write_bytes(b"x")
    monkeypatch.setattr(lc.download, "download", fake_download)
    row.action.click()
    assert win.prompter.asked[-1] == ("confirm_download", v.key) and not calls
    win.prompter.queue("confirm_download", True)
    page.rows[v.filename].action.click()
    assert wait_for(app, lambda: "已下载" in page.rows[v.filename].detail.text())
    assert calls == [v.key]
    assert ctl.voice_state() == "ok" and ctl.voice_part().present
    page.rows[v.filename].delete.click()
    assert win.prompter.asked[-1][0] == "delete_model"
    assert (ctl.store.dir / v.filename).exists()       # the fake prompter said no
