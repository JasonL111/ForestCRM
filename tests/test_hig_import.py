"""The contacts-import preview and write, against Apple's HIG (Progress
indicators, Lists and tables, Accessibility, Focus and selection, Writing).

All people are fictional; every write goes to a copy of the test library.
"""

from __future__ import annotations

from pathlib import Path

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QHeaderView, QProgressBar  # noqa: E402

from forest import contacts_import as ci, i18n  # noqa: E402
from forest.gui import import_dialog  # noqa: E402
from forest.gui.import_dialog import (  # noqa: E402
    COL_ACTION, COL_NAME, COL_NOTE, COL_STEM, ImportDialog, WriteProgressDialog,
)
from forest.vault import Library  # noqa: E402

CONTACTS = Path(__file__).parent / "fixtures" / "contacts"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _library(lib_dir):
    library = Library(lib_dir)
    return library, (lambda s: library.exists(library.people_dir / f"{s}.md"))


def _dialog(lib_dir, name="iphone-30.vcf"):
    library, taken = _library(lib_dir)
    people = library.scan().people
    result = ci.parse((CONTACTS / name).read_bytes(), name)
    entries = ci.plan(result.contacts, people, taken)
    dlg = ImportDialog(None, result, entries, name, {p.stem: p.name for p in people}, taken)
    return dlg, entries


def _many(n: int) -> bytes:
    cards = [f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Test Person {i:03d}\r\n"
             f"EMAIL:test{i:03d}@example.invalid\r\nEND:VCARD\r\n" for i in range(n)]
    return "".join(cards).encode()


def _plan_many(library, taken, n):
    result = ci.parse(_many(n), "many.vcf")
    return ci.plan(result.contacts, library.scan().people, taken)


# ------------------------------------------------------------------ preview

def test_rows_are_named_for_assistive_tech(app, lib_dir):
    dlg, entries = _dialog(lib_dir)
    assert dlg.table.accessibleName() == "要导入的联系人"
    assert dlg.bulk.accessibleName() == "库里已有的人"
    for e, combo in zip(entries, dlg.combos):
        assert combo.accessibleName() == f"{e.contact.name} 的导入方式"
    dlg.deleteLater()


def test_merge_label_is_short_and_combos_line_up(app, lib_dir):
    dlg, entries = _dialog(lib_dir)
    row = next(i for i, e in enumerate(entries) if e.match)
    labels = [dlg.combos[row].itemText(k) for k in range(dlg.combos[row].count())]
    assert labels == ["跳过", "合并", "仍然新建"]        # 说明 names the person, not the combo
    widths = {c.minimumWidth() for c in dlg.combos}
    assert len(widths) == 1
    h = dlg.table.horizontalHeader()
    assert h.sectionResizeMode(COL_ACTION) == QHeaderView.ResizeMode.Interactive
    assert dlg.table.columnWidth(COL_ACTION) >= widths.pop()
    assert dlg.table.textElideMode() == Qt.TextElideMode.ElideMiddle   # addresses, file names
    for col in (COL_NAME, COL_NOTE):                                     # names, sentences
        delegate = dlg.table.itemDelegateForColumn(col)
        option = QtWidgets.QStyleOptionViewItem()
        delegate.initStyleOption(option, dlg.table.model().index(0, col))
        assert option.textElideMode == Qt.TextElideMode.ElideRight
    dlg.deleteLater()


def test_explanation_column_keeps_room_in_a_narrow_window(app, lib_dir):
    dlg, _entries = _dialog(lib_dir)
    dlg.show()
    dlg.resize(dlg.minimumWidth(), 520)
    app.processEvents()
    t = dlg.table
    assert dlg.width() <= 720                               # fits over a 720 px window
    assert t.columnWidth(COL_NOTE) >= import_dialog.NOTE_MIN
    assert t.columnWidth(COL_NAME) < dlg.preferred_widths[COL_NAME]
    dlg.resize(1100, 600)
    app.processEvents()
    for col, width in dlg.preferred_widths.items():         # sized to content, within a cap
        assert t.columnWidth(col) == width <= import_dialog.COLUMN_WIDTHS[col]
    assert t.columnWidth(COL_NOTE) > import_dialog.NOTE_MIN  # the spare room goes to 说明
    t.setColumnWidth(COL_NAME, 260)                         # the person's own width stays
    dlg.resize(dlg.minimumWidth(), 520)
    app.processEvents()
    assert t.columnWidth(COL_NAME) == 260
    dlg.close()
    dlg.deleteLater()


