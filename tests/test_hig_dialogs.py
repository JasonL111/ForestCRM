"""Dialogs and alerts against Apple's HIG (Alerts, Buttons, Text fields,
Entering data, Accessibility, Writing).

Covers the password dialogs that replace Qt's input boxes, the button roles
of ``confirm()`` and the alerts, button labels that fit their text, the Tab
order and first focus of the forms, and the accessible names of fields.
Nothing here opens a modal loop: dialogs are shown and driven directly.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QCoreApplication, QEvent, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractSpinBox, QApplication, QComboBox, QDialog, QLineEdit, QSlider,
)

from forest import i18n, vaultcrypt as vc  # noqa: E402
from forest.gui import dialogs, storage, theme  # noqa: E402
from forest.gui.dialogs import (  # noqa: E402
    ChoiceDialog, ContactDialog, CropDialog, ExchangeDialog, MailDialog, NewPersonDialog, Prompter,
    TrustDialog, UninstallDialog,
)
from forest.gui.vault_dialogs import (  # noqa: E402
    ExportDialog, ImportDialog, NewPasswordDialog, Retry, Stop, UnlockDialog, VaultPrompter,
)

TODAY = dt.date(2026, 3, 14)
GOOD = "correct horse battery"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def shown(app):
    """Show a dialog with forest's stylesheet on it alone (the app's own
    stylesheet is left alone for the other test files), and close it after."""
    opened = []

    def show(dlg):
        dlg.setStyleSheet(theme.stylesheet(theme.tokens(False)))
        dlg.show()
        dlg.activateWindow()
        app.processEvents()
        opened.append(dlg)
        return dlg

    yield show
    for dlg in opened:
        dlg.close()
        dlg.deleteLater()
    # processEvents() does not deliver DeferredDelete outside a running event
    # loop.  Left pending, these dialogs were destroyed inside the next test's
    # nested loop (an import's progress dialog), which crashed Python.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _tab_walk(app, start, steps):
    """The widgets real Tab presses visit, from ``start``."""
    start.setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    out = [app.focusWidget()]
    while len(out) < steps:
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
        app.processEvents()
        out.append(app.focusWidget())
    return out


def _is_invalid(w) -> bool:
    return bool(w.property("invalid"))


# ------------------------------------------------- 1. password dialogs
def test_storage_no_longer_uses_qt_input_boxes():
    src = Path(storage.__file__).read_text(encoding="utf-8")
    assert "QInputDialog" not in src
    assert "12 个字符" not in src          # the minimum comes from vc.MIN_PASSPHRASE


def test_unlock_dialog_keeps_open_on_a_wrong_password(shown):
    tried = []

    def attempt(secret):
        tried.append(secret)
        if secret != GOOD:
            raise Retry(i18n.tr("密码不对，请重试。"))
        return "opened"

    dlg = shown(UnlockDialog(None, i18n.tr("打开加密库"), i18n.tr("输入「{name}」的密码。", name="library"),
                             i18n.tr("解锁"), attempt))
    assert "library" in dlg.text_label.text()
    assert dlg.ok_button.text() == "解锁" and dlg.cancel_button.text() == "取消"
    assert dlg.focusWidget() is dlg.password
    assert dlg.password.echoMode() == QLineEdit.EchoMode.Password

    dlg.password.setText("not the password")
    dlg.ok_button.click()
    assert dlg.isVisible() and dlg.result() != QDialog.DialogCode.Accepted
    assert dlg.error.isVisible() and dlg.error.text() == "密码不对，请重试。"
    assert dlg.password.text() == ""                 # no copy of the wrong password stays
    assert _is_invalid(dlg.password) and dlg.focusWidget() is dlg.password
    assert dlg.password.accessibleDescription() == "密码不对，请重试。"

    dlg.password.setText(GOOD)
    dlg.ok_button.click()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.password.text() == ""                 # cleared on close
    assert dlg.result_values() == "opened"
    assert dlg.result_values() is None               # handed over once
    assert tried == ["not the password", GOOD]


def test_unlock_dialog_empty_password_is_not_tried(shown):
    dlg = shown(UnlockDialog(None, "t", "x", i18n.tr("解锁"), lambda s: pytest.fail("tried")))
    dlg.ok_button.click()
    assert dlg.isVisible() and dlg.error.isVisible() and _is_invalid(dlg.password)


def test_unlock_dialog_stop_closes_and_reports(shown):
    def attempt(secret):
        raise Stop(i18n.tr("无法打开这个加密库"), i18n.tr("库文件可能已损坏。请从备份恢复。"))

    dlg = shown(UnlockDialog(None, "t", "x", i18n.tr("解锁"), attempt))
    dlg.password.setText(GOOD)
    dlg.ok_button.click()
    assert dlg.result() == QDialog.DialogCode.Rejected
    assert dlg.stopped == ("无法打开这个加密库", "库文件可能已损坏。请从备份恢复。")
    assert dlg.result_values() is None and dlg.password.text() == ""


def test_new_password_is_typed_twice_in_one_dialog(shown):
    dlg = shown(NewPasswordDialog(None, i18n.tr("设置加密库密码"), "x", i18n.tr("创建"), lambda p: p))
    assert dlg.ok_button.text() == "创建" and dlg.current is None
    assert dlg.focusWidget() is dlg.pass1
    dlg.pass1.setText("short")
    dlg.ok_button.click()
    assert dlg.isVisible() and _is_invalid(dlg.pass1) and dlg.focusWidget() is dlg.pass1
    assert str(vc.MIN_PASSPHRASE) in dlg.error.text()
    assert not dlg.hint.isVisible()                  # the error replaces the hint
    dlg.pass1.setText(GOOD)
    dlg.pass2.setText(GOOD + "!")
    dlg.ok_button.click()
    assert dlg.isVisible() and _is_invalid(dlg.pass2) and not _is_invalid(dlg.pass1)
    dlg.pass2.setText(GOOD)
    dlg.ok_button.click()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.result_values() == GOOD
    assert all(f.text() == "" for f in dlg.secret_fields)


def test_change_password_has_the_current_password_in_the_same_dialog(shown):
    def attempt(current, new):
        if current != "old password here":
            raise Retry(i18n.tr("当前密码不对，请重试。"), "current")
        return True

    dlg = shown(NewPasswordDialog(None, i18n.tr("更改加密库的密码"), "x", i18n.tr("更改密码"), attempt,
                                  current=True))
    assert dlg.focusWidget() is dlg.current
    assert dlg.fields[:3] == [dlg.current, dlg.pass1, dlg.pass2]
    dlg.current.setText("wrong old one")
    dlg.pass1.setText(GOOD)
    dlg.pass2.setText(GOOD)
    dlg.ok_button.click()
    assert dlg.isVisible() and _is_invalid(dlg.current) and dlg.current.text() == ""
    assert dlg.pass1.text() == GOOD                  # the new one needn't be typed again
    dlg.current.setText("old password here")
    dlg.ok_button.click()
    assert dlg.result() == QDialog.DialogCode.Accepted and dlg.result_values() is True


def test_show_password_toggles_every_secret_field(shown):
    dlg = shown(NewPasswordDialog(None, "t", "x", "a", lambda *a: True, current=True))
    dlg.show_box.setChecked(True)
    assert all(f.echoMode() == QLineEdit.EchoMode.Normal for f in dlg.secret_fields)
    dlg.show_box.setChecked(False)
    assert all(f.echoMode() == QLineEdit.EchoMode.Password for f in dlg.secret_fields)


def test_password_buttons_are_translated(shown):
    i18n.set_language(i18n.EN_)
    dlg = shown(UnlockDialog(None, i18n.tr("打开加密库"), "x", i18n.tr("解锁"), lambda s: True))
    assert (dlg.cancel_button.text(), dlg.ok_button.text()) == ("Cancel", "Unlock")
    assert dlg.windowTitle() == "Open Encrypted Library"


# ------------------------------------------------------ 2. button roles
def _captured(monkeypatch, answer="cancel"):
    seen = []

    class Capture(ChoiceDialog):
        def exec_choice(self):
            seen.append(self)
            return answer

    monkeypatch.setattr(storage, "ChoiceDialog", Capture)
    return seen


def _row(dlg):
    return dlg.button_row()


def test_confirm_makes_the_action_the_trailing_default(monkeypatch):
    seen = _captured(monkeypatch, "ok")
    assert storage.confirm(None, "复制到新的加密库？", "x", "复制")
    dlg = seen[0]
    cancel, ok = dlg.button_for["cancel"], dlg.button_for["ok"]
    assert _row(dlg) == [cancel, ok]
    assert ok.isDefault() and ok.property("primary") and not ok.property("danger")
    assert not cancel.isDefault() and not cancel.autoDefault() and not cancel.property("primary")


def test_destructive_confirm_has_no_default_button(monkeypatch):
    seen = _captured(monkeypatch)
    assert not storage.confirm(None, "退出 Forest？", "x", "退出", destructive=True)
    dlg = seen[0]
    assert _row(dlg) == [dlg.button_for["cancel"], dlg.button_for["ok"]]
    assert dlg.button_for["ok"].property("danger")
    assert not any(b.isDefault() or b.autoDefault() for b in _row(dlg))


def test_confirm_without_default_is_plain(monkeypatch):
    seen = _captured(monkeypatch)
    storage.confirm(None, "导出未加密的资料？", "x", "导出明文", default=False)
    ok = seen[0].button_for["ok"]
    assert not ok.isDefault() and not ok.property("danger") and not ok.property("primary")


def test_cancel_is_never_the_default_even_if_asked(app):
    dlg = ChoiceDialog(None, "t", "x", [("cancel", "取消", "primary"), ("ok", "好", "")])
    assert not dlg.button_for["cancel"].isDefault()
    dlg.deleteLater()


def test_uninstall_cancel_is_plain_and_uninstall_red(app):
    dlg = UninstallDialog(None, [], [])
    assert _row(dlg) == [dlg.cancel_button, dlg.remove_button]
    assert not dlg.cancel_button.isDefault() and not dlg.cancel_button.property("primary")
    assert dlg.remove_button.property("danger") and not dlg.remove_button.isDefault()
    dlg.deleteLater()


def _conflict(monkeypatch, reason="changed", diff=None):
    seen = []
    monkeypatch.setattr(ChoiceDialog, "exec_choice", lambda self: seen.append(self) or "cancel")
    Prompter().conflict(None, "Alex Morgan", reason, diff)
    return seen[0]


def test_conflict_alert_has_three_buttons(monkeypatch):
    dlg = _conflict(monkeypatch)
    assert _row(dlg) == [dlg.button_for["reload"], dlg.button_for["cancel"], dlg.button_for["copy"]]
    assert dlg.button_for["copy"].isDefault()
    assert dlg.button_for["reload"].property("danger") and not dlg.button_for["reload"].isDefault()
    assert not dlg.button_for["cancel"].isDefault()
    assert not hasattr(dlg, "diff_toggle")      # nothing to show without the differences


def test_conflict_alert_shows_the_differences_in_itself(app, monkeypatch, shown):
    asked = []
    dlg = shown(_conflict(monkeypatch, diff=lambda: asked.append(1) or "-old\n+new\n"))
    assert len(_row(dlg)) == 3 and app.focusWidget() is dlg.button_for["copy"]
    assert not dlg.diff_box.isVisible() and asked == []          # read only when opened
    closed = dlg.size()
    dlg.diff_toggle.click()
    app.processEvents()
    assert dlg.diff_box.isVisible() and "+new" in dlg.diff_view.toPlainText()
    assert dlg.diff_view.isReadOnly() and dlg.diff_view.accessibleName()
    assert dlg.height() > closed.height() and dlg.width() > closed.width()
    # above the buttons, below the text
    assert dlg.text_label.geometry().bottom() < dlg.diff_toggle.geometry().top()
    assert dlg.diff_box.geometry().bottom() < dlg.button_for["copy"].geometry().top()
    assert _tab_walk(app, dlg.diff_toggle, 5) == [dlg.diff_toggle, dlg.diff_view, *_row(dlg)]
    dlg.diff_toggle.click()
    app.processEvents()
    assert not dlg.diff_box.isVisible() and dlg.size() == closed
    dlg.diff_toggle.click()
    assert asked == [1]


def test_deleted_file_alert_has_no_differences(monkeypatch):
    dlg = _conflict(monkeypatch, "deleted", diff=lambda: pytest.fail("asked"))
    assert _row(dlg) == [dlg.button_for["cancel"], dlg.button_for["copy"]]
    assert not hasattr(dlg, "diff_toggle")


# ------------------------------------------------- 3. labels that fit
@pytest.mark.parametrize("lang", [i18n.ZH, i18n.EN_])
def test_alert_buttons_are_never_narrower_than_their_text(monkeypatch, shown, lang):
    i18n.set_language(lang)
    seen = []
    monkeypatch.setattr(ChoiceDialog, "exec_choice", lambda self: seen.append(self) or "cancel")
    Prompter().conflict(None, "Alex Morgan", "changed")
    Prompter().unsaved(None, "Alex Morgan")
    VaultPrompter().export_unsaved(None, "Alex Morgan")
    for dlg in seen:
        shown(dlg)
        for b in _row(dlg):
            text = b.fontMetrics().horizontalAdvance(b.text())
            assert b.width() >= b.sizeHint().width() > text, (lang, b.text(), b.width())
            assert b.width() >= dialogs.BUTTON_MIN_WIDTH
        assert dlg.width() >= dlg.layout().minimumSize().width()


# ------------------------------------------- 4. tab order, first focus
def test_contact_dialog_tabs_through_the_fields_before_the_buttons(app, shown):
    dlg = shown(ContactDialog(None, TODAY))
    assert dlg.focusWidget() is dlg.occasion          # the date is already today
    walk = _tab_walk(app, dlg.date.line, 6)
    assert walk == [dlg.date.line, dlg.date.button, dlg.occasion, dlg.content, dlg.cancel_button, dlg.ok_button]


def test_exchange_dialog_tab_order(app, shown):
    dlg = shown(ExchangeDialog(None, TODAY))
    walk = _tab_walk(app, dlg.date.line, 12)
    order = [walk.index(w) for w in (dlg.date.line, dlg.kind, dlg.item, dlg.occasion, dlg.note,
                                     dlg.amount_button, dlg.cancel_button, dlg.ok_button)]
    assert order == sorted(order)
    dlg.show_amount()
    walk = _tab_walk(app, dlg.date.line, 12)
    assert walk.index(dlg.occasion) < walk.index(dlg.amount) < walk.index(dlg.note) < walk.index(dlg.cancel_button)


def test_export_dialog_tab_order(app, shown, tmp_path):
    dlg = shown(ExportDialog(None, str(tmp_path / "x.forest")))
    walk = _tab_walk(app, dlg.path.edit, 10)
    assert walk[:7] == [dlg.path.edit, dlg.path.button, dlg.pass1, dlg.pass2, dlg.show_box,
                        dlg.cancel_button, dlg.ok_button]


def test_import_dialog_starts_in_the_file_field(app, shown, tmp_path):
    dlg = shown(ImportDialog(None, str(tmp_path / "restored")))
    assert dlg.focusWidget() is dlg.source.edit
    walk = _tab_walk(app, dlg.source.edit, 10)
    assert walk[:8] == [dlg.source.edit, dlg.source.button, dlg.dest.edit, dlg.dest.button,
                        dlg.passphrase, dlg.show_box, dlg.cancel_button, dlg.ok_button]


def test_trust_dialog_starts_in_the_checksum_field(shown):
    dlg = shown(TrustDialog(None, "model.gguf", 3 * 1000**3))
    assert dlg.focusWidget() is dlg.official
    assert dlg.focusWidget() is not dlg.ok_button


def test_mail_dialog_tab_order(app, shown):
    dlg = shown(MailDialog(None, ["alex@example.com"], "Hello", "Alex Morgan"))
    walk = _tab_walk(app, dlg.to, 6)
    assert walk[:4] == [dlg.to, dlg.subject, dlg.cancel_button, dlg.ok_button]


# ------------------------------------------------ 5. accessible names
def _inputs(dlg):
    kinds = (QLineEdit, QComboBox, QAbstractSpinBox, QSlider)
    out = []
    for w in dlg.findChildren(QtWidgets.QWidget):
        if isinstance(w, kinds) and not isinstance(w.parentWidget(), (QComboBox, QAbstractSpinBox)):
            out.append(w)
    return out


@pytest.mark.parametrize("make", [
    lambda: ContactDialog(None, TODAY),
    lambda: ExchangeDialog(None, TODAY),
    lambda: MailDialog(None, [], ""),
    lambda: NewPersonDialog(None, lambda s: False),
    lambda: TrustDialog(None, "m.gguf", 10),
    lambda: ExportDialog(None, "/tmp/x.forest"),
    lambda: ImportDialog(None, "/tmp/restored"),
    lambda: UnlockDialog(None, "t", "x", "a", lambda s: True),
    lambda: NewPasswordDialog(None, "t", "x", "a", lambda *a: True, current=True),
])
def test_every_field_has_an_accessible_name(app, make):
    dlg = make()
    unnamed = [w for w in _inputs(dlg) if not w.accessibleName()]
    assert not unnamed, [type(w).__name__ for w in unnamed]
    dlg.deleteLater()


def test_exchange_amount_label_is_its_buddy(app):
    dlg = ExchangeDialog(None, TODAY)
    assert dlg.amount.accessibleName() == "金额"
    from PySide6.QtWidgets import QLabel
    assert any(lab.buddy() is dlg.amount for lab in dlg.findChildren(QLabel))
    dlg.deleteLater()


def test_crop_controls_are_named(app):
    image = QImage(400, 300, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.gray)
    dlg = CropDialog(None, image)
    assert dlg.slider.accessibleName() == "缩放"
    assert dlg.view.accessibleName()
    dlg.deleteLater()


def test_a_validation_error_is_told_to_assistive_tech(shown):
    dlg = shown(NewPersonDialog(None, lambda s: False))
    dlg.ok_button.click()
    assert dlg.name.accessibleDescription() == "请填写姓名" and _is_invalid(dlg.name)
    QTest.keyClick(dlg.name, Qt.Key.Key_A)
    assert dlg.name.accessibleDescription() == "" and not _is_invalid(dlg.name)
    assert not dlg.error.isVisible()



def test_long_english_labels_widen_the_label_column(app, shown):
    i18n.set_language(i18n.EN_)
    from PySide6.QtWidgets import QLabel
    dlg = shown(NewPasswordDialog(None, "t", "x", "a", lambda *a: True, current=True))
    labels = dlg.card.findChildren(QLabel, "FieldLabel")
    assert "Current Password" in [lab.text() for lab in labels]
    for lab in labels:
        assert lab.width() >= lab.fontMetrics().horizontalAdvance(lab.text())
    assert len({lab.width() for lab in labels}) == 1     # one column
    assert dlg.current.geometry().left() > 0


# --------------------------------------- 6. errors next to the field
def test_validation_marks_and_focuses_the_field_at_fault(app, shown):
    dlg = shown(NewPersonDialog(None, lambda stem: stem == "taken"))
    dlg.name.setText("Alex Morgan")
    dlg.stem.setText("taken")
    dlg.ok_button.click()
    app.processEvents()
    assert dlg.isVisible() and _is_invalid(dlg.stem) and not _is_invalid(dlg.name)
    assert app.focusWidget() is dlg.stem and dlg.stem.selectedText() == "taken"
    assert dlg.error.isVisible() and dlg.error.text() == "这个文件名已经有人用了"
    # the message line is right under the card, above the buttons
    assert dlg.card.geometry().bottom() <= dlg.error.geometry().top() < dlg.ok_button.geometry().top()
    QTest.keyClicks(dlg.stem, "-2")
    assert not _is_invalid(dlg.stem) and not dlg.error.isVisible()


def test_a_bad_date_marks_the_date_field(app, shown):
    dlg = shown(ExchangeDialog(None, TODAY))
    dlg.item.setText("茶叶")
    dlg.date.setText("2026-02-30")
    dlg.ok_button.click()
    app.processEvents()
    assert dlg.isVisible() and _is_invalid(dlg.date.line) and app.focusWidget() is dlg.date.line


# ------------------------------------------- 7. the important-date form
def test_important_date_dialog_is_a_form_like_the_others(app, shown):
    from forest.gui.important_dates import DateDialog
    from forest.gui.widgets import DateEdit
    dlg = shown(DateDialog(None, TODAY))
    assert dlg.title_label.text() == "添加重要日期" and dlg.ok_button.text() == "添加"
    assert _row(dlg) == [dlg.cancel_button, dlg.ok_button] and dlg.ok_button.isDefault()
    assert isinstance(dlg.day, DateEdit) and isinstance(dlg.lead, QAbstractSpinBox)
    assert app.focusWidget() is dlg.title
    dlg.ok_button.click()
    assert dlg.isVisible() and _is_invalid(dlg.title) and dlg.error.text() == "请填写名称"
    dlg.title.setText("生日")
    dlg.day.setText("1990-02-30")
    dlg.ok_button.click()
    assert dlg.isVisible() and _is_invalid(dlg.day.line) and not _is_invalid(dlg.title)
    dlg.day.setText("1990-03-15")
    dlg.ok_button.click()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert (dlg.entry.title, dlg.entry.date, dlg.entry.repeat) == ("生日", dt.date(1990, 3, 15), "yearly")


def test_editing_an_important_date_says_save(app):
    from forest.gui.important_dates import DateDialog
    from forest.important_dates import ImportantDate
    dlg = DateDialog(None, TODAY, ImportantDate("纪念日", dt.date(2020, 5, 1), "once", 0))
    assert dlg.title_label.text() == "编辑重要日期" and dlg.ok_button.text() == "保存"
    assert dlg.lead.text() == "当天" and dlg.day.text() == "2020-05-01"
    dlg.deleteLater()


# --------------------------------------- 10. notices instead of alerts
def test_export_done_is_a_notice_not_an_alert(monkeypatch, tmp_path):
    monkeypatch.setattr(ChoiceDialog, "exec_choice", lambda self: pytest.fail("alert"))
    told = []

    class Win:
        def notify(self, text, ms=5000, **kw):
            told.append(text)

    VaultPrompter().export_done(Win(), vc.ExportResult(tmp_path / "a.forest", 3, 4, 2048))
    assert len(told) == 1 and str(tmp_path / "a.forest") in told[0]


def test_plain_export_asks_without_a_default_and_its_notice_stays(monkeypatch, tmp_path):
    seen = _captured(monkeypatch, "ok")
    monkeypatch.setattr(storage.pickers, "folder", lambda *a: str(tmp_path))
    told, wrote = [], []

    class Win(QtWidgets.QWidget, storage.StorageActions):
        editor = type("E", (), {"has_changes": lambda self: False})()
        library = type("L", (), {"export_plain": lambda self, path: wrote.append(path)})()

        def notify(self, text, ms=5000, **kw):
            told.append((text, kw))

    win = Win()
    win.export_plain()
    ok = seen[0].button_for["ok"]
    assert not any(b.isDefault() for b in _row(seen[0])) and not ok.property("danger")
    assert wrote == [tmp_path] and told == [("已导出明文资料，请妥善保管。", {"warning": True})]


# ------------------------------------------------------ keyboard path
def test_return_tries_the_password_and_escape_cancels(app, shown):
    tried = []
    dlg = shown(UnlockDialog(None, "t", "x", "a", lambda s: tried.append(s) or True))
    dlg.password.setText(GOOD)
    QTest.keyClick(dlg.password, Qt.Key.Key_Return)
    assert tried == [GOOD] and dlg.result() == QDialog.DialogCode.Accepted
    dlg = shown(UnlockDialog(None, "t", "x", "a", lambda s: pytest.fail("tried")))
    dlg.password.setText(GOOD)
    QTest.keyClick(dlg.password, Qt.Key.Key_Escape)
    assert dlg.result() == QDialog.DialogCode.Rejected and dlg.password.text() == ""


def test_return_does_not_answer_a_destructive_alert(app, shown):
    dlg = shown(ChoiceDialog(None, "t", "x", [("cancel", "取消", ""), ("ok", "退出", "danger")]))
    QTest.keyClick(app.focusWidget() or dlg, Qt.Key.Key_Return)
    app.processEvents()
    assert dlg.choice == "cancel" and dlg.isVisible()
    QTest.keyClick(app.focusWidget() or dlg, Qt.Key.Key_Escape)
    assert dlg.choice == "cancel" and not dlg.isVisible()


# ------------------------------------------------------ 11. unfinished capture filing
class _Opener(storage.StorageActions, QtWidgets.QWidget):
    """The main window's part that opens a library (it is a QWidget too)."""

    def __init__(self):
        QtWidgets.QWidget.__init__(self)
        self.told = []
        test = self

        class P:
            def info(self, parent, title, text):
                test.told.append(title)
        self.prompter = P()


