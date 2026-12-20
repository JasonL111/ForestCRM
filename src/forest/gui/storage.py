"""Library creation, privacy lock and local recycle bin."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Slot
from PySide6.QtWidgets import QAbstractItemView, QApplication, QListWidget

from .. import vaultcrypt as vc
from ..i18n import tr, trn
from ..vault import Library, batch, trash
from ..vault.encrypted import META, PrivateLibrary
from . import pickers
from .dialogs import ChoiceDialog, _card, _label, _Shell
from .vault_dialogs import NewPasswordDialog, Retry, Stop, UnlockDialog
from .widgets import ChevronCombo

ERRORS = (OSError, ValueError, vc.VaultError, ImportError, RecursionError)


def confirm(parent, title, message, button, destructive=False, default=True):
    """Ask before an action.  Cancel comes first and is never the default
    (HIG Alerts).  The action is the highlighted default, or red with no
    default when ``destructive``, or plain with no default when the alert
    should be read before anyone presses Return (``default=False``)."""
    kind = "danger" if destructive else ("primary" if default else "")
    return ChoiceDialog(parent, title, message, [
        ("cancel", tr("取消"), ""), ("ok", button, kind)
    ]).exec_choice() == "ok"


def wrong_password(error: BaseException) -> bool:
    """An encrypted library's key did not open: almost always a mistyped
    password (AES-GCM can't tell that from a damaged key file)."""
    return isinstance(error, OSError) and error.args == ("authentication failed",)


def _open_failure(error: BaseException) -> Stop:
    if isinstance(error, (vc.KdfUnavailable, ImportError)):
        return Stop(tr("无法打开这个加密库"), tr("这台电脑缺少打开加密库需要的 Argon2id 支持。"))
    if isinstance(error, FileNotFoundError):
        return Stop(tr("无法打开这个加密库"), tr("找不到库里的文件。请检查 U 盘或文件夹是否还在。"))
    return Stop(tr("无法打开这个加密库"), tr("库文件可能已损坏。请从备份恢复。"))


def ask_password(parent, title, text, action, attempt):
    """A password dialog that keeps asking until ``attempt`` succeeds.
    Returns its result, or None when cancelled.  A ``Stop`` is shown as an
    alert and also returns None."""
    return _run(parent, UnlockDialog(parent, title, text, action, attempt))


def ask_new_password(parent, title, text, action, attempt, current=False):
    """The new password (typed twice) for ``attempt``; with ``current`` the
    old one too.  Returns ``attempt``'s result, or None."""
    return _run(parent, NewPasswordDialog(parent, title, text, action, attempt, current))


def _run(parent, dlg):
    dlg.exec()
    if dlg.stopped and parent is not None and hasattr(parent, "prompter"):
        parent.prompter.info(parent, *dlg.stopped)
    return dlg.result_values()


class IdleLock(QObject):
    """Suspend the UI (including nested dialogs) without discarding edits."""
    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.running = False
        self.enabled = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(10 * 60 * 1000)
        self.timer.timeout.connect(self.lock)
        try:
            from PySide6.QtDBus import QDBusConnection
            bus = QDBusConnection.sessionBus()
            for iface in ("org.freedesktop.ScreenSaver", "org.gnome.ScreenSaver"):
                bus.connect("", "", iface, "ActiveChanged", self, "1screen(bool)")
        except ImportError:
            pass

    def arm(self, enabled):
        app = QApplication.instance()
        app.removeEventFilter(self)
        self.timer.stop()
        self.enabled = enabled
        if enabled:
            app.installEventFilter(self)
            self.timer.start()

    def eventFilter(self, obj, event):
        if not self.running and event.type() in (
                QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel,
                QEvent.Type.TouchBegin, QEvent.Type.MouseMove):
            self.timer.start()
        return False

    @Slot(bool)
    def screen(self, active):
        if active:
            self.lock()

    @Slot()
    def lock(self):
        if self.running or not self.enabled:
            return
        self.running = True
        self.timer.stop()
        self.win._rescan_timer.stop()
        lib = self.win.library
        self.win.capture_page.reset()
        lib.lock()
        # Hide native surfaces without ending pending QDialog.exec() calls.
        windows = [w for w in QApplication.topLevelWidgets() if w.isVisible() and w.windowHandle()]
        for w in windows:
            w.windowHandle().hide()
        self.win.setWindowTitle(tr("Forest · 已锁定"))
        self.win.assistant_page.reset()
        self.win.models.stop(wait=True)

        def attempt(secret):
            try:
                lib.resume(secret)
            except ERRORS as e:
                if wrong_password(e):
                    raise Retry(tr("密码不对，请重试。")) from None
                raise Retry(tr("没能解锁。请再试一次，或者退出后重新打开库。")) from None
            return True

        while not ask_password(None, tr("Forest 已锁定"), tr("输入「{name}」的密码继续。", name=lib.root.name),
                               tr("解锁"), attempt):
            if confirm(None, tr("退出 Forest？"), tr("未保存的修改会丢失。"), tr("退出"), destructive=True):
                QApplication.exit(0)
                return
        self.win._update_title()
        for w in windows:
            try:
                if w.windowHandle():
                    w.show()
            except RuntimeError:
                pass  # A transient popup may already have been destroyed.
        self.running = False
        self.timer.start()


class StorageActions:
    def storage_menu(self, menu):
        menu.addAction(tr("新建库…"), lambda: self.new_library(False))
        menu.addAction(tr("新建加密库…"), lambda: self.new_library(True))
        self.act_convert = menu.addAction(tr("复制当前库为加密库…"), lambda: self.new_library(True, True))
        self.private_actions = [
            menu.addAction(tr("锁定加密库"), self.idle_lock.lock),
            menu.addAction(tr("修改加密库密码…"), self.change_password),
            menu.addAction(tr("导出明文 Markdown…"), self.export_plain),
        ]
        self.private_actions[0].setShortcut("Ctrl+L")

    @staticmethod
    def private_marker(root):
        return os.path.lexists(root / META)

    def recover_capture(self, lib) -> bool:
        """A capture filing that stopped halfway: offer to undo it before the
        library opens.  The alert says what happened and what not restoring
        means (HIG Alerts); it has no default button, so it is read first,
        because a library that isn't the user's own should not be restored.
        True when the library may open."""
        if not batch.pending(lib):
            return True
        if not confirm(self, tr("上次速记归档没有完成"),
                       tr("可以把这次归档改过的笔记恢复原样，并移除它新建的人物。"
                          "如果这个库不是你自己的，请不要恢复。不恢复就不会打开这个库。"),
                       tr("恢复并打开"), default=False):
            return False
        try:
            batch.recover(lib)
        except Exception:
            self.prompter.info(self, tr("没能恢复这个库"),
                               tr("库没有打开。可能有文件在别处改过，或者没有写入权限。"))
            return False
        return True

    def unlock_private(self, root):
        def attempt(secret):
            try:
                return PrivateLibrary.unlock(root, secret)
            except ERRORS as e:
                if wrong_password(e):
                    raise Retry(tr("密码不对，请重试。")) from None
                raise _open_failure(e) from None

        return ask_password(self, tr("打开加密库"), tr("输入「{name}」的密码。", name=Path(root).name),
                            tr("解锁"), attempt)

    def new_library(self, private, copy=False):
        if not self._confirm_leave():
            return
        if copy and not confirm(self, tr("复制到新的加密库？"),
                                tr("仅复制已保存的 people/ 和模板。回收站不复制，原库仍是明文。"), tr("复制")):
            return
        folder = pickers.folder(self, tr("选择独立的空目录"))
        if not folder:
            return
        dest = Path(folder)
        try:
            vc.check_destination(dest)
            if private:
                secret = ask_new_password(
                    self, tr("设置加密库密码"),
                    tr("新库「{name}」里的笔记都用这个密码加密。", name=dest.name), tr("创建"), lambda p: p)
                if secret is None:
                    return
                source = self.library if copy else None
                lib = self.vault_prompts.run_busy(
                    self, tr("创建加密库"), tr("正在加密并核对文件…"),
                    lambda: PrivateLibrary.create(dest, secret, source))
            else:
                (dest / "people").mkdir(mode=0o700)
                lib = Library(dest)
        except vc.DestinationNotEmpty:
            self.prompter.info(self, tr("没有创建库"), tr("这个文件夹不是空的。请选一个空文件夹。原来的库没有变化。"))
            return
        except (vc.KdfUnavailable, ImportError):
            self.prompter.info(self, tr("没有创建库"), tr("这台电脑缺少加密库需要的 Argon2id 支持。原来的库没有变化。"))
            return
        except ERRORS:
            self.prompter.info(self, tr("没有创建库"),
                               tr("写不进这个文件夹，或者原库里有隐藏文件、链接。请检查权限和空间。原来的库没有变化。"))
            return
        self.activate_library(lib)
        if private:
            self.notify(tr("加密库已打开 · 闲置 10 分钟自动锁定 · Ctrl+L 立即锁定"), 12000)

    def change_password(self):
        lib = self.library

        def attempt(current, new):
            try:
                lib.change_password(current, new)
            except ERRORS as e:
                if wrong_password(e):
                    raise Retry(tr("当前密码不对，请重试。"), "current") from None
                raise Stop(tr("密码没有更改"), tr("写不进库文件，或者库在别处被改过。请重新打开库后再试。")) from None
            return True

        if ask_new_password(self, tr("更改加密库的密码"), tr("以前做的备份仍然用原来的密码。"), tr("更改密码"),
                            attempt, current=True):
            self.notify(tr("已更改密码。以前的备份仍然用原来的密码。"))

    def export_plain(self):
        if self.editor.has_changes() and not self.save_current():
            return
        folder = pickers.folder(self, tr("选择空目录保存明文"))
        if folder and confirm(self, tr("导出未加密的资料？"), tr("笔记、模板和附件会以明文写进这个文件夹，回收站不导出。"),
                              tr("导出明文"), default=False):
            try:
                self.library.export_plain(Path(folder))
                self.notify(tr("已导出明文资料，请妥善保管。"), warning=True)
            except ERRORS:
                self.prompter.info(self, tr("明文没有全部导出"), tr("文件夹里可能已有部分明文。请检查这个文件夹，必要时删掉它。"))

    def open_trash(self):
        try:
            TrashDialog(self).exec()
        except OSError:
            self.prompter.info(self, tr("无法打开回收站"), tr("读不了回收站文件夹。请检查权限后再试。"))
        self.rescan()


class TrashDialog(_Shell):
    """Notes in the trash: restore one, delete it for good, or change how
    long they are kept.  完成 is the default; the two actions work on the
    selected note and are available only while one is selected."""

    fit_height = False      # the list keeps the room

    def __init__(self, win):
        super().__init__(win, tr("回收站"), tr("到期的笔记会在下次打开库时永久删除。附件保留在原处。"), width=520)
        self.win = win
        self.lib = win.library
        self.resize(560, 440)
        card = _card()
        self.days = ChevronCombo(self)
        for n in trash.DAYS:
            self.days.addItem(tr("永久保留") if not n else trn("{n} 天", n), n)
        self.days.setCurrentIndex(trash.DAYS.index(self.lib.retention()))
        self.days.currentIndexChanged.connect(self.retention)
        card.add_row(tr("保留时间"), self.days)
        self.body.addWidget(card)
        self.list = QListWidget(self)
        self.list.setAccessibleName(tr("回收站里的笔记"))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.body.addWidget(self.list, 1)
        self.empty = _label(tr("回收站是空的。"), "Hint")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.empty)
        self.delete_button = self.add_button(tr("永久删除…"), lambda: self.apply(False), danger=True, leading=True)
        self.restore_button = self.add_button(tr("恢复"), lambda: self.apply(True), leading=True)
        self.done_button = self.add_button(tr("完成"), self.accept, primary=True)
        self.refresh()
        (self.list if self.items else self.done_button).setFocus()

    def refresh(self):
        self.items = sorted(self.lib.trashed(), key=lambda i: i.deleted, reverse=True)
        self.list.clear()
        for entry in self.items:
            stamp = dt.datetime.fromtimestamp(entry.deleted).strftime("%Y-%m-%d %H:%M")
            self.list.addItem(f"{stamp}    {entry.name}")
        self.list.setVisible(bool(self.items))
        self.empty.setVisible(not self.items)
        self._update_buttons()

    def _update_buttons(self):
        chosen = bool(self.list.selectedItems())
        self.delete_button.setEnabled(chosen)
        self.restore_button.setEnabled(chosen)

    def retention(self, index):
        try:
            self.lib.set_retention(trash.DAYS[index])
        except OSError:
            self.win.prompter.info(self, tr("保留时间没有更改"), tr("写不进库的设置。请检查权限，或者重新打开库。"))
            self.reject()

    def apply(self, restore):
        index = self.list.currentRow()
        if index < 0:
            return
        if not restore and not confirm(self, tr("永久删除这条笔记？"), tr("「{name}」会被永久删除，无法恢复。",
                                       name=self.items[index].name), tr("永久删除"), destructive=True):
            return
        try:
            self.lib.remove_entry(self.items[index], restore=restore)
            self.refresh()
            # the pressed button is now disabled: keep focus somewhere useful
            (self.list if self.items else self.done_button).setFocus()
        except FileExistsError:
            self.win.prompter.info(self, tr("没能恢复这条笔记"), tr("已有同名笔记。请先改名或处理那条笔记，回收站里的版本仍保留。"))
        except OSError:
            if restore:
                self.win.prompter.info(self, tr("没能恢复这条笔记"), tr("文件可能在别处变了，或者没有写入权限。请重新打开库后再试。"))
            else:
                self.win.prompter.info(self, tr("没能删除这条笔记"), tr("文件可能在别处变了，或者没有写入权限。请重新打开库后再试。"))
