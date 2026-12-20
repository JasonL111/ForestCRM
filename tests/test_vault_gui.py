"""Encrypted export and import from the main window (stage 6).

Headless (Qt offscreen); skipped without PySide6.  Fictional people only.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
pytest.importorskip("cryptography")

from PySide6.QtWidgets import QDialog, QLineEdit  # noqa: E402

from forest import settings as settings_mod  # noqa: E402
from forest import vaultcrypt as vc  # noqa: E402
from forest.gui.main_window import MainWindow  # noqa: E402
from forest.gui.vault_dialogs import ExportDialog, ImportDialog, VaultPrompter  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "library"
TODAY = dt.date(2027, 3, 5)
PASS = "correct horse 电池 staple"


@pytest.fixture(scope="session")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    monkeypatch.setattr(vc, "KDF_MEMORY_KIB", 8 * 1024)
    monkeypatch.setattr(vc, "KDF_ITERATIONS", 1)
    monkeypatch.setattr(vc, "KDF_LANES", 1)


class Prompts:
    """Stands in for both Prompter and VaultPrompter."""

    def __init__(self):
        self.answers: dict[str, list] = {}
        self.asked: list[tuple] = []

    def queue(self, kind, *values):
        self.answers.setdefault(kind, []).extend(values)

    def _next(self, kind, default=None):
        q = self.answers.get(kind) or []
        return q.pop(0) if q else default

    # Prompter
    def info(self, parent, title, text):
        self.asked.append(("info", title))

    def unsaved(self, parent, name):
        self.asked.append(("unsaved", name))
        return self._next("unsaved", "cancel")

    def conflict(self, parent, name, reason):
        return "cancel"

    # VaultPrompter
    def export(self, parent, default_path):
        self.asked.append(("export", default_path))
        return self._next("export")

    def import_(self, parent, default_dest):
        self.asked.append(("import", default_dest))
        return self._next("import")

    def export_unsaved(self, parent, name):
        self.asked.append(("export_unsaved", name))
        return self._next("export_unsaved", "cancel")

    def confirm_overwrite(self, parent, path):
        self.asked.append(("overwrite", path))
        return self._next("overwrite", False)

    def run_busy(self, parent, title, text, fn):
        self.asked.append(("busy", title))
        return fn()

    def export_done(self, parent, result):
        self.asked.append(("export_done", result.people))

    def import_done(self, parent, result):
        self.asked.append(("import_done", result.people))
        return self._next("open", False)

    def kinds(self):
        return [a[0] for a in self.asked]

    def titles(self):
        return [a[1] for a in self.asked if a[0] == "info"]


@pytest.fixture()
def lib(tmp_path):
    root = tmp_path / "library"
    shutil.copytree(FIXTURES, root)
    return root


@pytest.fixture()
def prompts():
    return Prompts()


@pytest.fixture()
def win(app, lib, tmp_path, prompts):
    w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "cfg" / "settings.json",
                   prompter=prompts, today=lambda: TODAY)
    w.vault_prompts = prompts
    assert w.open_library(lib)
    yield w
    w.editor.set_person(None)
    w.current = None
    w.close()
    w.deleteLater()


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


# ------------------------------------------------------------------- menu
def test_menu_entries(app, tmp_path, prompts):
    w = MainWindow(settings_mod.Settings(), settings_path=tmp_path / "s.json", prompter=prompts)
    titles = [a.text() for a in w.menuBar().actions()[0].menu().actions()]
    assert "导出加密副本…" in titles and "导入加密副本…" in titles
    assert not w.act_export.isEnabled()        # nothing to export without a library
    assert w.act_import.isEnabled()
    w.deleteLater()


def test_export_enabled_once_a_library_is_open(win):
    assert win.act_export.isEnabled()


# ----------------------------------------------------------------- export
def test_export_writes_a_file_that_decrypts(win, lib, tmp_path, prompts):
    target = tmp_path / "usb" / "lib.forest"
    target.parent.mkdir()
    prompts.queue("export", (str(target), PASS))
    before = tree(lib)
    assert win.action_export()
    assert prompts.kinds() == ["export", "busy", "export_done"]
    assert prompts.asked[0][1].endswith(f"library-{TODAY.isoformat()}.forest")
    assert ("export_done", 4) in prompts.asked
    names = vc.inspect(target, PASS)
    assert sorted(names) == ["_template.md", "people/alex-morgan.md", "people/chen-yu.md",
                             "people/lena-fischer.md", "people/wang-xiao.md"]
    assert tree(lib) == before


def test_export_cancelled_writes_nothing(win, tmp_path, prompts):
    assert not win.action_export()
    assert prompts.kinds() == ["export"]
    assert not list(tmp_path.glob("*.forest"))


def test_export_asks_before_replacing_a_file(win, tmp_path, prompts):
    target = tmp_path / "lib.forest"
    target.write_bytes(b"older")
    prompts.queue("export", (str(target), PASS), (str(target), PASS))
    prompts.queue("overwrite", False, True)
    assert not win.action_export()
    assert target.read_bytes() == b"older"
    assert win.action_export()
    assert target.read_bytes().startswith(vc.MAGIC)


def edit_name(win, text):
    assert win.select("chen-yu")
    win.editor.binding("org").widget.setText(text)
    assert win.editor.has_changes()


def test_unsaved_edits_save_then_export(win, lib, tmp_path, prompts):
    edit_name(win, "Cascade Timber")
    target = tmp_path / "lib.forest"
    prompts.queue("export_unsaved", "save")
    prompts.queue("export", (str(target), PASS))
    assert win.action_export()
    assert b"Cascade Timber" in (lib / "people" / "chen-yu.md").read_bytes()
    out = tmp_path / "restored"
    vc.import_library(target, out, PASS)
    assert b"Cascade Timber" in (out / "people" / "chen-yu.md").read_bytes()


def test_unsaved_edits_skip_exports_the_disk_version(win, lib, tmp_path, prompts):
    edit_name(win, "Draft Org")
    target = tmp_path / "lib.forest"
    prompts.queue("export_unsaved", "skip")
    prompts.queue("export", (str(target), PASS))
    assert win.action_export()
    assert win.editor.has_changes()            # the edit is still there, unsaved
    out = tmp_path / "restored"
    vc.import_library(target, out, PASS)
    assert b"Draft Org" not in (out / "people" / "chen-yu.md").read_bytes()


def test_unsaved_edits_cancel_stops(win, tmp_path, prompts):
    edit_name(win, "Draft Org")
    assert not win.action_export()
    assert prompts.kinds() == ["export_unsaved"]


# ----------------------------------------------------------------- import
@pytest.fixture()
def export_file(lib, tmp_path):
    return vc.export_library(lib, tmp_path / "carry.forest", PASS).path


def test_import_then_open(win, tmp_path, prompts, export_file, lib):
    dest = tmp_path / "restored"
    prompts.queue("import", (str(export_file), str(dest), PASS))
    prompts.queue("open", True)
    assert win.action_import()
    assert ("import_done", 4) in prompts.asked
    assert win.library.root == dest.resolve()
    assert sorted(win.people) == ["alex-morgan", "chen-yu", "lena-fischer", "wang-xiao"]
    assert not (dest / "ai").exists() and not (dest / "tools").exists()
    assert (dest / "people" / "wang-xiao.md").read_bytes() == (lib / "people" / "wang-xiao.md").read_bytes()


def test_import_without_opening_keeps_the_current_library(win, tmp_path, prompts, export_file, lib):
    prompts.queue("import", (str(export_file), str(tmp_path / "restored"), PASS))
    assert win.action_import()
    assert win.library.root == lib.resolve()


def test_import_wrong_passphrase(win, tmp_path, prompts, export_file):
    dest = tmp_path / "restored"
    prompts.queue("import", (str(export_file), str(dest), PASS + "?"))
    assert not win.action_import()
    assert prompts.titles() == ["解不开"]
    assert not dest.exists()


def test_import_tampered_file(win, tmp_path, prompts, export_file):
    data = bytearray(export_file.read_bytes())
    data[len(data) // 2] ^= 0x10
    export_file.write_bytes(bytes(data))
    prompts.queue("import", (str(export_file), str(tmp_path / "restored"), PASS))
    assert not win.action_import()
    assert prompts.titles() == ["解不开"]


def test_import_never_overwrites_the_open_library(win, lib, prompts, export_file):
    before = tree(lib)
    prompts.queue("import", (str(export_file), str(lib), PASS))
    assert not win.action_import()
    assert prompts.titles() == ["没有导入"]
    assert tree(lib) == before


def test_import_cancelled(win, prompts):
    assert not win.action_import()
    assert prompts.kinds() == ["import"]


# ---------------------------------------------------------------- dialogs
def test_export_dialog_checks_the_passphrase(app, tmp_path):
    d = ExportDialog(None, str(tmp_path / "lib.forest"))
    assert d.pass1.echoMode() == QLineEdit.EchoMode.Password
    d.pass1.setText("short")
    assert "12" in d.validate() and "还差 7 个" in d.hint.text()
    d.pass1.setText(PASS)
    d.pass2.setText(PASS + "x")
    assert d.validate() == "两次输入的密码不一样"
    d.pass2.setText(PASS)
    assert d.validate() == ""
    d.show_box.setChecked(True)
    assert d.pass1.echoMode() == QLineEdit.EchoMode.Normal
    d._try_accept()
    assert d.result() == QDialog.DialogCode.Accepted
    assert d.result_values() == (str(tmp_path / "lib.forest"), PASS)
    assert d.pass1.text() == "" and d.pass2.text() == ""    # cleared on close


def test_export_dialog_adds_suffix_and_needs_a_folder(app, tmp_path):
    d = ExportDialog(None, str(tmp_path / "backup"))
    d.pass1.setText(PASS)
    d.pass2.setText(PASS)
    assert d.values()[0].endswith("backup.forest")
    d.path.setText(str(tmp_path / "missing" / "x.forest"))
    assert d.validate() == "保存位置所在的文件夹不存在"


def test_export_dialog_rejected_returns_nothing(app, tmp_path):
    d = ExportDialog(None, str(tmp_path / "lib.forest"))
    d.pass1.setText(PASS)
    d.reject()
    assert d.result_values() is None and d.pass1.text() == ""


def test_import_dialog_checks_its_fields(app, tmp_path, lib):
    f = tmp_path / "carry.forest"
    f.write_bytes(b"x")
    d = ImportDialog(None, str(tmp_path / "restored"))
    assert d.validate() == "请选择要导入的加密文件"
    d.source.setText(str(f))
    d.dest.setText(str(lib))
    assert "已经有东西" in d.validate()
    d.dest.setText(str(tmp_path / "no" / "such"))
    assert d.validate() == "新文件夹的上一级文件夹不存在"
    d.dest.setText(str(tmp_path / "restored"))
    d.passphrase.setText("short")
    assert "12" in d.validate()
    d.passphrase.setText(PASS)
    assert d.validate() == ""
    assert d.values() == (str(f), str(tmp_path / "restored"), PASS)


def test_run_busy_returns_and_raises(app):
    vp = VaultPrompter()
    assert vp.run_busy(None, "正在加密…", "", lambda: 42) == 42
    with pytest.raises(vc.WrongPassphraseOrDamaged):
        vp.run_busy(None, "正在解密…", "", lambda: (_ for _ in ()).throw(vc.WrongPassphraseOrDamaged("x")))