def _journal(monkeypatch, pending=True, fails=False):
    recovered = []

    def recover(lib):
        if fails:
            raise OSError
        recovered.append(lib)
    monkeypatch.setattr(storage, "batch", type("B", (), {
        "pending": staticmethod(lambda lib: pending), "recover": staticmethod(recover)}))
    return recovered


def test_unfinished_capture_alert_names_the_situation_and_has_no_default(app, monkeypatch):
    seen, recovered = _captured(monkeypatch), _journal(monkeypatch)
    assert not _Opener().recover_capture("lib") and recovered == []
    dlg = seen[0]
    assert dlg.windowTitle() == "上次速记归档没有完成"
    ok = dlg.button_for["ok"]
    assert ok.text() == "恢复并打开" and _row(dlg) == [dlg.button_for["cancel"], ok]
    assert not any(b.isDefault() or b.autoDefault() for b in _row(dlg))


def test_unfinished_capture_restores_then_opens(app, monkeypatch):
    seen, recovered = _captured(monkeypatch, "ok"), _journal(monkeypatch)
    assert _Opener().recover_capture("lib") and recovered == ["lib"] and len(seen) == 1


def test_unfinished_capture_failure_says_the_library_did_not_open(app, monkeypatch):
    _captured(monkeypatch, "ok")
    _journal(monkeypatch, fails=True)
    opener = _Opener()
    assert not opener.recover_capture("lib") and opener.told == ["没能恢复这个库"]


