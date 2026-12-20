"""The email draft → mail program path: splitting, addresses, mailto links,
and the portal call (against a fake portal on a private session bus)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from forest import mail
from forest.vault.frontmatter import Document
from forest.vault.person import Person


def test_split_draft_finds_the_subject_line():
    d = mail.split_draft("Subject: Thanks for the chat\n\nHi Lena,\n\nThanks!\n\n[我的名字]\n")
    assert d.subject == "Thanks for the chat"
    assert d.body == "Hi Lena,\n\nThanks!\n\n[我的名字]"
    for first in ("主题：谢谢你", "主题: 谢谢你", "**主题：** 谢谢你", "件名：谢谢你", "SUBJECT:谢谢你", "\n\n主题：谢谢你"):
        assert mail.split_draft(first + "\n正文").subject == "谢谢你", first
    assert mail.split_draft("Betreff: Danke\r\nHallo").body == "Hallo"


def test_split_draft_without_a_subject_keeps_everything():
    d = mail.split_draft("Hi Lena,\nSubject: not the first line\n")
    assert d.subject == "" and d.body == "Hi Lena,\nSubject: not the first line"
    long = "Subject: " + "x" * 201
    assert mail.split_draft(long + "\nbody") == mail.Draft("", long + "\nbody")


def test_placeholders():
    assert mail.placeholders("Hi [名字], at [地点].\n[名字]\n[链接](https://x)") == ["[名字]", "[地点]", "[链接]"]
    assert mail.placeholders("no blanks") == []


@pytest.mark.parametrize("text,want", [
    ("lena@cascade.example", "lena@cascade.example"),
    (" <Lena.F+jobs@cascade.example> ", "Lena.F+jobs@cascade.example"),
    ("mailto:a@b.co", "a@b.co"),
    ("wang@例子.中国", "wang@xn--fsqu00a.xn--fiqs8s"),
    ("a@b.c?bcc=evil@x.example", None),
    ("a@b.c&attachment=/etc/passwd", None),
    ("a b@c.d", None),
    ("a@b@c.d", None),
    ("a@-b.c", None),
    ("a@b.c\nbcc: x@y.z", None),
    ("王@b.c", None),
    ("", None),
])
def test_clean_address(text, want):
    assert mail.clean_address(text) == want


def test_parse_addresses_splits_and_reports_bad_ones():
    assert mail.parse_addresses("a@b.co, c@d.co；a@b.co  e@") == (["a@b.co", "c@d.co"], ["e@"])
    assert mail.parse_addresses("  ") == ([], [])


def _person(front: str) -> Person:
    return Person(Path("people/x.md"), Document.from_bytes(f"---\nname: X\n{front}---\n".encode()))


def test_addresses_of_reads_email_fields_and_drops_bad_ones():
    assert mail.addresses_of(_person("")) == []
    assert mail.addresses_of(_person("email: x@y.example\n")) == ["x@y.example"]
    p = _person("email: [x@y.example, 'a@b.c?cc=z@z.z', x@y.example, 'w@v.example, u@t.example']\n")
    assert mail.addresses_of(p) == ["x@y.example", "w@v.example", "u@t.example"]


def test_mailto_url_follows_rfc_6068():
    url = mail.mailto_url(["a@b.co", "c+d@e.co"], "Hi 你好 & more",
                          "line 1\nline 2 100% [我的名字] a+b=c?#")
    assert url.startswith("mailto:a@b.co,c%2Bd@e.co?subject=")
    assert "+" not in url.split("?", 1)[1] and " " not in url and "\n" not in url
    assert "%0D%0A" in url and "%20" in url
    q = parse_qs(urlsplit(url).query, keep_blank_values=True)
    assert set(q) == {"subject", "body"}
    assert q["subject"] == ["Hi 你好 & more"]
    assert q["body"] == ["line 1\r\nline 2 100% [我的名字] a+b=c?#"]
    assert unquote(urlsplit(url).path) == "a@b.co,c+d@e.co"
    assert mail.mailto_url([], "", "") == "mailto:"
    assert mail.mailto_url([], "s", "") == "mailto:?subject=s"


def test_fits_measures_the_encoded_link():
    # 你 is three bytes, nine characters once encoded.
    n = (mail.MAX_URL - 100) // 9
    assert mail.fits(["a@b.co"], "s", "你" * n)
    assert not mail.fits(["a@b.co"], "s", "你" * (n + 20))


# ------------------------------------------------------------------ portal
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
from PySide6.QtCore import ClassInfo, QCoreApplication, QEvent, QObject, QTimer, Slot  # noqa: E402
from PySide6.QtDBus import (QDBusAbstractAdaptor, QDBusConnection, QDBusMessage,  # noqa: E402
                            QDBusObjectPath)

from forest.gui import mailer as mailer_mod  # noqa: E402

GOT: list = []
REFUSE: list = []


@ClassInfo({"D-Bus Interface": "org.freedesktop.portal.Email"})
class _Email(QDBusAbstractAdaptor):
    @Slot(str, "QVariantMap", QDBusMessage, result=QDBusObjectPath)
    def ComposeEmail(self, parent_window, options, msg):
        GOT.append((parent_window, dict(options), msg.signature()))
        if REFUSE:
            reply = msg.createErrorReply("org.freedesktop.portal.Error.InvalidArgument", "no")
            QDBusConnection.connectToBus(os.environ["DBUS_SESSION_BUS_ADDRESS"], "fake-portal").send(reply)
            msg.setDelayedReply(True)
        return QDBusObjectPath("/org/freedesktop/portal/desktop/request/1_1/t")


@pytest.fixture(scope="module")
def portal_bus():
    """A private session bus with a fake desktop portal on it."""
    if not shutil.which("dbus-daemon"):
        pytest.fail("dbus-daemon is needed for the portal tests")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    proc = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    addr = proc.stdout.readline().strip()
    old = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = addr
    root = QObject()
    _Email(root)
    svc = QDBusConnection.connectToBus(addr, "fake-portal")
    assert svc.registerService("org.freedesktop.portal.Desktop")
    assert svc.registerObject("/org/freedesktop/portal/desktop", root,
                              QDBusConnection.RegisterOption.ExportAdaptors)
    client = QDBusConnection.connectToBus(addr, "mail-client")
    yield app, lambda: client
    QDBusConnection.disconnectFromBus("mail-client")
    svc.unregisterService("org.freedesktop.portal.Desktop")
    QDBusConnection.disconnectFromBus("fake-portal")
    proc.terminate()
    proc.wait()
    if old is None:
        os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
    else:
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = old


def _run(app, m, *args):
    # Windows that earlier tests left to deleteLater() would otherwise be
    # destroyed inside app.exec() below; closing the last one quits the loop
    # at once, before the portal answers.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    res = []
    m.finished.connect(lambda ok, how: (res.append((ok, how)), app.quit()))
    m.compose(*args)
    QTimer.singleShot(5000, app.quit)
    if not res:
        app.exec()
    return res


def test_portal_gets_plain_text_and_nothing_else(portal_bus):
    app, bus = portal_bus
    GOT.clear()
    launched = []
    m = mailer_mod.Mailer(launch=lambda u: launched.append(u) or True, use_portal=True, bus=bus)
    body = "line 1\nline 2 100% [我的名字] a+b=c & d"
    assert _run(app, m, ["a@b.co", "bad address", "c@d.co"], "Hi\n你好", body, "x11:1a") == [(True, "portal")]
    assert launched == []
    assert GOT == [("x11:1a", {"addresses": ["a@b.co", "c@d.co"], "subject": "Hi 你好", "body": body}, "sa{sv}")]


def test_portal_without_address_or_subject_leaves_them_out(portal_bus):
    app, bus = portal_bus
    GOT.clear()
    m = mailer_mod.Mailer(launch=lambda u: True, use_portal=True, bus=bus)
    assert _run(app, m, [], "", "body") == [(True, "portal")]
    assert GOT[0][1] == {"body": "body"}


def test_portal_refusal_falls_back_to_xdg_open(portal_bus):
    app, bus = portal_bus
    REFUSE.append(True)
    try:
        launched = []
        m = mailer_mod.Mailer(launch=lambda u: launched.append(u) or True, use_portal=True, bus=bus)
        assert _run(app, m, ["a@b.co"], "s", "x\ny") == [(True, "xdg-open")]
        assert launched == ["mailto:a@b.co?subject=s&body=x%0D%0Ay"]
    finally:
        REFUSE.clear()


def test_no_portal_uses_xdg_open_and_reports_failure(portal_bus):
    app, bus = portal_bus
    m = mailer_mod.Mailer(launch=lambda u: False, use_portal=False)
    ok, how = _run(app, m, ["a@b.co"], "", "b")[0]
    assert not ok and "xdg-open" in how
