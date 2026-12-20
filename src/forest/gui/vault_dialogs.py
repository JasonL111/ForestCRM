"""Dialogs for encrypted export and import (stage 6).

Same shape as the other dialogs: a bold title, one line of explanation, the
fields in a rounded card, a hint, and the buttons at the bottom right.  The
passphrase never leaves these widgets except as the value handed back to the
caller, and the fields are cleared when the dialog closes.

All of it sits behind ``VaultPrompter`` so tests can answer it.
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QWidget,
)

from .. import vaultcrypt as vc
from ..i18n import tr, trn
from . import pickers, theme
from .dialogs import ChoiceDialog, _FormDialog, _Shell, _label


def _human_size(n: int) -> str:
    if n < 1024:
        return trn("{n} 字节", n)
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


class _PathRow(QWidget):
    """A path field with a 选择… button beside it."""

    def __init__(self, placeholder: str, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        self.edit = QLineEdit(self)
        self.edit.setPlaceholderText(placeholder)
        self.button = QPushButton(tr("选择…"), self)
        self.button.setProperty("flat", True)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setAutoDefault(False)
        h.addWidget(self.edit, 1)
        h.addWidget(self.button)

    def text(self) -> str:
        return self.edit.text().strip()

    def setText(self, text: str) -> None:
        self.edit.setText(text)
        self.edit.end(False)          # show the file name end of a long path


def _password_field(parent, placeholder: str) -> QLineEdit:
    f = QLineEdit(parent)
    f.setEchoMode(QLineEdit.EchoMode.Password)
    f.setPlaceholderText(placeholder)
    # Keep input methods away from the passphrase (no prediction, no history).
    f.setInputMethodHints(Qt.InputMethodHint.ImhSensitiveData | Qt.InputMethodHint.ImhNoPredictiveText
                          | Qt.InputMethodHint.ImhHiddenText)
    f.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
    return f


class _Warning(QFrame):
    """The calm yellow notice used for things that cannot be undone."""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("Banner")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 8, 12, 8)
        lab = QLabel()
        lab.setTextFormat(Qt.TextFormat.PlainText)
        lab.setText(text)
        lab.setWordWrap(True)
        h.addWidget(lab, 1)


class Retry(Exception):
    """Raised by an ``attempt`` when the password is wrong: the dialog stays
    open, shows ``message`` at ``field`` and lets the user try again."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.message, self.field = message, field


class Stop(Exception):
    """Raised by an ``attempt`` that cannot succeed whatever is typed: the
    dialog closes and the caller shows ``title`` and ``text``."""

    def __init__(self, title: str, text: str):
        super().__init__(title)
        self.title, self.text = title, text