def test_focus_on_a_row_combo_selects_its_row(app, lib_dir):
    dlg, _entries = _dialog(lib_dir)
    dlg.show()
    app.processEvents()
    last = len(dlg.combos) - 1
    assert last > 0
    dlg.combos[last].setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    assert [i.row() for i in dlg.table.selectionModel().selectedRows()] == [last]
    assert not dlg.table.tabKeyNavigation()                  # Tab leaves the table
    dlg.close()
    dlg.deleteLater()


def test_editable_file_names_say_so(app, lib_dir):
    dlg, entries = _dialog(lib_dir)
    new = next(i for i, e in enumerate(entries) if e.action == ci.CREATE)
    skip = next(i for i, e in enumerate(entries) if e.action == ci.SKIP)
    assert "F2" in dlg.table.item(new, COL_STEM).toolTip()
    assert dlg.table.item(new, COL_STEM).flags() & Qt.ItemFlag.ItemIsEditable
    assert dlg.table.item(skip, COL_STEM).toolTip() == ""
    assert not dlg.table.item(skip, COL_STEM).flags() & Qt.ItemFlag.ItemIsEditable
    dlg.deleteLater()


def test_file_name_error_shows_at_the_row_with_a_real_example(app, lib_dir):
    dlg, entries = _dialog(lib_dir)
    dlg.show()
    app.processEvents()
    rows = [i for i, e in enumerate(entries) if e.action == ci.CREATE]
    bad = rows[-1]
    dlg.table.item(bad, COL_STEM).setText("Bad Name")
    dlg.ok_button.click()
    app.processEvents()
    assert dlg.isVisible() and dlg.error.isVisible()
    assert "xiao-wang" not in dlg.error.text()
    suggestion = ci.stem_for(entries[bad].contact, lambda s: False)
    assert suggestion.split("-")[0] in dlg.error.text()
    assert dlg.table.currentRow() == bad and dlg.table.currentColumn() == COL_STEM
    assert dlg.table.state() == dlg.table.State.EditingState   # the name is open to fix
    # Fixing the name clears the message without another click.
    dlg.table.closePersistentEditor(dlg.table.item(bad, COL_STEM))
    dlg.table.setCurrentCell(0, COL_NAME)
    dlg.table.item(bad, COL_STEM).setText("a-fine-new-name")
    assert not dlg.error.isVisible()
    dlg.close()
    dlg.deleteLater()


def test_check_stems_still_answers_with_text(app, lib_dir):
    library, taken = _library(lib_dir)
    entries = _plan_many(library, taken, 2)
    entries[1].stem = entries[0].stem
    assert import_dialog.find_stem_problem(entries, taken)[0] == 1
    assert "已经有人用了" in import_dialog.check_stems(entries, taken)


