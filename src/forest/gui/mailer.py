"""Hand a draft to the system's mail program.

First choice is the desktop portal's Email interface
(org.freedesktop.portal.Email.ComposeEmail).  It is there inside the Flatpak
(portals need no extra finish-args) and on most desktops outside it, and
the mail program it starts belongs to the desktop, not to forest, so it
does not inherit the AppImage's environment.  forest calls it itself
instead of going through QDesktopServices: Qt 6.12 sends a mailto link to
the same portal but hands over the body only half decoded, so line breaks
arrive as a literal ``%0D%0A`` (and ``%25``, ``%2B``, ``%5B`` stay encoded),
and with no address it passes an empty one, which the portal refuses.

When there is no portal, or it refuses, forest runs ``xdg-open`` on an
RFC 6068 mailto link.  Either way only the addresses, the subject and the
body go out, never ``cc``, ``bcc`` or attachments.  Nothing is sent: the
mail program opens a new message for the user to check and send.
"""

from __future__ import annotations

import os
from typing import Callable

from PySide6.QtCore import QObject, QProcess, QStandardPaths, Signal
from PySide6.QtDBus import QDBusConnection, QDBusMessage, QDBusPendingCallWatcher

from .. import mail
from ..i18n import tr

PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
          "org.freedesktop.portal.Email", "ComposeEmail")


def portal_message(to: list[str], subject: str, body: str, parent_window: str = "") -> QDBusMessage:
    msg = QDBusMessage.createMethodCall(*PORTAL)
    options: dict = {}
    if to:
        options["addresses"] = list(to)
    if subject:
        options["subject"] = subject
    if body:
        options["body"] = body
    msg.setArguments([parent_window, options])
    return msg


def _launch_xdg_open(url: str) -> bool:
    prog = QStandardPaths.findExecutable("xdg-open")
    return bool(prog) and QProcess.startDetached(prog, [url])[0]


class Mailer(QObject):
    """``compose`` returns at once; ``finished(ok, how)`` follows.

    ``how`` is "portal", "xdg-open" or the reason nothing opened.
    """

    finished = Signal(bool, str)

    def __init__(self, parent=None, launch: Callable[[str], bool] = _launch_xdg_open,
                 use_portal: bool | None = None,
                 bus: Callable[[], QDBusConnection] = QDBusConnection.sessionBus):
        super().__init__(parent)
        self._launch = launch
        self._bus = bus
        if use_portal is None:
            use_portal = os.environ.get("QT_NO_XDG_DESKTOP_PORTAL", "") in ("", "0")
        self._use_portal = use_portal
        self._watchers: set[QDBusPendingCallWatcher] = set()

    def compose(self, to: list[str], subject: str, body: str, parent_window: str = "") -> None:
        to = [a for a in (mail.clean_address(x) for x in to) if a]
        subject = " ".join(subject.split())[:mail.MAX_SUBJECT]
        url = mail.mailto_url(to, subject, body)
        bus = self._bus() if self._use_portal else None
        if bus is None or not bus.isConnected():
            self._fallback(url)
            return
        call = bus.asyncCall(portal_message(to, subject, body, parent_window))
        w = QDBusPendingCallWatcher(call, self)
        self._watchers.add(w)
        w.finished.connect(lambda w=w, url=url: self._portal_done(w, url))

    def _portal_done(self, w: QDBusPendingCallWatcher, url: str) -> None:
        self._watchers.discard(w)
        err = w.isError()
        w.deleteLater()
        if err:
            self._fallback(url)
        else:
            self.finished.emit(True, "portal")

    def _fallback(self, url: str) -> None:
        if self._launch(url):
            self.finished.emit(True, "xdg-open")
        else:
            self.finished.emit(False, tr("没有找到能打开邮件的程序（xdg-open）"))