class _PassphraseDialog(_FormDialog):
    """A form with password fields.  The fields are secure (no echo, no input
    method history, no context menu), can be shown with 显示密码, and are
    cleared when the dialog closes.  A password leaves the dialog only as the
    value handed back, or as the argument of ``attempt``."""

    def __init__(self, parent, title: str, text: str, action: str):
        super().__init__(parent, title, text, action)
        self.setMinimumWidth(560)
        self.show_box = QCheckBox(tr("显示密码"), self)
        self.show_box.toggled.connect(self._toggle_echo)
        self.hint = _label("", "Hint")
        self.hint_row = QHBoxLayout()
        self.hint_row.setContentsMargins(18, 0, 4, 0)
        self.hint_row.addWidget(self.hint, 1)
        self.hint_row.addWidget(self.show_box)
        self.body.insertLayout(2, self.hint_row)          # under the card and its error line
        self.extra_focus.append(self.show_box)
        self.secret_fields: list[QLineEdit] = []

    def show_error(self, message: str, field=None) -> None:
        # The error replaces the live hint while it shows, so the same
        # sentence is never shown twice.
        super().show_error(message, field)
        self.hint.setVisible(not message)

    def _toggle_echo(self, on: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
        for f in self.secret_fields:
            f.setEchoMode(mode)

    def _update_strength(self, first: QLineEdit, again: QLineEdit) -> None:
        """The live hint under a new password and its repeat."""
        n = len(first.text())
        if n == 0:
            self.hint.setText(tr("密码至少 {min} 个字符，中文、英文、数字和空格都可以。", min=vc.MIN_PASSPHRASE))
        elif n < vc.MIN_PASSPHRASE:
            self.hint.setText(trn("已输入 {n} 个字符，还差 {missing} 个。", n, missing=vc.MIN_PASSPHRASE - n))
        elif len(set(first.text())) == 1:
            self.hint.setText(tr("密码只有一种字符，容易被猜到。建议使用多个无关的词。"))
        elif again.text() and again.text() != first.text():
            self.hint.setText(tr("两次输入的密码不一样。"))
        elif again.text():
            self.hint.setText(trn("密码 {n} 个字符，两次一致。", n))
        else:
            self.hint.setText(trn("密码 {n} 个字符。请在下面再输一次。", n))

    def _check_new(self, first: QLineEdit, again: QLineEdit) -> str:
        if len(first.text()) < vc.MIN_PASSPHRASE or not first.text().strip():
            return self.fail(first, tr("密码至少 {min} 个字符，不能全是空格", min=vc.MIN_PASSPHRASE))
        if first.text() != again.text():
            return self.fail(again, tr("两次输入的密码不一样"))
        return ""

    def done(self, r: int) -> None:
        values = self.values() if r == QDialog.DialogCode.Accepted else None
        self._result_values = values
        for f in self.secret_fields:           # drop the text from the widgets
            f.clear()
        super().done(r)

    def result_values(self):
        """What the dialog gave back, handed over once: the dialog keeps no
        reference to a password after this."""
        values = getattr(self, "_result_values", None)
        self._result_values = None
        return values


class ExportDialog(_PassphraseDialog):
    def __init__(self, parent, default_path: str):
        super().__init__(parent, tr("导出加密副本"),
                         tr("把 _template.md 和 people/ 打包成一个加密文件，方便拷到 U 盘随身带。"
                         "回收站、ai/ 和 tools/ 不会导出，库里的文件不会被改动。"), tr("导出"))
        self.path = _PathRow("~/forest.forest", self)
        self.path.setText(default_path)
        self.path.button.clicked.connect(self._choose)
        self.pass1 = _password_field(self, tr("至少 {min} 个字符", min=vc.MIN_PASSPHRASE))
        self.pass2 = _password_field(self, tr("再输一次"))
        self.secret_fields = [self.pass1, self.pass2]
        self.add_row(tr("保存到"), self.path)
        self.add_row(tr("密码"), self.pass1)
        self.add_row(tr("再输一次"), self.pass2)
        self.body.addWidget(_Warning(tr("忘了密码就打不开，没有找回办法。请把密码另外记好，"
                                     "比如记在密码管理器里，不要和导出文件放在一起。"), self))
        for f in (self.pass1, self.pass2):
            f.textChanged.connect(self._update_hint)
        self._update_hint()
        self.pass1.setFocus()

    def _choose(self) -> None:
        path = pickers.save_file(self, tr("保存加密文件"), self.path.text() or str(Path.home()),
                                 tr("Forest 加密文件 (*.forest)"))
        if path:
            self.path.setText(str(vc.export_path(path)))

    def _update_hint(self) -> None:
        self._update_strength(self.pass1, self.pass2)

    def validate(self) -> str:
        target = self.path.text()
        if not target:
            return self.fail(self.path, tr("请选择保存位置"))
        if not vc.export_path(target).parent.is_dir():
            return self.fail(self.path, tr("保存位置所在的文件夹不存在"))
        if len(self.pass1.text()) < vc.MIN_PASSPHRASE:
            return self.fail(self.pass1, tr("密码至少 {min} 个字符", min=vc.MIN_PASSPHRASE))
        if self.pass1.text() != self.pass2.text():
            return self.fail(self.pass2, tr("两次输入的密码不一样"))
        return ""

    def values(self):
        return str(vc.export_path(self.path.text())), self.pass1.text()


class ImportDialog(_PassphraseDialog):
    def __init__(self, parent, default_dest: str):
        super().__init__(parent, tr("导入加密副本"),
                         tr("解到一个新的空文件夹，成为一个新的明文库。不会覆盖或合并任何已有的库。"), tr("导入"))
        self.source = _PathRow(tr("选择 .forest 文件"), self)
        self.source.button.clicked.connect(self._choose_source)
        self.dest = _PathRow(tr("新文件夹的位置"), self)
        self.dest.setText(default_dest)
        self.dest.button.clicked.connect(self._choose_dest)
        self.passphrase = _password_field(self, tr("导出时设的密码"))
        self.secret_fields = [self.passphrase]
        self.add_row(tr("加密文件"), self.source)
        self.add_row(tr("解到"), self.dest)
        self.add_row(tr("密码"), self.passphrase)
        self.hint.setText(tr("密码不对或文件被改动过时会拒绝导入，不会写任何文件。"))
        self._default_name = Path(default_dest).name if default_dest else "forest-restored"
        self.source.edit.setFocus()

    def _choose_source(self) -> None:
        path = pickers.open_file(self, tr("选择加密文件"), self.source.text() or str(Path.home()),
                                 tr("Forest 加密文件 (*.forest);;所有文件 (*)"))
        if path:
            self.source.setText(path)
            self.passphrase.setFocus()

    def _choose_dest(self) -> None:
        start = self.dest.text() or str(Path.home())
        while start and not Path(start).is_dir() and Path(start).parent != Path(start):
            start = str(Path(start).parent)
        path = pickers.folder(self, tr("选择放新库的位置"), start)
        if not path:
            return
        chosen = Path(path)
        try:
            empty = chosen.is_dir() and not any(chosen.iterdir())
        except OSError:
            empty = False
        self.dest.setText(str(chosen if empty else chosen / self._default_name))

    def validate(self) -> str:
        src = Path(self.source.text()).expanduser() if self.source.text() else None
        if src is None or not src.is_file():
            return self.fail(self.source, tr("请选择要导入的加密文件"))
        if not self.dest.text():
            return self.fail(self.dest, tr("请填写解到哪个文件夹"))
        try:
            vc.check_destination(self.dest.text())
        except vc.DestinationNotEmpty:
            return self.fail(self.dest, tr("这个文件夹已经有东西了。导入只会解到新的空文件夹，请换一个名字。"))
        except vc.VaultError:
            return self.fail(self.dest, tr("新文件夹的上一级文件夹不存在"))
        if len(self.passphrase.text()) < vc.MIN_PASSPHRASE:
            return self.fail(self.passphrase, tr("密码至少 {min} 个字符", min=vc.MIN_PASSPHRASE))
        return ""

    def values(self):
        return (str(Path(self.source.text()).expanduser()), str(Path(self.dest.text()).expanduser()),
                self.passphrase.text())


class _AttemptDialog(_PassphraseDialog):
    """A password dialog that tries the password before it closes.
    ``attempt`` gets the typed text; it returns the result handed back, raises
    ``Retry`` to keep the dialog open, or ``Stop`` to close it.  The dialog
    keeps no copy of the password: on a retry the field is cleared."""

    def __init__(self, parent, title: str, text: str, action: str, attempt):
        super().__init__(parent, title, text, action)
        self._attempt = attempt
        self._outcome = None
        self.stopped: tuple[str, str] | None = None

    def _field(self, name: str) -> QLineEdit:
        raise NotImplementedError

    def _secrets(self) -> tuple[str, ...]:
        raise NotImplementedError

    def _accept_valid(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)   # the key derivation takes a second
        try:
            self._outcome = self._attempt(*self._secrets())
        except Retry as e:
            field = self._field(e.field)
            field.clear()
            self.show_error(e.message, field)
            return
        except Stop as e:
            self.stopped = (e.title, e.text)
            self.done(QDialog.DialogCode.Rejected)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.accept()

    def values(self):
        return self._outcome

    def done(self, r: int) -> None:
        super().done(r)
        self._outcome = None


class UnlockDialog(_AttemptDialog):
    """Ask for the password of an encrypted library.  A wrong password keeps
    the dialog open with an inline error (HIG Writing: show errors next to
    the field, and say how to fix them)."""

    def __init__(self, parent, title: str, text: str, action: str, attempt):
        super().__init__(parent, title, text, action, attempt)
        self.setMinimumWidth(460)
        self.password = _password_field(self, tr("资料库的密码"))
        self.secret_fields = [self.password]
        self.add_row(tr("密码"), self.password)
        self.password.setFocus()

    def _field(self, name: str) -> QLineEdit:
        return self.password

    def _secrets(self) -> tuple[str, ...]:
        return (self.password.text(),)

    def validate(self) -> str:
        if not self.password.text():
            return self.fail(self.password, tr("请输入密码"))
        return ""


class NewPasswordDialog(_AttemptDialog):
    """Set the password of a new encrypted library, or change it
    (``current=True`` adds a 当前密码 row).  The new password is typed twice
    in the same dialog; mistakes are shown inline and nothing closes until
    it is right."""

    def __init__(self, parent, title: str, text: str, action: str, attempt, current: bool = False):
        super().__init__(parent, title, text, action, attempt)
        self.current = _password_field(self, tr("现在用的密码")) if current else None
        self.pass1 = _password_field(self, tr("至少 {min} 个字符", min=vc.MIN_PASSPHRASE))
        self.pass2 = _password_field(self, tr("再输一次"))
        self.secret_fields = [f for f in (self.current, self.pass1, self.pass2) if f is not None]
        if self.current is not None:
            self.add_row(tr("当前密码"), self.current)
        self.add_row(tr("新密码") if current else tr("密码"), self.pass1)
        self.add_row(tr("再输一次"), self.pass2)
        self.body.addWidget(_Warning(tr("忘了密码就打不开，没有找回办法。请把密码另外记好，比如记在密码管理器里。"), self))
        for f in (self.pass1, self.pass2):
            f.textChanged.connect(self._update_hint)
        self._update_hint()
        (self.current or self.pass1).setFocus()

    def _field(self, name: str) -> QLineEdit:
        return self.current if name == "current" and self.current is not None else self.pass1

    def _update_hint(self) -> None:
        self._update_strength(self.pass1, self.pass2)

    def _secrets(self) -> tuple[str, ...]:
        if self.current is not None:
            return self.current.text(), self.pass1.text()
        return (self.pass1.text(),)

    def validate(self) -> str:
        if self.current is not None and not self.current.text():
            return self.fail(self.current, tr("请输入当前密码"))
        return self._check_new(self.pass1, self.pass2)


class BusyDialog(_Shell):
    """A small modal with a moving bar while the key is derived and the
    files are packed.  It cannot be dismissed; the work takes about a second."""

    def __init__(self, parent, title: str, text: str):
        super().__init__(parent, title, text, width=380)
        bar = QProgressBar(self)
        bar.setRange(0, 0)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        t = theme.current()
        bar.setStyleSheet(f"QProgressBar {{ background: {t.field}; border: none; border-radius: 3px; }}"
                          f"QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}")
        self.body.addWidget(bar)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)

    def reject(self) -> None:          # Esc does nothing while working
        pass