def test_import_is_the_default_and_cancel_is_not(app, lib_dir):
    dlg, _entries = _dialog(lib_dir)
    buttons = dlg.findChildren(QtWidgets.QPushButton)
    cancel = next(b for b in buttons if b.text() == "取消")
    assert dlg.ok_button.isDefault() and not cancel.isDefault() and not cancel.autoDefault()
    dlg.show()
    app.processEvents()
    QApplication.sendEvent(dlg, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert not dlg.isVisible()
    dlg.deleteLater()


def test_english_titles_and_buttons_use_title_case(app, lib_dir):
    i18n.set_language(i18n.EN_)
    dlg, entries = _dialog(lib_dir)
    assert dlg.windowTitle() == "Import Contacts"
    assert dlg.bulk.itemText(0) == "Skip All" and dlg.bulk.itemText(1) == "Merge All"
    assert dlg.ok_button.text().startswith("Import ") and dlg.ok_button.text().endswith(("Person", "People"))
    row = next(i for i, e in enumerate(entries) if e.match)
    assert dlg.combos[row].itemText(2) == "Add Anyway"
    p = WriteProgressDialog(None, 80)
    assert p.windowTitle() == "Importing Contacts" and p.stop_button.text() == "Stop"
    assert import_dialog.result_message(import_dialog.Outcome(stopped=True, left=3))[0] == "Import Stopped"
    dlg.deleteLater()
    p.deleteLater()


# -------------------------------------------------------------- writing

def test_small_imports_need_no_progress_window(app, lib_dir, monkeypatch):
    library, taken = _library(lib_dir)
    entries = _plan_many(library, taken, import_dialog.PROGRESS_FROM - 1)
    monkeypatch.setattr(import_dialog, "WriteProgressDialog", None)   # would fail if used
    out = import_dialog.write_with_progress(None, library, entries)
    assert len(out.created) == import_dialog.PROGRESS_FROM - 1 and not out.stopped


def test_progress_is_determinate_and_counts_every_note(app, lib_dir, monkeypatch):
    library, taken = _library(lib_dir)
    n = import_dialog.PROGRESS_FROM + 12
    entries = _plan_many(library, taken, n)
    seen = []

    class Watched(WriteProgressDialog):
        def set_done(self, done):
            super().set_done(done)
            seen.append((self.bar.minimum(), self.bar.maximum(), self.bar.value(), self.status.text()))

    monkeypatch.setattr(import_dialog, "WriteProgressDialog", Watched)
    monkeypatch.setattr(import_dialog, "TICK_SECONDS", 0)       # one note per turn
    out = import_dialog.write_with_progress(None, library, entries)
    assert len(out.created) == n and not out.stopped and out.left == 0
    assert all(lo == 0 and hi == n for lo, hi, _v, _t in seen)   # a real range, not a busy bar
    assert [v for _lo, _hi, v, _t in seen][-1] == n
    assert any(f"/ {n} 人" in text for *_x, text in seen)
    assert {p.stem for p in library.scan().people} >= set(out.created)


def test_stop_keeps_whole_notes_and_says_what_is_left(app, lib_dir, monkeypatch):
    library, taken = _library(lib_dir)
    n = import_dialog.PROGRESS_FROM + 30
    entries = _plan_many(library, taken, n)
    before = {p.stem for p in library.scan().people}

    class StopEarly(WriteProgressDialog):
        def set_done(self, done):
            super().set_done(done)
            if done == 7:
                assert self.stop_button.isEnabled() and not self.stop_button.isDefault()
                self.reject()                                    # Esc stops, like the button
                assert not self.stop_button.isEnabled()

    monkeypatch.setattr(import_dialog, "WriteProgressDialog", StopEarly)
    monkeypatch.setattr(import_dialog, "TICK_SECONDS", 0)
    out = import_dialog.write_with_progress(None, library, entries)
    assert out.stopped and len(out.created) == 7 and out.left == n - 7
    scan = library.scan()
    assert not scan.errors and not scan.has_temporary_files
    assert {p.stem for p in scan.people} == before | set(out.created)   # each one whole
    title, text = import_dialog.result_message(out)
    assert title == "导入已停止"
    assert "新建 7 人" in text and f"另外 {n - 7} 人没有导入" in text


def test_nothing_is_written_while_the_library_is_locked(app, lib_dir, monkeypatch):
    library, taken = _library(lib_dir)
    n = import_dialog.PROGRESS_FROM + 5
    entries = _plan_many(library, taken, n)
    locked = {"ticks": 0}

    def paused():
        # Locked for the first few turns of the loop: nothing may be written then.
        locked["ticks"] += 1
        if locked["ticks"] <= 5:
            assert not any(library.exists(library.people_dir / f"{e.stem}.md") for e in entries)
            return True
        return False

    monkeypatch.setattr(import_dialog, "TICK_SECONDS", 0)
    monkeypatch.setattr(import_dialog, "PAUSED_POLL_MS", 1)
    out = import_dialog.write_with_progress(None, library, entries, paused=paused)
    assert locked["ticks"] > 5 and len(out.created) == n


def test_a_stop_during_the_lock_waits_for_the_unlock(app, lib_dir, monkeypatch):
    """The lock hides every window; the progress window must not close (and
    be shown again by the unlock) behind it."""
    library, taken = _library(lib_dir)
    entries = _plan_many(library, taken, import_dialog.PROGRESS_FROM + 5)
    state = {"ticks": 0, "dlg": None}

    class Remember(WriteProgressDialog):
        def __init__(self, *a):
            super().__init__(*a)
            state["dlg"] = self
            self.request_stop()                     # asked for just before the lock

    def paused():
        state["ticks"] += 1
        if state["ticks"] <= 3:
            assert state["dlg"].result() == 0 and state["dlg"].isVisible()
            return True
        return False

    monkeypatch.setattr(import_dialog, "WriteProgressDialog", Remember)
    monkeypatch.setattr(import_dialog, "PAUSED_POLL_MS", 1)
    out = import_dialog.write_with_progress(None, library, entries, paused=paused)
    assert state["ticks"] > 3 and out.stopped and not out.created


def test_progress_window_has_a_named_bar_and_no_close_button(app):
    p = WriteProgressDialog(None, 120)
    bar = p.findChild(QProgressBar)
    assert bar.accessibleName() == "导入进度" and bar.maximum() == 120
    assert not p.windowFlags() & Qt.WindowType.WindowCloseButtonHint
    p.set_done(40)
    assert p.status.text() == "正在写入第 41 / 120 人…"
    p.deleteLater()


def test_result_message_unchanged_when_finished(app):
    out = import_dialog.Outcome(created=["a"], merged=["b", "b"], skipped=2, kept=1)
    title, text = import_dialog.result_message(out)
    assert title == "导入完成"
    assert text.startswith("新建 1 人，合并 1 人，跳过 2 人。")
    out.failed = ["X"]
    assert import_dialog.result_message(out)[0] == "部分没有导入"


# ------------------------------------------- welcome, recent, not a library
# HIG Writing (blank screens), The menu bar (Open Recent), Alerts, Launching.

from forest import settings as settings_mod, vaultcrypt as vc  # noqa: E402
from forest.gui import dialogs, vault_dialogs  # noqa: E402
from forest.gui.main_window import MainWindow, recent_labels  # noqa: E402


class _Prompter:
    """Records each choice with its button kinds; answers from a queue."""

    def __init__(self):
        self.asked, self.answers = [], []

    def choice(self, parent, title, text, choices):
        self.asked.append((title, [(k, kind) for k, _label, kind in choices]))
        return self.answers.pop(0) if self.answers else "cancel"

    def info(self, parent, title, text):
        self.asked.append((title, []))

    def choose_library(self, parent, start):
        self.asked.append(("choose_library", []))
        return None


@pytest.fixture()
def bare(app, tmp_path, monkeypatch):
    """A window with no library, and two recent ones that are gone."""
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / sub))
    s = settings_mod.Settings()
    s.recent_libraries = [str(tmp_path / "usb" / "notes"), str(tmp_path / "home" / "work")]
    w = MainWindow(s, settings_path=tmp_path / "cfg" / "settings.json", prompter=_Prompter())
    w.resize(1000, 760)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    w.close()
    w.deleteLater()


