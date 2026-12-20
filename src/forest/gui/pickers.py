"""File and folder choosers that always open.

Every "选择…" in forest goes through here, so the same rules hold for all of
them:

* **AppImage** (``bundle.active()``): Qt's own file dialog, always.  The
  bundle's Qt cannot load the desktop's KDE or GTK dialog plugins (they are
  built for the system Qt), and the desktop portal's file chooser needs a
  backend on the host (xdg-desktop-portal-kde, -gnome, -gtk...).  When the
  portal service runs but no backend answers, Qt gets no dialog and no error:
  the chooser returns an empty path and nothing happens.  A bundle that has to
  work without installing anything cannot depend on that, so it never asks the
  portal for dialogs.  The cost is that the dialog looks like Qt's own rather
  than the desktop's.  Colours and light/dark still come from the portal
  (packaging/launcher.sh); that part needs no dialog.
* **Flatpak**: the portal is the only way: forest has no access to your files
  except the folder you pick there.  Before opening a chooser, ask the portal
  whether it has a file chooser at all.  If not, say so instead of falling back
  to Qt's own dialog, which would only show the inside of the sandbox.
* **From a git checkout**: the system Qt and its normal dialogs.
"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QFileDialog, QWidget

from .. import bundle, flatpak
from ..i18n import tr, tr_noop

PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
FILE_CHOOSER = "org.freedesktop.portal.FileChooser"
FOLDER_VERSION = 3          # choosing a folder came with version 3 of the file chooser portal

NO_PORTAL_TITLE = tr_noop("打不开文件选择窗口")
NO_PORTAL_TEXT = (tr_noop("Flatpak 版的 forest 只能看到你在系统文件选择窗口里选中的文件夹，"
                  "但这台电脑的桌面门户没有提供文件选择窗口，所以这里选不了。\n\n"
                  "可以改用 AppImage 版，它不需要门户。想继续用 Flatpak 版，"
                  "需要装上和桌面配套的门户（KDE 是 xdg-desktop-portal-kde，"
                  "GNOME 是 xdg-desktop-portal-gnome），重新登录后再试。"))


def configure() -> None:
    """Call once, before the QApplication is made."""
    if bundle.active():
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)


def _portal_property(interface: str, name: str):
    """Read one property of the desktop portal over the session bus, or None."""
    from PySide6.QtDBus import QDBus, QDBusConnection, QDBusMessage
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return None
    msg = QDBusMessage.createMethodCall(*PORTAL, "org.freedesktop.DBus.Properties", "Get")
    msg.setArguments([interface, name])
    reply = bus.call(msg, QDBus.CallMode.Block, 3000)
    if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
        return None
    value = reply.arguments()[0]
    return value.variant() if hasattr(value, "variant") else value


def file_chooser_version(read=_portal_property) -> int:
    """The portal's FileChooser version; 0 when there is none.  The portal
    service only offers the interface when a backend for it is installed."""
    try:
        value = read(FILE_CHOOSER, "version")
        return int(value) if value is not None else 0
    except (TypeError, ValueError, ImportError):
        return 0


def _usable(parent: QWidget | None, folder: bool) -> bool:
    if not flatpak.inside():
        return True
    if file_chooser_version() >= (FOLDER_VERSION if folder else 1):
        return True
    from .dialogs import ChoiceDialog
    ChoiceDialog(parent, tr(NO_PORTAL_TITLE), tr(NO_PORTAL_TEXT), [("ok", tr("好"), "primary")]).exec_choice()
    return False


def folder(parent: QWidget | None, title: str, start: str = "") -> str:
    """A folder, or "" when cancelled or no chooser could be shown."""
    if not _usable(parent, folder=True):
        return ""
    return QFileDialog.getExistingDirectory(parent, title, start)


def open_file(parent: QWidget | None, title: str, start: str, filters: str) -> str:
    if not _usable(parent, folder=False):
        return ""
    return QFileDialog.getOpenFileName(parent, title, start, filters)[0]


def save_file(parent: QWidget | None, title: str, start: str, filters: str) -> str:
    if not _usable(parent, folder=False):
        return ""
    return QFileDialog.getSaveFileName(parent, title, start, filters)[0]