def test_no_alert_without_an_unfinished_filing(app, monkeypatch):
    seen, _ = _captured(monkeypatch), _journal(monkeypatch, pending=False)
    assert _Opener().recover_capture("lib") and seen == []


# ------------------------------------------------------ 12. trash
class _Entry:
    def __init__(self, name, deleted):
        self.name, self.deleted = name, deleted


class _TrashLib:
    def __init__(self, *names):
        from forest.vault import trash
        self.entries = [_Entry(n, 1_700_000_000 - i) for i, n in enumerate(names)]
        self.removed = []
        self.days = trash.DAYS[1]

    def retention(self):
        return self.days

    def trashed(self):
        return list(self.entries)

    def set_retention(self, days):
        self.days = days

    def remove_entry(self, entry, restore):
        self.entries.remove(entry)
        self.removed.append((entry.name, restore))


def _trash(shown, *names):
    win = QtWidgets.QWidget()
    win.library = _TrashLib(*names)
    win.prompter = None
    dlg = shown(storage.TrashDialog(win))
    dlg._win = win          # keep the parent alive
    return dlg


def test_trash_buttons_need_a_selection_and_done_is_the_trailing_default(shown):
    dlg = _trash(shown, "a.md", "b.md")
    assert _row(dlg) == [dlg.delete_button, dlg.restore_button, dlg.done_button]
    assert dlg.done_button.isDefault() and dlg.done_button.property("primary")
    assert dlg.delete_button.property("danger") and dlg.delete_button.text().endswith("…")
    assert not dlg.restore_button.isDefault() and not dlg.restore_button.autoDefault()
    assert not dlg.delete_button.isEnabled() and not dlg.restore_button.isEnabled()
    dlg.list.setCurrentRow(0)
    assert dlg.delete_button.isEnabled() and dlg.restore_button.isEnabled()