def test_recent_items_are_folder_names_and_twins_get_their_parent():
    assert recent_labels(["/m/a/notes", "/m/b/notes", "/m/c/work"]) == [
        "notes — /m/a", "notes — /m/b", "work"]


def test_recent_menu_has_names_paths_in_tips_and_clear_menu(bare, app):
    actions = [a for a in bare.recent_menu.actions() if not a.isSeparator()]
    assert [a.text() for a in actions] == ["notes", "work", "清除菜单"]
    assert actions[0].toolTip() == bare.settings.recent_libraries[0]
    assert bare.recent_menu.actions()[-2].isSeparator()
    bare.act_clear_recent.trigger()
    app.processEvents()
    assert bare.settings.recent_libraries == []
    assert not bare.recent_menu.isEnabled()
    assert bare.empty_recent.isHidden() and bare.empty_recent_title.isHidden()


def test_library_menu_groups_new_open_then_import_and_export(bare):
    texts = [a.text() for a in bare.menuBar().actions()[0].menu().actions()]
    pos = {t: i for i, t in enumerate(texts)}
    assert pos["打开库…"] + 1 == pos["最近打开"]
    order = ["导入通讯录…", "导入加密副本…", "导出加密副本…"]
    assert [pos[t] for t in order] == sorted(pos[t] for t in order)
    assert pos["最近打开"] < pos["导入通讯录…"]