class VaultPrompter:
    """Real dialogs.  Tests replace this with an object that returns fixed answers."""

    def export(self, parent, default_path: str):
        dlg = ExportDialog(parent, default_path)
        dlg.exec()
        return dlg.result_values()

    def import_(self, parent, default_dest: str):
        dlg = ImportDialog(parent, default_dest)
        dlg.exec()
        return dlg.result_values()

    def export_unsaved(self, parent, name: str) -> str:
        return ChoiceDialog(parent, tr("「{name}」有没保存的修改", name=name), tr("导出的是磁盘上的文件，没保存的修改不会导出。"),
                            [("cancel", tr("取消"), ""), ("skip", tr("不保存并导出"), ""),
                             ("save", tr("保存并导出"), "primary")]).exec_choice()

    def confirm_overwrite(self, parent, path: str) -> bool:
        return ChoiceDialog(parent, tr("替换已有的文件？"), tr("{name} 已经存在，导出会替换它。", name=Path(path).name),
                            [("cancel", tr("取消"), ""), ("replace", tr("替换"), "danger")]).exec_choice() == "replace"

    def run_busy(self, parent, title: str, text: str, fn):
        """Run ``fn`` in a worker thread behind a modal.  Returns its result or
        raises its exception."""
        dlg = BusyDialog(parent, title, text)
        box: dict = {}

        def work():
            try:
                box["value"] = fn()
            except BaseException as e:      # handed back to the caller below
                box["error"] = e

        worker = threading.Thread(target=work, name="forest-vault", daemon=True)
        timer = QTimer(dlg)
        timer.setInterval(40)
        timer.timeout.connect(lambda: (not worker.is_alive()) and dlg.done(0))
        QTimer.singleShot(0, lambda: (worker.start(), timer.start()))
        dlg.exec()
        worker.join()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def export_done(self, parent, result: vc.ExportResult) -> None:
        """A quiet notice, not an alert (HIG Alerts: avoid an alert merely to
        provide information); the export dialog already warned about the
        password."""
        text = trn("已导出 {n} 人到 {path}（{size}），已读回核对。", result.people,
                   path=result.path, size=_human_size(result.size))
        if result.skipped:
            text += trn("有 {n} 个隐藏文件或链接没有导出。", len(result.skipped))
        notify = getattr(parent, "notify", None)
        if notify is not None:
            notify(text, 15000)
        else:
            ChoiceDialog(parent, trn("已导出 {n} 人", result.people), text, [("ok", tr("好"), "primary")]).exec_choice()

    def import_done(self, parent, result: vc.ImportResult) -> bool:
        return ChoiceDialog(parent, trn("已导入 {n} 人", result.people),
                            tr("新库在 {root}。现在打开它吗？", root=result.root),
                            [("later", tr("暂不打开"), ""), ("open", tr("打开库"), "primary")]).exec_choice() == "open"