def test_return_in_the_trash_list_does_not_restore(app, shown):
    dlg = _trash(shown, "a.md")
    assert app.focusWidget() is dlg.list
    dlg.list.setCurrentRow(0)
    QTest.keyClick(dlg.list, Qt.Key.Key_Return)
    assert dlg._win.library.removed == [] and dlg.result() == QDialog.DialogCode.Accepted


def test_restoring_keeps_focus_in_the_list(app, shown):
    dlg = _trash(shown, "a.md", "b.md")
    dlg.list.setCurrentRow(0)
    dlg.restore_button.setFocus()
    dlg.restore_button.click()
    app.processEvents()
    assert dlg._win.library.removed == [("a.md", True)]
    assert app.focusWidget() is dlg.list and not dlg.restore_button.isEnabled()


def test_empty_trash_says_so_and_focuses_done(app, shown):
    dlg = _trash(shown)
    assert dlg.empty.isVisible() and not dlg.list.isVisible()
    assert app.focusWidget() is dlg.done_button


def test_trash_retention_is_a_labeled_row(shown):
    dlg = _trash(shown, "a.md")
    assert dlg.days.accessibleName() == "保留时间"


# ------------------------------------------------------ 13. avatar crop from the keyboard
def _crop(shown):
    image = QImage(400, 300, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.gray)
    return shown(CropDialog(None, image))