def test_welcome_page_gives_next_steps_and_focus_on_create(bare, app):
    assert bare.content.currentWidget() is bare.empty
    assert bare.empty_title.text() == "欢迎使用 Forest"
    assert bare.empty_button.text() == "新建库…" and bare.empty_button.property("primary")
    assert bare.empty_secondary.text() == "打开库…"
    # Primary on the trailing side, the link under the buttons.
    assert bare.empty_secondary.geometry().right() < bare.empty_button.geometry().left()
    assert bare.empty_link.isVisible() and bare.empty_link.text() == "导入加密副本…"
    assert bare.empty_link.geometry().top() > bare.empty_button.geometry().bottom()
    assert bare.focusWidget() is bare.empty_button
    # Recent libraries under the buttons, named for assistive tech.
    rows = [bare.empty_recent_lay.itemAt(i).widget() for i in range(bare.empty_recent_lay.count())]
    assert [r.accessibleName() for r in rows] == ["打开「notes」", "打开「work」"]
    assert bare.empty_recent.geometry().top() > bare.empty_link.geometry().bottom()
    # Nothing that does nothing without a library looks usable.
    assert not bare.btn_add.isEnabled() and not bare.search.isEnabled()


def test_welcome_buttons_take_the_keyboard(bare, app, monkeypatch):
    calls = []
    monkeypatch.setattr(bare, "new_library", lambda private: calls.append(("new", private)))
    bare.empty_button.setFocus()
    QApplication.sendEvent(bare.empty_button, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space,
                                                        Qt.KeyboardModifier.NoModifier, " "))
    QApplication.sendEvent(bare.empty_button, QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Space,
                                                        Qt.KeyboardModifier.NoModifier, " "))
    assert calls == [("new", False)]


def test_a_missing_library_at_launch_is_a_note_not_an_alert(bare, app, lib_dir):
    gone = bare.settings.recent_libraries[0]
    assert not bare.open_library(gone, at_launch=True)
    app.processEvents()
    assert bare.prompter.asked == []
    assert bare.empty_note.isVisible() and "notes" in bare.empty_note.text()
    assert bare.open_library(lib_dir)
    assert bare._missing_note == ""                # the note goes once a library is open


def test_a_missing_recent_library_puts_remove_on_the_leading_side(bare):
    gone = bare.settings.recent_libraries[0]
    bare.prompter.answers = ["forget"]
    assert not bare.open_recent(gone)
    assert bare.prompter.asked[-1] == ("找不到「notes」", [
        ("forget", "aside"), ("cancel", ""), ("other", "primary")])
    assert gone not in bare.settings.recent_libraries
    assert [a.text() for a in bare.recent_menu.actions() if not a.isSeparator()] == ["work", "清除菜单"]


def test_not_a_library_offers_create_here_only_for_an_empty_folder(bare, tmp_path):
    full = tmp_path / "full"
    full.mkdir()
    (full / "a.txt").write_text("x")
    bare.prompter.answers = ["other"]
    assert not bare.open_library(full)
    assert bare.prompter.asked[-2] == ("不是库目录", [("cancel", ""), ("other", "primary")])
    assert bare.prompter.asked[-1][0] == "choose_library"      # 选择其他文件夹… reopens the chooser
    (tmp_path / "fresh").mkdir()
    bare.prompter.answers = ["create"]
    assert bare.open_library(tmp_path / "fresh")
    assert bare.prompter.asked[-1] == ("不是库目录", [
        ("create", "aside"), ("cancel", ""), ("other", "primary")])
    assert (tmp_path / "fresh" / "people").is_dir()


def test_choice_aside_button_sits_apart_on_the_leading_side(app):
    dlg = dialogs.ChoiceDialog(None, "不是库目录", "x", [
        ("create", "在这里新建库", "aside"), ("cancel", "取消", ""), ("other", "选择其他文件夹…", "primary")])
    dlg.show()
    app.processEvents()
    b = dlg.button_for
    assert b["create"].geometry().right() < b["cancel"].geometry().left() < b["other"].geometry().left()
    assert b["other"].isDefault() and not b["cancel"].isDefault()
    dlg.close()
    dlg.deleteLater()


# ------------------------------------------------ encrypted copy: words
def test_encrypted_copy_uses_one_word_for_the_secret_and_title_case():
    from forest.i18n import en
    assert not [k for k in en.EN if "口令" in k]
    with i18n.language_as("en"):
        assert i18n.tr("导出加密副本…") == "Export Encrypted Copy…"
        assert i18n.tr("导入加密副本…") == "Import Encrypted Copy…"
        assert i18n.tr("导入加密副本") == "Import Encrypted Copy"
        for key, title in (("解不开", "Can't Decrypt"), ("没法解密", "Can't Decrypt"),
                           ("没有导入", "Not Imported"), ("没有导出", "Not Exported"),
                           ("不是加密导出文件", "Not an Encrypted Export"), ("暂不打开", "Not Now")):
            assert i18n.tr(key) == title
        for key in ("密码不对，或者文件被改动过、损坏了。没有写任何文件。",
                    "正在核对密码并解开文件，大约一秒。",
                    "这个文件不是 Forest 导出的加密文件。",
                    "这个文件的格式版本或参数不受支持，可能来自更新版本的 Forest。"):
            text = i18n.tr(key)
            assert "passphrase" not in text.lower() and "forest" not in text


def test_encrypted_dialogs_are_titled_as_the_menu_items(app, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(dialogs.ChoiceDialog, "exec_choice",
                        lambda self: shown.append([b.text() for b in self.button_for.values()]) or "later")
    for dlg in (vault_dialogs.ExportDialog(None, str(tmp_path / "a.forest")),
                vault_dialogs.ImportDialog(None, str(tmp_path / "restored"))):
        assert dlg.windowTitle() in ("导出加密副本", "导入加密副本")
        dlg.deleteLater()
    result = vc.ImportResult(root=tmp_path / "restored", people=2, files=3)
    assert not vault_dialogs.VaultPrompter().import_done(None, result)
    assert shown[-1] == ["暂不打开", "打开库"]


def test_wrong_password_on_import_says_password(bare, tmp_path, monkeypatch):
    calls = []

    class Vault:
        def import_(self, parent, default):
            return str(tmp_path / "x.forest"), str(tmp_path / "dest"), "x" * 12

        def run_busy(self, parent, title, text, fn):
            calls.append(text)
            raise vc.WrongPassphraseOrDamaged("x")

    monkeypatch.setattr(vc, "argon2id_available", lambda: True)
    bare.vault_prompts = Vault()
    assert not bare.action_import()
    assert calls == ["正在核对密码并解开文件，大约一秒。"]
    assert bare.prompter.asked[-1] == ("解不开", [])


def test_command_line_asks_for_a_password(tmp_path, monkeypatch, capsys):
    prompts = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": prompts.append(prompt) or "short")
    monkeypatch.setattr(vc, "use_saved_setting", lambda: "en")
    with i18n.language_as("en"):
        assert vc.main(["export", str(tmp_path / "lib"), str(tmp_path / "a.forest")]) == 2
    assert prompts == ["Password (at least 12 characters): "]
    assert "password is too short" in capsys.readouterr().err