def test_crop_view_takes_focus_first_and_tabs_to_the_buttons(app, shown):
    dlg = _crop(shown)
    assert dlg.view.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert app.focusWidget() is dlg.view
    assert _tab_walk(app, dlg.view, 4) == [dlg.view, dlg.slider, dlg.cancel_button, dlg.ok_button]


def test_arrow_keys_move_the_photo_and_shift_moves_further(app, shown):
    dlg = _crop(shown)
    view = dlg.view
    x = view.centre.x()
    QTest.keyClick(view, Qt.Key.Key_Right)
    small = x - view.centre.x()
    QTest.keyClick(view, Qt.Key.Key_Left)
    assert small > 0 and view.centre.x() == pytest.approx(x)
    QTest.keyClick(view, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert x - view.centre.x() > 4 * small


def test_plus_and_minus_zoom_and_the_slider_follows(app, shown):
    dlg = _crop(shown)
    view = dlg.view
    QTest.keyClick(view, Qt.Key.Key_Plus)
    assert view.zoom > 1 and dlg.slider.value() == round(view.zoom * 100)
    QTest.keyClick(view, Qt.Key.Key_Minus)
    assert view.zoom == pytest.approx(1.0) and dlg.slider.value() == 100


# ------------------------------------------------------ 14. focus on the default button
@pytest.mark.parametrize("dark", [False, True])
def test_focus_ring_shows_on_the_accent_default_button(dark):
    t = theme.tokens(dark)
    qss = theme.stylesheet(t)
    assert t.focus_on_accent.lower() != t.accent.lower()
    assert f'QPushButton[primary="true"]:focus {{ border: 2px solid {t.focus_on_accent}; }}' in qss
    assert f"QPushButton:focus, QPushButton[flat=\"true\"]:focus {{ border: 2px solid {t.focus_ring};" in qss
