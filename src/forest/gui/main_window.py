"""Main window: library, people list with search and tag filter, editor."""

from __future__ import annotations

from html import escape

import datetime as dt
import difflib
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (QEvent, QFileSystemWatcher, QObject, QPointF, QRect, QRectF, QSize,
                            QStandardPaths, Qt, QTimer)
from PySide6.QtGui import (QAccessible, QAccessibleEvent, QAction, QActionGroup, QColor, QIcon,
                           QIconEngine, QKeySequence, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget,
)

from .. import today as today_mod
from .. import settings as settings_mod
from .. import bundle, relaunch, uninstall
from .. import vaultcrypt
from .. import __version__
from .. import contacts_import
from .. import i18n
from ..i18n import tr, tr_noop, trn
from ..search.filter import all_tags, filter_people
from ..vault import ConflictError, Library, ReadOnlyError
from ..vault.frontmatter import Document, FrontmatterError
from .storage import StorageActions, IdleLock, confirm
from .capture_page import CapturePage
from ..vault import trash
from ..vault.body import CANCELLED, BodyError
from ..vault.person import BadField, Person
from .dialogs import Prompter
from .app_icon import app_icon
from . import import_dialog
from .avatars import AvatarError, AvatarStore, encode, load_source
from . import theme
from .editor import PersonEditor
from .people import DETAIL_ROLE, STEM_ROLE, PersonDelegate, detail_line
from . import today_view as tv
from .today_view import TodayPage
from .llm_control import ModelController
from .model_page import ModelPage
from .settings_window import SettingsWindow
from .vault_dialogs import VaultPrompter
from .assistant import AssistantController
from .assistant_page import AssistantPage

ALL_TAGS = tr_noop("全部标签")

# View › 隐藏边栏: below this window width the sidebar hides by itself, and
# it comes back once the window is this much wider again.
SIDEBAR_COLLAPSE = 860
SIDEBAR_EXPAND = 940


IMPORT_ERRORS = {
    "unreadable": tr_noop("打不开这个文件，请检查权限。"),
    "not-file": tr_noop("这不是一个普通文件。"),
    "too-large": tr_noop("文件太大了（最多 64 MB）。"),
    "encoding": tr_noop("读不出文件的文字编码。请另存为 UTF-8 再试。"),
    "format": tr_noop("这不像是通讯录导出的 vCard 或 CSV 文件，或者文件已损坏（比如引号没有配对）。"),
    "empty": tr_noop("文件里没有可导入的联系人。"),
}


def _breakable(path: Path) -> str:
    """A path that a word-wrapped label may break after each "/"."""
    return str(path).replace("/", "/\u200b")


def not_a_library_text(lib: Library) -> str:
    """Why ``lib.root`` cannot be opened, for the 不是库目录 message."""
    root, people = lib.root, lib.people_dir
    where = tr("你选的是：{root}", root=_breakable(root))
    if not root.is_dir():
        return tr("找不到这个文件夹，可能已经被移走或删掉了。\n\n{where}", where=where)
    if people.is_symlink():
        return (tr("这里的 people 是软链接。为了不读到库以外的文件，Forest 只打开真实的 people 文件夹。请把它换成真正的文件夹再打开。\n\n{where}", where=where))
    if people.exists() and not people.is_dir():
        return tr("这里的 people 不是文件夹。\n\n{where}", where=where)
    return tr("请选择里面有 people 文件夹的那个目录。\n\n{where}", where=where)


def _label(text: str, name: str) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setText(text)
    lab.setObjectName(name)
    return lab


def _keys(standard: QKeySequence.StandardKey, *fallback: str) -> list[QKeySequence]:
    """The platform's keys for a standard command, or the usual Linux desktop
    keys where the platform theme names none (offscreen, some window managers)."""
    keys = QKeySequence.keyBindings(standard)
    return keys or [QKeySequence(k) for k in fallback]


def _home_short(path: Path) -> str:
    """A folder for display: ~ for the home folder, as file managers show it."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix() if path != Path.home() else "~"
    except ValueError:
        return str(path)


def recent_labels(paths: list[str]) -> list[str]:
    """HIG Open Recent: name the folders people recognise, not their paths.  A
    name that occurs twice gets its parent folder, so the two can be told apart."""
    names = [Path(p).name or p for p in paths]
    out = []
    for p, name in zip(paths, names):
        if names.count(name) > 1:
            name = f"{name} — {_home_short(Path(p).parent)}"
        out.append(name)
    return out


class _GlyphEngine(QIconEngine):
    """A small line icon drawn in the current palette each time it is shown,
    so it follows light and dark appearance (the search field's magnifier)."""

    def __init__(self, symbol: str):
        super().__init__()
        self.symbol = symbol

    def clone(self):
        return _GlyphEngine(self.symbol)

    def paint(self, painter, rect, mode, state):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.current().secondary), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        r = QRectF(rect)
        s = min(r.width(), r.height())
        c = r.center()
        rad = s * 0.28
        lens = QPointF(c.x() - s * 0.08, c.y() - s * 0.08)
        painter.drawEllipse(lens, rad, rad)
        painter.drawLine(QPointF(lens.x() + rad * 0.72, lens.y() + rad * 0.72),
                         QPointF(c.x() + s * 0.36, c.y() + s * 0.36))
        painter.restore()

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, size.width(), size.height()), mode, state)
        p.end()
        return pm


class NoticeBar(QFrame):
    """A notice at the top of the content pane, in place of the old line at
    the bottom of the sidebar (HIG Sidebars: no critical information at the
    bottom).  Plain status fades after a while; a warning stays until it is
    closed (HIG Feedback).  The text wraps, an optional button acts on it
    (撤销, 显示文件), and screen readers hear it as an alert."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("NoticeBar")
        self.setProperty("tone", "info")
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 6, 6, 6)
        h.setSpacing(8)
        self.label = QLabel()
        self.label.setObjectName("NoticeText")
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.action = QPushButton()
        self.action.setObjectName("NoticeAction")
        self.action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action.clicked.connect(self._run)
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("NoticeClose")
        self.close_button.setAccessibleName(tr("关闭提示"))
        self.close_button.setToolTip(tr("关闭提示"))
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.clicked.connect(self.dismiss)
        h.addWidget(self.label, 1)
        h.addWidget(self.action, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dismiss)
        self._callback: Callable[[], object] | None = None
        self.changed: Callable[[], None] = lambda: None
        self.hide()

    def show_notice(self, text: str, ms: int, warning: bool,
                    action: tuple[str, Callable[[], object]] | None) -> None:
        self.label.setText(text)
        self.setProperty("tone", "warning" if warning else "info")
        for w in (self, self.label, self.action, self.close_button):
            w.style().unpolish(w)
            w.style().polish(w)
        self._callback = action[1] if action else None
        self.action.setText(action[0] if action else "")
        self.action.setVisible(action is not None)
        self.setAccessibleName(text)
        self.show()
        self.changed()
        if warning:
            self.timer.stop()
        else:
            self.timer.start(ms)
        QAccessible.updateAccessibility(QAccessibleEvent(self.label, QAccessible.Event.Alert))

    def text(self) -> str:
        return "" if self.isHidden() else self.label.text()

    def dismiss(self) -> None:
        self.timer.stop()
        self._callback = None
        self.label.setText("")
        self.setAccessibleName("")   # the text may name someone
        self.hide()
        self.changed()

    def _run(self) -> None:
        callback = self._callback
        self.dismiss()
        if callback is not None:
            callback()


class _PageStack(QStackedWidget):
    """The content pages.  Only the page on screen sets how narrow the
    window can get: a hidden page (an empty person form in a long English
    layout, say) must not keep the window wider than the page in view needs
    (HIG Layout: adapt to the window's size)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _i: self.updateGeometry())

    def minimumSizeHint(self):
        page = self.currentWidget()
        if page is None:
            return super().minimumSizeHint()
        return page.minimumSizeHint().expandedTo(page.minimumSize())


class _RecentRow(QPushButton):
    """A welcome-page row: a button sized by the two labels inside it."""

    def sizeHint(self):
        return super().sizeHint().expandedTo(self.layout().sizeHint())

    def minimumSizeHint(self):
        return super().minimumSizeHint().expandedTo(self.layout().minimumSize())


class _NavIcon(QWidget):
    """Draw at the active scale and palette, including after appearance changes.
    HIG Sidebars: sidebar icons use the accent colour; an unavailable row's
    icon dims with its text."""

    def __init__(self, symbol: str):
        super().__init__()
        self.symbol = symbol
        self.setFixedSize(22, 22)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.update()
        super().changeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = theme.current()
        row = self.parentWidget()
        if not self.isEnabled():
            colour = t.tertiary
        elif row is not None and row.property("strong"):
            colour = t.accent_text        # on the accent fill of a focused, selected row
        else:
            colour = t.accent
        pen = QPen(QColor(colour), 1.55)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        if self.symbol == "capture":
            path = QPainterPath(QPointF(12, 4))
            path.lineTo(6, 4)
            path.quadTo(3, 4, 3, 7)
            path.lineTo(3, 16)
            path.quadTo(3, 19, 6, 19)
            path.lineTo(15, 19)
            path.quadTo(18, 19, 18, 16)
            path.lineTo(18, 10)
            p.drawPath(path)
            p.drawPolygon([QPointF(8, 14), QPointF(9, 11), QPointF(17, 3),
                           QPointF(19, 5), QPointF(11, 13)])
        elif self.symbol == "chat":
            path = QPainterPath(QPointF(7, 16))
            path.cubicTo(0, 13, 1, 4, 11, 4)
            path.cubicTo(23, 4, 23, 17, 11, 17)
            path.lineTo(6, 19)
            path.closeSubpath()
            p.drawPath(path)
            for x in (7, 11, 15):
                p.drawPoint(QPointF(x, 10.5))
        else:
            p.drawRoundedRect(QRectF(3, 4, 16, 15), 3, 3)
            p.drawLine(3, 9, 19, 9)
            for x in (7, 15):
                p.drawLine(x, 2, x, 6)
            p.drawPolyline([QPointF(8, 13), QPointF(10, 15), QPointF(14, 11.5)])
        p.end()


class NavRow(QPushButton):
    """A sidebar entry with a count on the right, like a smart list."""

    def __init__(self, text: str, parent=None, icon: str = "check"):
        super().__init__(parent)
        self.setAccessibleName(text)
        self.setObjectName("NavRow")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 0, 12, 0)
        h.setSpacing(9)
        self.text_label = _label(text, "NavText")
        self.badge = _label("", "NavBadge")
        self.nav_icon = _NavIcon(icon)
        h.addWidget(self.nav_icon)
        h.addWidget(self.text_label)
        h.addStretch(1)
        h.addWidget(self.badge)
        self.toggled.connect(self._restyle)
        self._restyle()

    # HIG Focus and selection: a list shows keyboard focus as an accent
    # highlight on the selected row, not as a ring around it.
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._restyle()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._restyle()

    def set_count(self, n: int) -> None:
        self.badge.setText(str(n) if n else "")
        # The badge is part of what a screen reader says for the row.
        text = self.text_label.text()
        self.setAccessibleName(trn("{name}，{n} 项待处理", n, name=text) if n else text)

    def _restyle(self, *_):
        on = self.isChecked()
        strong = on and self.hasFocus()
        for w in (self, self.text_label, self.badge):
            w.setProperty("on", on)
            w.setProperty("strong", strong)
            w.style().unpolish(w)
            w.style().polish(w)
        self.nav_icon.update()


class MainWindow(StorageActions, QMainWindow):
    def __init__(self, settings: settings_mod.Settings, settings_path: Path | None = None,
                 prompter: Prompter | None = None,
                 today: Callable[[], dt.date] = dt.date.today):
        super().__init__()
        self.settings = settings
        self.settings_path = settings_path
        self.prompter = prompter or Prompter()
        self.vault_prompts = VaultPrompter()      # encrypted export / import dialogs
        self.today = today
        # 设置 › 通用 › 界面语言 › 现在重启: the command to run after this window has
        # closed (read by __main__), and where it comes from (tests replace it).
        self.restart_command: list[str] | None = None
        self.relaunch_command: Callable[[], list[str] | None] = relaunch.command
        self.library: Library | None = None
        self.people: dict[str, Person] = {}
        self.scan_errors: list[tuple[Path, str]] = []
        self.current: Person | None = None
        self._switching = False
        self.view = "reminders"           # what to show when nobody is selected (今天)
        self.reminders: today_mod.Today | None = None
        # The last change made from 今天, so it can be taken back:
        # (path, the bytes before, the hash of what was written).
        self._today_undo: tuple[Path, bytes, str] | None = None
        self._reminders_day: dt.date | None = None
        self.appimage: Path | None = bundle.appimage()   # the AppImage file, when run from one
        self._settings_window: SettingsWindow | None = None   # 设置…, made on first use

        self.setWindowTitle("Forest")
        self.resize(1200, 800)

        # ---- sidebar: 提醒 and 助手, then the 联系人 group (title, search, tag filter, list)
        self.search = QLineEdit()
        self.search.setObjectName("SearchField")
        # HIG Search fields: a magnifier, a clear button, and placeholder text
        # that says what is searched.
        self.search.setPlaceholderText(tr("搜索联系人"))
        self.search.setAccessibleName(tr("搜索联系人"))
        self.search.setToolTip(tr("匹配姓名、别名、文件名和正文"))
        self.search.setAccessibleDescription(self.search.toolTip())
        self.search.setClearButtonEnabled(True)
        self.search.addAction(QIcon(_GlyphEngine("search")), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._refill_list)
        self.search.installEventFilter(self)
        self.tag_filter = QComboBox()
        self.tag_filter.setObjectName("TagFilter")
        self.tag_filter.setAccessibleName(tr("按标签筛选"))
        self.tag_filter.setToolTip(tr("按标签筛选"))
        # Scrolling past it must not change the filter.
        self.tag_filter.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # As wide as its text, so the caret sits next to it (HIG Pop-up buttons).
        self.tag_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.tag_filter.installEventFilter(self)
        self.tag_filter.addItem(tr(ALL_TAGS))
        self.tag_filter.currentIndexChanged.connect(self._refill_list)
        self.list = QListWidget()
        self.list.setObjectName("PeopleList")
        self.list.setAccessibleName(tr("联系人"))
        self.avatars = AvatarStore()
        self.list.setItemDelegate(PersonDelegate(self.list, avatar=self.avatars.image))
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._on_select)
        self.list.installEventFilter(self)
        # HIG Feedback: say why the list is empty instead of leaving it blank.
        self.no_match = _label("", "NoMatch")
        self.no_match.setWordWrap(True)
        self.no_match.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        nm = QVBoxLayout(self.list.viewport())
        nm.setContentsMargins(12, 18, 12, 0)
        nm.addWidget(self.no_match)
        nm.addStretch(1)
        self.no_match.hide()
        self.count_label = _label("", "SidebarFooter")
        self.btn_add = QPushButton("+")
        self.btn_add.setObjectName("AddButton")
        self.btn_add.setToolTip(tr("新建联系人"))
        self.btn_add.setAccessibleName(self.btn_add.toolTip())
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self.action_new_person)
        self.sidebar_title = _label(tr("联系人"), "SidebarTitle")
        self.nav_reminders = NavRow(tr("今天"))
        self.nav_reminders.setToolTip(tr("今天要联系的人、即将到来的日子和待办事项"))
        self.nav_reminders.clicked.connect(lambda _=False: self.show_reminders())
        self.models = ModelController(self.settings, self.prompter, lambda: self,
                                      save_settings=self._save_settings)
        self.assistant = AssistantController(self.models)
        self._assistant_autostarted = False
        self._uninstalled = False
        self.nav_capture = NavRow(tr("速记"), icon="capture")
        self.nav_capture.clicked.connect(lambda: self.show_capture())
        self.nav_assistant = NavRow(tr("助手"), icon="chat")
        self.nav_assistant.setToolTip(tr("根据笔记问答、起草消息、想想下次聊什么"))
        self.nav_assistant.clicked.connect(lambda _=False: self.show_assistant())

        left = QWidget()
        self.sidebar = left
        left.setObjectName("Sidebar")
        left.setMinimumWidth(240)
        left.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 16, 12, 10)
        ll.setSpacing(8)
        # 今天 and 助手 are pages of their own, so they sit above the 联系人
        # group; everything under the 联系人 heading is about contacts.
        ll.addWidget(self.nav_reminders)
        ll.addWidget(self.nav_capture)
        ll.addWidget(self.nav_assistant)
        ll.addSpacing(12)
        head = QHBoxLayout()
        head.setContentsMargins(6, 0, 0, 0)
        head.addWidget(self.sidebar_title)
        head.addStretch(1)
        head.addWidget(self.btn_add)
        ll.addLayout(head)
        ll.addWidget(self.search)
        ll.addWidget(self.tag_filter, 0, Qt.AlignmentFlag.AlignLeft)
        ll.addWidget(self.list, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(8, 0, 0, 0)
        foot.addWidget(self.count_label, 1)
        self.count_label.setWordWrap(True)
        ll.addLayout(foot)

        # ---- content: notices and the external-change bar, then the page
        self.notice = NoticeBar()
        self.notice.changed = self._update_banners
        self.ext_bar = QFrame()
        self.ext_bar.setObjectName("Banner")
        eb = QHBoxLayout(self.ext_bar)
        eb.setContentsMargins(14, 6, 8, 6)
        self.ext_label = QLabel(tr("这个文件在别处被修改了。"))
        self.ext_reload = QPushButton(tr("重新加载"))
        self.ext_reload.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ext_reload.clicked.connect(self.reload_current)
        eb.addWidget(self.ext_label, 1)
        eb.addWidget(self.ext_reload)
        self.ext_bar.hide()
        ext_wrap = QWidget()
        ew = QVBoxLayout(ext_wrap)
        ew.setContentsMargins(28, 14, 28, 0)
        ew.setSpacing(8)
        ew.addWidget(self.notice)
        ew.addWidget(self.ext_bar)

        self.editor = PersonEditor(confirm_link=lambda url: self.prompter.confirm_link(self, url),
                                   today=today)
        self.editor.due_days = lambda: self.settings.due_days
        self.editor.ask_important_date = lambda today, current: self.prompter.important_date(self, today, current)
        self.editor.edited.connect(self._update_title)
        self.editor.message.connect(lambda m: self.notify(m, 8000))
        self.editor.btn_contact.clicked.connect(self.action_contact)
        self.editor.btn_exchange.clicked.connect(self.action_exchange)
        self.editor.exchange_edit_requested.connect(self.action_edit_exchange)
        self.editor.btn_save.clicked.connect(self.save_current)
        self.editor.btn_delete.clicked.connect(self.move_to_trash)
        self.editor.avatar_image = self.avatars.image
        self.editor.avatar_clicked.connect(self._avatar_menu)
        self.editor.add_field_requested.connect(self.action_add_field)

        # The welcome page (no library), a library with nobody in it, and
        # "pick someone".  HIG Writing: blank screens give the next step as a
        # button, not as a description of where to click.
        self.empty = QWidget()
        self.empty.setObjectName("EmptyPage")
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(28, 0, 28, 0)
        ev.addStretch(1)
        self.empty_icon = QLabel()
        self.empty_icon.setObjectName("EmptyIcon")
        icon = app_icon()
        if not icon.isNull():
            self.empty_icon.setPixmap(icon.pixmap(64, 64))
        self.empty_icon.setFixedSize(64, 64)
        self.empty_icon.setScaledContents(True)
        ev.addWidget(self.empty_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        ev.addSpacing(12)
        self.empty_title = _label("", "EmptyTitle")
        self.empty_text = _label("", "EmptyText")
        self.empty_note = _label("", "EmptyNote")
        for w in (self.empty_title, self.empty_text, self.empty_note):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            w.setWordWrap(True)
            ev.addWidget(w)
        self.empty_note.hide()
        ev.addSpacing(14)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        self.empty_secondary = QPushButton()
        self.empty_secondary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_secondary.clicked.connect(lambda: self._empty_actions[1]())
        self.empty_button = QPushButton()
        self.empty_button.setProperty("primary", True)
        self.empty_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_button.clicked.connect(lambda: self._empty_actions[0]())
        # Primary on the trailing side, as in every Forest dialog.
        row.addWidget(self.empty_secondary)
        row.addWidget(self.empty_button)
        row.addStretch(1)
        ev.addLayout(row)
        self.empty_link = QPushButton(tr("导入加密副本…"))
        self.empty_link.setProperty("flat", True)
        self.empty_link.setObjectName("EmptyLink")
        self.empty_link.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_link.clicked.connect(lambda: self.action_import())
        ev.addSpacing(4)
        ev.addWidget(self.empty_link, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_recent_title = _label(tr("最近打开"), "EmptyRecentTitle")
        self.empty_recent = QWidget()
        self.empty_recent.setObjectName("EmptyRecent")
        self.empty_recent.setMaximumWidth(420)
        self.empty_recent_lay = QVBoxLayout(self.empty_recent)
        self.empty_recent_lay.setContentsMargins(0, 0, 0, 0)
        self.empty_recent_lay.setSpacing(2)
        ev.addSpacing(22)
        ev.addWidget(self.empty_recent_title, 0, Qt.AlignmentFlag.AlignHCenter)
        ev.addWidget(self.empty_recent, 0, Qt.AlignmentFlag.AlignHCenter)
        ev.addStretch(2)
        self._empty_actions: tuple[Callable[[], object], Callable[[], object]] = (lambda: None, lambda: None)
        self._empty_mode = ""
        self._missing_note = ""

        self.reminders_page = TodayPage()
        self.reminders_page.avatar = self.avatars.image
        self.reminders_page.open_person.connect(self.open_person)
        self.reminders_page.settings_requested.connect(self.action_reminder_settings)
        self.reminders_page.act.connect(self.today_action)
        self.reminders_page.undo_requested.connect(self.undo_today)
        self.reminders_page.find_person_requested.connect(self.focus_search)

        self.content = _PageStack()
        self.content.addWidget(self.empty)
        self.content.addWidget(self.editor)
        self.content.addWidget(self.reminders_page)
        self.assistant_page = AssistantPage(self.assistant, self.models, prompter=self.prompter)
        self.assistant_page.open_model_page.connect(self.show_model)
        self.assistant_page.record_contact.connect(self.log_contact_from_assistant)
        self.content.addWidget(self.assistant_page)
        self.capture_page = CapturePage(self)
        self.content.addWidget(self.capture_page)
        right = QWidget()
        right.setObjectName("Content")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(ext_wrap)
        rl.addWidget(self.content, 1)
        self.ext_wrap = ext_wrap
        ext_wrap.setVisible(False)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 1010])
        self.setCentralWidget(split)
        self.split = split
        self.statusBar().hide()
        # View › 隐藏边栏: hidden by the user, or for want of room (HIG Sidebars,
        # macOS: hide and reveal it as the window resizes).
        self._sidebar_user_hidden = False
        self._sidebar_auto_hidden = False
        self._sidebar_pinned = False
        # Undo for 移到回收站 (HIG Alerts: no alert for an undoable action).
        self._trash_undo: tuple[Library, object, str, str] | None = None
        self._shown_scan_errors: list[tuple[Path, str]] = []

        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(self._on_dir_changed)
        self.watcher.fileChanged.connect(lambda _p: self.check_external())
        self._rescan_timer = QTimer(self)
        self._rescan_timer.setSingleShot(True)
        self._rescan_timer.setInterval(300)
        self._rescan_timer.timeout.connect(self.rescan)
        self._calendar_timer = QTimer(self)
        self._calendar_timer.setInterval(60_000)
        self._calendar_timer.timeout.connect(self._check_calendar_day)
        self._calendar_timer.start()

        self.idle_lock = IdleLock(self)
        self._build_menu()
        self._update_title()

    # ---------------------------------------------------------------- menu
    def _action(self, text: str, slot, keys=(), menu: QMenu | None = None, tip: str = "") -> QAction:
        a = QAction(text, self)
        a.triggered.connect(lambda _=False: slot())
        if keys:
            a.setShortcuts(list(keys))
        if tip:
            a.setStatusTip(tip)
        if menu is not None:
            menu.addAction(a)
        return a

    def _build_menu(self) -> None:
        """HIG The menu bar: every command is in a menu, with its shortcut,
        in the standard order: 库 (File), 编辑, 显示, 联系人, 窗口, 帮助.  设置… is
        in 库, as Linux has no app menu."""
        bar = self.menuBar()
        m = bar.addMenu(tr("库"))
        m.setToolTipsVisible(True)
        self.act_new = self._action(tr("新建联系人…"), self.action_new_person,
                                    _keys(QKeySequence.StandardKey.New, "Ctrl+N"), m)
        # StorageActions builds 新建库/加密库, 复制, 锁定, 修改密码 and 导出明文;
        # they are placed here in groups (HIG Menus: related commands together).
        held = QMenu(self)
        self.storage_menu(held)
        self._storage_holder = held
        special = {self.act_convert, *self.private_actions}
        for a in held.actions():
            if a not in special and not a.isSeparator():
                m.addAction(a)
        m.addSeparator()
        self.act_open = self._action(tr("打开库…"), self.action_open_library,
                                     _keys(QKeySequence.StandardKey.Open, "Ctrl+O"), m)
        self.recent_menu = m.addMenu(tr("最近打开"))
        self.recent_menu.setToolTipsVisible(True)
        m.addSeparator()
        self.act_import_contacts = self._action(tr("导入通讯录…"), self.action_import_contacts, menu=m)
        self.act_import = self._action(tr("导入加密副本…"), self.action_import, menu=m)
        self.act_export = self._action(tr("导出加密副本…"), self.action_export, menu=m)
        lock, change_password, export_plain = self.private_actions
        m.addAction(export_plain)
        m.addSeparator()
        m.addAction(self.act_convert)
        m.addAction(lock)
        m.addAction(change_password)
        m.addSeparator()
        self.act_bin = self._action(tr("回收站…"), self.open_trash, menu=m)
        m.addSeparator()
        # ---- Settings (settings-model area).  Linux has no app menu, so the
        # app-level commands sit here above 退出 (HIG The menu bar): 设置…
        # (HIG Keyboards: Ctrl+,) opens the one Settings window, which holds
        # language, font, reminders, the local model and the app menu entry.
        self.act_settings = self._action(tr("设置…"), self.open_settings,
                                         _keys(QKeySequence.StandardKey.Preferences, "Ctrl+,"), m)
        self.act_settings.setMenuRole(QAction.MenuRole.PreferencesRole)
        self.act_uninstall = self._action(tr("卸载 Forest…"), self.action_uninstall, menu=m)
        m.addSeparator()
        self.act_quit = self._action(tr("退出 Forest"), self.close,
                                     _keys(QKeySequence.StandardKey.Quit, "Ctrl+Q"), m)
        self.act_quit.setMenuRole(QAction.MenuRole.QuitRole)

        self._build_edit_menu(bar.addMenu(tr("编辑")))
        self._build_view_menu(bar.addMenu(tr("显示")))
        self._build_contact_menu(bar.addMenu(tr("联系人")))
        self._build_window_menu(bar.addMenu(tr("窗口")))
        h = bar.addMenu(tr("帮助"))
        self.act_about = self._action(tr("关于 Forest"), self.action_about, menu=h)
        self.act_about.setMenuRole(QAction.MenuRole.AboutRole)
        self._rebuild_recent()
        self._update_actions()

    def _build_edit_menu(self, e: QMenu) -> None:
        """Undo, Cut, Copy, Paste and Select All act on the focused text field
        (HIG The menu bar, Edit menu).  A field handles its own keys first, so
        these shortcuts only act where no field takes them."""
        self.edit_menu = e
        self.act_undo = self._action(tr("撤销"), lambda: self._edit("undo"),
                                     _keys(QKeySequence.StandardKey.Undo, "Ctrl+Z"), e)
        self.act_redo = self._action(tr("重做"), lambda: self._edit("redo"),
                                     _keys(QKeySequence.StandardKey.Redo, "Ctrl+Shift+Z"), e)
        e.addSeparator()
        self.act_cut = self._action(tr("剪切"), lambda: self._edit("cut"),
                                    _keys(QKeySequence.StandardKey.Cut, "Ctrl+X"), e)
        self.act_copy = self._action(tr("拷贝"), lambda: self._edit("copy"),
                                     _keys(QKeySequence.StandardKey.Copy, "Ctrl+C"), e)
        self.act_paste = self._action(tr("粘贴"), lambda: self._edit("paste"),
                                      _keys(QKeySequence.StandardKey.Paste, "Ctrl+V"), e)
        self.act_select_all = self._action(tr("全选"), lambda: self._edit("selectAll"),
                                           _keys(QKeySequence.StandardKey.SelectAll, "Ctrl+A"), e)
        e.addSeparator()
        self.act_find = self._action(tr("查找联系人"), self.focus_search,
                                     _keys(QKeySequence.StandardKey.Find, "Ctrl+F"), e)
        self.edit_actions = {"undo": self.act_undo, "redo": self.act_redo, "cut": self.act_cut,
                             "copy": self.act_copy, "paste": self.act_paste,
                             "selectAll": self.act_select_all}
        e.aboutToShow.connect(self._update_edit_actions)
        e.aboutToHide.connect(self._enable_edit_actions)

    def _build_view_menu(self, v: QMenu) -> None:
        """HIG: provide a View menu; the pages, with Ctrl+1/2/3 and Ctrl+R."""
        self.view_menu = v
        group = QActionGroup(self)
        group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        self.act_reminders = self._action(tr("今天"), self.show_reminders,
                                          [QKeySequence("Ctrl+1"), QKeySequence("Ctrl+R")], v)
        self.act_capture = self._action(tr("速记"), self.show_capture, [QKeySequence("Ctrl+2")], v)
        self.act_assistant = self._action(tr("助手"), self.show_assistant, [QKeySequence("Ctrl+3")], v)
        for a in (self.act_reminders, self.act_capture, self.act_assistant):
            a.setCheckable(True)
            group.addAction(a)
        v.addSeparator()
        self.act_sidebar = self._action(tr("隐藏边栏"), self.toggle_sidebar,
                                        [QKeySequence("Ctrl+Alt+S")], v)
        self.act_next_pane = self._action(tr("移到下一个区域"), self.focus_next_pane,
                                          [QKeySequence("F6")], v)
        self.act_prev_pane = self._action(tr("移到上一个区域"), self.focus_next_pane,
                                          [QKeySequence("Shift+F6")], v)
        v.addSeparator()
        self.act_fullscreen = self._action(tr("进入全屏幕"), self.toggle_fullscreen,
                                           _keys(QKeySequence.StandardKey.FullScreen, "F11"), v)
        v.aboutToShow.connect(self._update_view_actions)

    def _build_contact_menu(self, c: QMenu) -> None:
        """The open contact's commands, also on its page (HIG The menu bar:
        list commands even when they are available elsewhere)."""
        self.contact_menu = c
        self.act_save = self._action(tr("保存"), self.save_current,
                                     _keys(QKeySequence.StandardKey.Save, "Ctrl+S"), c)
        self.act_reload = self._action(tr("还原为已存版本"), self.reload_current, menu=c)
        c.addSeparator()
        self.act_log_contact = self._action(tr("记一次互动…"), self.action_contact, menu=c)
        self.act_log_exchange = self._action(tr("记一次往来…"), self.action_exchange, menu=c)
        self.act_add_field = self._action(tr("添加资料…"), self.action_add_field, menu=c)
        c.addSeparator()
        self.act_choose_avatar = self._action(tr("更换头像…"), self.action_choose_avatar, menu=c)
        self.act_remove_avatar = self._action(tr("移除头像…"), self.action_remove_avatar, menu=c)
        c.addSeparator()
        self.act_trash = self._action(tr("移到回收站"), self.move_to_trash, menu=c)
        c.aboutToShow.connect(self._update_actions)

    def _build_window_menu(self, w: QMenu) -> None:
        """HIG: a Window menu even for an app with one window."""
        self.window_menu = w
        self.act_minimize = self._action(tr("最小化"), self.showMinimized, [QKeySequence("Ctrl+M")], w)
        self.act_zoom = self._action(tr("缩放"), self._toggle_maximized, menu=w)
        w.addSeparator()
        self.act_main_window = self._action("Forest", self._bring_to_front, menu=w)
        self.act_main_window.setCheckable(True)
        w.aboutToShow.connect(lambda: self.act_main_window.setChecked(self.isActiveWindow()))

    # ---- Settings hook (settings-model area) -----------------------------
    def settings_window(self) -> SettingsWindow:
        """The one Settings window (HIG Settings), made on first use and kept."""
        if self._settings_window is None:
            self._settings_window = SettingsWindow(self)
        return self._settings_window

    @property
    def model_page(self) -> ModelPage:
        """The 本地模型 pane of the Settings window."""
        return self.settings_window().model

    def open_settings(self, pane: str | None = None) -> None:
        """库 › 设置… (Ctrl+,): show the Settings window on ``pane``, or on the
        pane shown last, and bring it to the front."""
        self.settings_window().open(pane)

    def action_about(self) -> None:
        self.prompter.info(self, tr("关于 Forest"), tr(
            "Forest {version}\n\n记住身边的人：联系、往来和答应过的事。笔记只存在你自己的电脑上。\n\n"
            "按 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布。", version=__version__))

    def _rebuild_recent(self) -> None:
        """HIG Open Recent: folder names people recognise (the path is in the
        tooltip), and 清除菜单 at the end."""
        self.recent_menu.clear()
        paths = list(self.settings.recent_libraries)
        for path, label in zip(paths, recent_labels(paths)):
            a = QAction(label, self)
            a.setToolTip(path)
            a.setStatusTip(path)
            a.triggered.connect(lambda _=False, path=path: self.open_recent(path))
            self.recent_menu.addAction(a)
        if paths:
            self.recent_menu.addSeparator()
            self.act_clear_recent = self._action(tr("清除菜单"), self.clear_recent, menu=self.recent_menu)
        self.recent_menu.setEnabled(bool(paths))
        self._fill_recent_rows()

    def clear_recent(self) -> None:
        """清除菜单 empties the list (HIG Open Recent); the library to reopen at
        launch is kept, as it is a separate setting."""
        self.settings.recent_libraries = []
        self._save_settings()
        self._rebuild_recent()

    def open_recent(self, path: str) -> bool:
        """A recent library that has gone away (a USB stick not plugged in, a
        moved folder): say so and offer to take it off the list."""
        if Path(path).exists():
            return self.open_library(path)
        name = Path(path).name or path
        choice = self.prompter.choice(self, tr("找不到「{name}」", name=name), tr(
            "这个库可能在没有插上的 U 盘里，或者文件夹已经移走了。\n\n{where}", where=_breakable(Path(path))), [
            # HIG Alerts: the third button on the leading side, Cancel next
            # to the default one.
            ("forget", tr("从列表中移除"), "aside"), ("cancel", tr("取消"), ""),
            ("other", tr("选择其他库…"), "primary")])
        if choice == "forget":
            self.settings.forget_library(path)
            self._save_settings()
            self._rebuild_recent()
            self._update_content()
        elif choice == "other":
            self.action_open_library()
        return False

    def _update_actions(self) -> None:
        has_lib = self.library is not None
        has_person = self.current is not None
        editable = has_person and self.current.read_only_reason is None
        self.act_new.setEnabled(has_lib)
        self.act_bin.setEnabled(has_lib)
        private = has_lib and self.library.encrypted
        self.act_convert.setEnabled(has_lib and not private)
        for action in self.private_actions:
            action.setEnabled(private)
        self.act_export.setEnabled(has_lib)
        self.act_import_contacts.setEnabled(has_lib)
        self.act_save.setEnabled(editable)
        self.act_reload.setEnabled(has_person)
        for a in (self.act_log_contact, self.act_log_exchange, self.act_add_field,
                  self.act_choose_avatar, self.act_trash):
            a.setEnabled(editable)
        self.act_remove_avatar.setEnabled(editable and self.avatars.has(self.current.stem))
        for a in (self.act_reminders, self.act_capture, self.act_assistant):
            a.setEnabled(has_lib)
        self.nav_reminders.setEnabled(has_lib)
        self.nav_capture.setEnabled(has_lib)
        self.nav_assistant.setEnabled(has_lib)
        # HIG Focus and selection: an unavailable item appears inactive.
        for w in (self.btn_add, self.search, self.tag_filter, self.list):
            w.setEnabled(has_lib)
        self.act_find.setEnabled(has_lib)

    # ----------------------------------------------------------- edit menu
    def _edit_target(self):
        w = self.focusWidget()
        if isinstance(w, QAbstractSpinBox):
            w = w.findChild(QLineEdit)
        elif isinstance(w, QComboBox) and w.isEditable():
            w = w.lineEdit()
        return w if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)) else None

    def _edit_state(self) -> dict[str, bool]:
        w = self._edit_target()
        state = dict.fromkeys(("undo", "redo", "cut", "copy", "paste", "selectAll"), False)
        if w is None:
            state["undo"] = self._page_undo() is not None
            return state
        clip = QApplication.clipboard().mimeData()
        can_paste = clip is not None and clip.hasText()
        if isinstance(w, QLineEdit):
            # A password field never hands its text out (no sensitive copies).
            secret = w.echoMode() != QLineEdit.EchoMode.Normal
            writable = not w.isReadOnly()
            state.update(undo=writable and w.isUndoAvailable(), redo=writable and w.isRedoAvailable(),
                         cut=writable and not secret and w.hasSelectedText(),
                         copy=not secret and w.hasSelectedText(), paste=writable and can_paste,
                         selectAll=bool(w.text()))
        else:
            writable = not w.isReadOnly()
            doc = w.document()
            has_sel = w.textCursor().hasSelection()
            state.update(undo=writable and doc.isUndoAvailable(), redo=writable and doc.isRedoAvailable(),
                         cut=writable and has_sel, copy=has_sel, paste=writable and w.canPaste(),
                         selectAll=not doc.isEmpty())
        return state

    def _update_edit_actions(self) -> None:
        for key, on in self._edit_state().items():
            self.edit_actions[key].setEnabled(on)

    def _enable_edit_actions(self) -> None:
        """After the menu closes the keys work again everywhere; _edit()
        checks each time whether there is anything to act on."""
        for a in self.edit_actions.values():
            a.setEnabled(True)

    def _page_undo(self) -> Callable[[], object] | None:
        """撤销 outside a text field: the last delete on the open person's
        page, the last move to the Trash, or the last change made on 今天."""
        editor_undo = getattr(self.editor, "can_undo", None)
        if (self.content.currentWidget() is self.editor and editor_undo is not None
                and editor_undo()):
            return self.editor.undo
        if self._trash_undo is not None and self._trash_undo[0] is self.library:
            return self.undo_trash
        if self._today_undo is not None and self.content.currentWidget() is self.reminders_page:
            return self.undo_today
        return None

    def _edit(self, command: str) -> None:
        w = self._edit_target()
        if w is None:
            undo = self._page_undo() if command == "undo" else None
            if undo is not None:
                undo()
            return
        if not self._edit_state().get(command):
            return
        getattr(w, command)()

    def focus_search(self) -> None:
        """编辑 › 查找联系人 (Ctrl+F): the search field, its text selected."""
        if self.library is None:
            return
        if self.sidebar.isHidden():
            self._set_sidebar(True, by_user=True)
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    # ----------------------------------------------------------- view menu
    def _update_view_actions(self) -> None:
        self.act_sidebar.setText(tr("显示边栏") if self.sidebar.isHidden() else tr("隐藏边栏"))
        self.act_fullscreen.setText(tr("退出全屏幕") if self.isFullScreen() else tr("进入全屏幕"))

    def toggle_sidebar(self) -> None:
        self._set_sidebar(self.sidebar.isHidden(), by_user=True)

    def _set_sidebar(self, show: bool, by_user: bool = False) -> None:
        if by_user:
            self._sidebar_user_hidden = not show
            self._sidebar_auto_hidden = False
            # Shown by hand in a narrow window: keep it until the window widens.
            self._sidebar_pinned = show and self.width() < SIDEBAR_EXPAND
        focus = self.focusWidget()
        if not show and focus is not None and self.sidebar.isAncestorOf(focus):
            self.focus_content()
        self.sidebar.setVisible(show)
        self._update_view_actions()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        w = event.size().width()
        if w >= SIDEBAR_EXPAND:
            self._sidebar_pinned = False
            if self._sidebar_auto_hidden:
                self._sidebar_auto_hidden = False
                self._set_sidebar(True)
        elif (w < SIDEBAR_COLLAPSE and not self.sidebar.isHidden() and not self._sidebar_pinned
              and not self._sidebar_user_hidden):
            self._sidebar_auto_hidden = True
            self._set_sidebar(False)

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self._update_view_actions()

    def _toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    # ---------------------------------------------------- keyboard: panes
    def _first_focusable(self, root: QWidget) -> QWidget | None:
        w = root.nextInFocusChain()
        for _ in range(2000):
            if w is root or w is None:
                break
            if (root.isAncestorOf(w) and w.isVisibleTo(self) and w.isEnabled()
                    and w.focusPolicy() & Qt.FocusPolicy.TabFocus):
                return w
            w = w.nextInFocusChain()
        return None

    def focus_content(self) -> bool:
        """Move keyboard focus into the page beside the sidebar."""
        target = self._first_focusable(self.content.currentWidget())
        if target is None:
            return False
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def focus_sidebar(self) -> bool:
        if self.sidebar.isHidden():
            return False
        if self.list.currentItem() is not None:
            target = self.list
        else:
            target = next((n for n in (self.nav_reminders, self.nav_capture, self.nav_assistant)
                           if n.isChecked() and n.isEnabled()), None)
            target = target or (self.search if self.search.isEnabled() else None)
        if target is None:
            return False
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def focus_next_pane(self) -> None:
        """F6 / Shift+F6, the Linux and Windows way to move between a
        window's areas (HIG Focus and selection: Tab-like moves between
        focus groups such as the sidebar).  With two areas, either key
        moves to the other one."""
        focus = self.focusWidget()
        in_sidebar = focus is not None and self.sidebar.isAncestorOf(focus)
        if in_sidebar or self.sidebar.isHidden():
            if not self.focus_content():
                self.focus_sidebar()
        elif not self.focus_sidebar():
            self.focus_content()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            plain = event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
            if obj is self.search and plain:
                if key == Qt.Key.Key_Escape:
                    if self.search.text():
                        self.search.clear()
                    else:
                        self.list.setFocus(Qt.FocusReason.OtherFocusReason)
                    return True
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.list.count():
                    self.list.setFocus(Qt.FocusReason.OtherFocusReason)
                    if self.list.currentItem() is None:
                        self.list.setCurrentRow(0)
                    return True
            if obj is self.list and plain and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self.current is not None:
                    self.focus_content()
                    return True
        elif event.type() == QEvent.Type.Wheel and obj is self.tag_filter and not self.tag_filter.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(obj, event)

    def action_add_field(self) -> None:
        """「添加资料」: ask for a name and a value, add it under 其他."""
        if self.current is None or self.current.read_only_reason:
            return
        got = self.prompter.add_field(self, self.editor.check_field_name)
        if got:
            err = self.editor.add_field(*got)
            if err:
                self.prompter.info(self, tr("没能添加"), err)

    def _update_title(self) -> None:
        title = "Forest"
        if self.library:
            title += f" — {self.library.root.name}" + (tr(" · 加密库") if self.library.encrypted else "")
        dirty = False
        if self.current:
            dirty = self.editor.has_changes()
            title = f"{'* ' if dirty else ''}{self.current.name} — {title}"
        self.setWindowTitle(title)
        self.editor.set_dirty(dirty)
        self._update_content()

    def _update_content(self) -> None:
        capture = self.current is None and self.view == "capture" and self.library is not None
        self.nav_capture.setChecked(capture)
        self.act_capture.setChecked(capture)
        self.act_reminders.setChecked(False)
        self.act_assistant.setChecked(False)
        if capture:
            self.nav_reminders.setChecked(False)
            self.nav_assistant.setChecked(False)
            self.content.setCurrentWidget(self.capture_page)
            return
        if self.current is not None:
            self.nav_reminders.setChecked(False)
            self.nav_assistant.setChecked(False)
            self.content.setCurrentWidget(self.editor)
            return
        assistant = self.view == "assistant" and self.library is not None
        self.nav_assistant.setChecked(assistant)
        self.act_assistant.setChecked(assistant)
        if assistant:
            self.nav_reminders.setChecked(False)
            self.content.setCurrentWidget(self.assistant_page)
            return
        on_today = self.library is not None and self.view == "reminders"
        self.nav_reminders.setChecked(on_today)
        self.act_reminders.setChecked(on_today)
        # A library with nobody in it opens on its own first step rather
        # than on a page of zeros (HIG Writing: blank screens).
        if on_today and self.reminders is not None and self.people:
            self.content.setCurrentWidget(self.reminders_page)
            return
        if self.library is None:
            self._show_empty("welcome")
        elif not self.people:
            self._show_empty("no-people")
        else:
            self._show_empty("pick")

    def _show_empty(self, mode: str) -> None:
        changed = self._empty_mode != mode or self.content.currentWidget() is not self.empty
        self._empty_mode = mode
        welcome, no_people = mode == "welcome", mode == "no-people"
        self.empty_icon.setVisible(welcome and self.empty_icon.pixmap() is not None
                                   and not self.empty_icon.pixmap().isNull())
        self.empty_link.setVisible(welcome)
        self.empty_note.setText(self._missing_note if welcome else "")
        self.empty_note.setVisible(welcome and bool(self._missing_note))
        if welcome:
            self.empty_title.setText(tr("欢迎使用 Forest"))
            self.empty_text.setText(tr("新建一个库开始记录，或打开已有的库。"))
            self.empty_button.setText(tr("新建库…"))
            self.empty_secondary.setText(tr("打开库…"))
            self._empty_actions = (lambda: self.new_library(False), self.action_open_library)
        elif no_people:
            self.empty_title.setText(tr("这个库里还没有人"))
            self.empty_text.setText(tr("新建第一位联系人，或导入从手机、邮箱导出的通讯录。"))
            self.empty_button.setText(tr("新建联系人…"))
            self.empty_secondary.setText(tr("导入通讯录…"))
            self._empty_actions = (self.action_new_person, self.action_import_contacts)
        else:
            self.empty_title.setText(tr("选择一位联系人"))
            self.empty_text.setText(trn("库里共有 {n} 人。", len(self.people)))
        for b in (self.empty_button, self.empty_secondary):
            b.setVisible(welcome or no_people)
        self._fill_recent_rows()
        self.content.setCurrentWidget(self.empty)
        if changed and (welcome or no_people):
            # HIG Focus: start on the page's main step, not on a control
            # that does nothing yet.
            self.empty_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _fill_recent_rows(self) -> None:
        """The welcome page lists up to five recent libraries (name over its
        folder), so a returning user opens one with a click."""
        while self.empty_recent_lay.count():
            w = self.empty_recent_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        paths = list(self.settings.recent_libraries)[:5] if self._empty_mode == "welcome" else []
        for path in paths:
            row = _RecentRow()
            row.setObjectName("RecentRow")
            row.setProperty("flat", True)
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setToolTip(path)
            name = Path(path).name or path
            where = _home_short(Path(path).parent)
            row.setAccessibleName(tr("打开「{name}」", name=name))
            row.setAccessibleDescription(where)
            lay = QVBoxLayout(row)
            lay.setContentsMargins(12, 5, 12, 5)
            lay.setSpacing(0)
            lay.addWidget(_label(name, "RecentName"))
            lay.addWidget(_label(where, "Hint"))
            row.clicked.connect(lambda _=False, path=path: self.open_recent(path))
            self.empty_recent_lay.addWidget(row)
        self.empty_recent.setVisible(bool(paths))
        self.empty_recent_title.setVisible(bool(paths))

    def notify(self, text: str, ms: int = 5000, *, warning: bool = False,
               action: tuple[str, Callable[[], object]] | None = None) -> None:
        """A notice at the top of the content pane.  Plain status goes after
        ``ms``; a warning (data or privacy at stake) stays until it is closed.
        ``action`` is a (label, callback) button such as 撤销."""
        self.notice.show_notice(text, ms, warning, action)

    def _update_banners(self) -> None:
        self.ext_wrap.setVisible(not self.ext_bar.isHidden() or not self.notice.isHidden())

    def _show_ext(self, on: bool) -> None:
        self.ext_bar.setVisible(on)
        self._update_banners()

    def _save_settings(self) -> bool:
        if self._uninstalled:
            return False
        try:
            settings_mod.save(self.settings, self.settings_path)
        except OSError:
            self.notify(tr("设置没能保存"), 8000, warning=True)
            return False
        return True

    # ------------------------------------------------------------- library
    def action_open_library(self) -> None:
        start = self.settings.library or str(Path.home())
        path = self.prompter.choose_library(self, start)
        if path:
            self.open_library(path)

    def open_library(self, path: str | Path, at_launch: bool = False) -> bool:
        """Open a library.  ``at_launch``: the one remembered from last time,
        which may be on a USB stick that is not plugged in; then the welcome
        page says so instead of an alert before any window (HIG Launching)."""
        if at_launch and not Path(path).expanduser().exists():
            self._missing_note = tr("找不到库「{name}」，可能是 U 盘没有插上，或者文件夹已经移走了。",
                                    name=Path(path).name or str(path))
            self._update_content()
            return False
        if not self._confirm_leave():
            return False
        lib = Library.for_choice(path)
        if self.private_marker(lib.root):
            lib = self.unlock_private(lib.root)
            if lib is None:
                return False
        if not lib.is_library():
            return self._not_a_library(lib)
        return self.activate_library(lib)

    def _not_a_library(self, lib: Library) -> bool:
        """Explain why the folder can't be opened and offer the next step
        (HIG Feedback); an empty folder can become a new library at once."""
        root = lib.root
        empty = root.is_dir() and not root.is_symlink() and not any(root.iterdir())
        # HIG Alerts: the third button on the leading side, Cancel next to
        # the default one.
        choices = [("create", tr("在这里新建库"), "aside")] if empty else []
        choices += [("cancel", tr("取消"), ""), ("other", tr("选择其他文件夹…"), "primary")]
        choice = self.prompter.choice(self, tr("不是库目录"), not_a_library_text(lib), choices)
        if choice == "create":
            return self._create_library_at(root)
        if choice == "other":
            self.action_open_library()
        return False

    def _create_library_at(self, dest: Path) -> bool:
        """新建库 in a folder the user already chose (empty, not a link)."""
        try:
            vaultcrypt.check_destination(dest)
            (dest / "people").mkdir(mode=0o700)
        except (OSError, ValueError, vaultcrypt.VaultError):
            self.prompter.info(self, tr("无法创建库"), tr("请使用独立空目录，检查权限、空间、隐藏文件、链接和加密支持。原库未删除。"))
            return False
        return self.activate_library(Library(dest))

    def activate_library(self, lib):
        if not self.recover_capture(lib):
            return False
        self.capture_page.reset()
        self._today_undo = None
        self._trash_undo = None
        self._missing_note = ""
        self._shown_scan_errors = []
        if self.library is not None:
            self.notice.dismiss()      # a notice may name someone from the last library
        self.reminders_page.hide_undo()
        if self.library and self.library.encrypted and self.library is not lib:
            self.library.lock()
            self.models.stop(wait=True)
        if self.library is None or self.library.root != lib.root or lib.encrypted or self.library.encrypted:
            self.assistant_page.reset()
        self.library = lib
        self.avatars.reset(lib)
        self.search.clear()
        self.tag_filter.setCurrentIndex(0)
        self.idle_lock.arm(lib.encrypted)
        self.editor.preview.asset_reader = lib.read_asset
        self.editor.preview.show_markdown("", None)
        self._rescan_timer.stop()
        try:
            trash.expire(lib)
        except OSError:
            self.notify(tr("回收站清理未完成，请检查权限或重新打开库。"), 15000, warning=True)
        self.current = None
        self.view = "reminders"
        self.editor.set_person(None)
        self._show_ext(False)
        self.settings.remember_library(lib.root)
        self._save_settings()
        self._rebuild_recent()
        self._watch()
        self.rescan()
        return True

    def _watch(self) -> None:
        for paths in (self.watcher.files(), self.watcher.directories()):
            if paths:
                self.watcher.removePaths(paths)
        if self.library and not self.library.encrypted:
            self.watcher.addPath(str(self.library.people_dir))

    def rescan(self) -> None:
        if not self.library:
            return
        result = self.library.scan()
        self.avatars.reset(self.library)
        fresh = {p.stem: p for p in result.people}
        if self.current is not None and self.current.stem in fresh:
            fresh[self.current.stem] = self.current      # keep unsaved edits
        self.people = fresh
        self.scan_errors = result.errors
        if result.errors and result.errors != self._shown_scan_errors:
            # The list of files is in a dialog the keyboard can reach, not
            # only in a tooltip.
            self.notify(trn("{n} 个文件无法打开。", len(result.errors)), warning=True,
                        action=(tr("显示文件"), self.show_scan_errors))
        self._shown_scan_errors = list(result.errors)
        if result.has_temporary_files:
            self.notify(tr("发现未清理的保存临时文件，可能含有未保存的笔记。请检查 people/.forest-*.tmp。"), 15000,
                        warning=True)
        self._refill_tags()
        self._refill_list()
        self.assistant_page.set_people(self.people)
        self.refresh_reminders()
        if self.current is not None and self.current.stem not in fresh:
            self.check_external()
        self._update_actions()
        self._update_title()

    def _on_dir_changed(self, _path: str) -> None:
        self._rescan_timer.start()
        self.check_external()

    def _refill_tags(self) -> None:
        cur = self.tag_filter.currentText()
        self.tag_filter.blockSignals(True)
        self.tag_filter.clear()
        self.tag_filter.addItem(tr(ALL_TAGS))
        tags = all_tags(list(self.people.values()))
        self.tag_filter.addItems(tags)
        idx = self.tag_filter.findText(cur) if cur in tags else 0
        self.tag_filter.setCurrentIndex(max(idx, 0))
        self.tag_filter.blockSignals(False)

    def selected_tag(self) -> str | None:
        t = self.tag_filter.currentText()
        return None if self.tag_filter.currentIndex() <= 0 or not t else t

    def visible_stems(self) -> list[str]:
        return [self.list.item(i).data(STEM_ROLE) for i in range(self.list.count())]

    def _refill_list(self) -> None:
        shown = filter_people(list(self.people.values()), self.search.text(), self.selected_tag())
        self._switching = True
        try:
            self.list.clear()
            for p in shown:
                item = QListWidgetItem(p.name)
                item.setData(STEM_ROLE, p.stem)
                item.setData(DETAIL_ROLE, detail_line(p))
                # The full name and detail, which the row may cut short.
                tip = "\n".join(x for x in (p.name, detail_line(p).strip()) if x)
                item.setToolTip("<qt>" + escape(tip).replace("\n", "<br>") + "</qt>")
                self.list.addItem(item)
                if self.current is not None and p.stem == self.current.stem:
                    self.list.setCurrentItem(item)
        finally:
            self._switching = False
        text = trn("{shown} / {n} 人", len(self.people), shown=len(shown)) if len(shown) != len(self.people) \
            else trn("{n} 人", len(self.people))
        if self.selected_tag():
            text += tr(" · 标签 {tag}", tag=self.selected_tag())
        if self.scan_errors:
            text += trn("，{n} 个文件无法打开", len(self.scan_errors))
            self.count_label.setToolTip("<qt>" + escape("\n".join(tr("{name}（{kind}）", name=p.name, kind=kind) for p, kind in self.scan_errors)) + "</qt>")
        else:
            self.count_label.setToolTip("")
        self.count_label.setText(text)
        query = self.search.text().strip()
        if self.people and not shown:
            self.no_match.setText(tr("没有匹配“{q}”的联系人", q=query) if query
                                  else tr("没有带这个标签的联系人"))
        self.no_match.setVisible(bool(self.people) and not shown)

    def show_scan_errors(self) -> None:
        lines = "\n".join(tr("{name}（{kind}）", name=p.name, kind=kind) for p, kind in self.scan_errors)
        self.prompter.info(self, tr("有文件无法打开"), lines or tr("现在没有打不开的文件。"))

    # ----------------------------------------------------------- selection
    def select(self, stem: str) -> bool:
        for i in range(self.list.count()):
            if self.list.item(i).data(STEM_ROLE) == stem:
                self.list.setCurrentRow(i)
                return self.current is not None and self.current.stem == stem
        return False

    def _on_select(self, item: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if self._switching:
            return
        stem = item.data(STEM_ROLE) if item else None
        if self.current is not None and stem == self.current.stem:
            return
        if not self._confirm_leave():
            self._switching = True
            self.list.setCurrentItem(previous)
            self._switching = False
            return
        if self.current is not None and self.current.stem in self.people:
            # Drop discarded edits: reload that person from disk next time.
            try:
                self.people[self.current.stem] = self.library.load(self.current.path)
            except (OSError, FrontmatterError):
                self.people.pop(self.current.stem, None)
        self.current = self.people.get(stem) if stem else None
        if self.current is not None:
            self._today_undo = None
            self.reminders_page.hide_undo()
        self._show_ext(False)
        self.editor.set_person(self.current)
        self._watch_current()
        self._update_actions()
        self._update_title()

    def _watch_current(self) -> None:
        files = self.watcher.files()
        if files:
            self.watcher.removePaths(files)
        if self.current is not None and not self.library.encrypted and self.current.path.exists():
            self.watcher.addPath(str(self.current.path))

    def _confirm_leave(self) -> bool:
        """Ask about unsaved changes.  True means it is fine to move on."""
        if self.current is None or not self.editor.has_changes():
            return True
        choice = self.prompter.unsaved(self, self.current.name)
        if choice == "save":
            return self.save_current()
        return choice == "discard"

    # --------------------------------------------------------------- saving
    def save_current(self) -> bool:
        p = self.current
        if p is None or self.library is None:
            return False
        bad = self.editor.flush()
        if bad:
            self.prompter.info(self, tr("有字段格式不对"), self.editor.problem_text(bad))
            return False
        while True:
            try:
                wrote = self.library.save(p)
            except OSError:
                self.prompter.info(self, tr("保存失败"), tr("请检查空间和权限。若库已被其他窗口修改，请先保留编辑内容再重新打开。"))
                return False
            except ReadOnlyError:
                self.prompter.info(self, tr("只读文件"), tr("文件只读、已不可安全访问，或保存后会超过 5 MiB。"))
                return False
            except ConflictError as e:
                choice = self.prompter.conflict(self, p.name, e.reason, lambda: self._diff_with_disk(p))
                if choice == "reload":
                    self.reload_current(force=True)
                    return False
                if choice == "copy":
                    return self._save_copy(p)
                return False
            break
        self._show_ext(False)
        self._watch_current()
        self.notify(tr("已保存") if wrote else tr("没有需要保存的修改"), 4000)
        self._refill_tags()
        self._refill_list()
        self.refresh_reminders()
        self._update_title()
        return True

    def _diff_with_disk(self, p: Person) -> str:
        try:
            disk = self.library.read_note(p.path).decode("utf-8", errors="replace")
        except OSError:
            disk = ""
        mine = p.doc.render()
        return "".join(difflib.unified_diff(
            disk.splitlines(keepends=True), mine.splitlines(keepends=True),
            fromfile=tr("磁盘上的版本"), tofile=tr("我这里的版本")))

    def _save_copy(self, p: Person) -> bool:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = p.path.with_name(f"{p.stem}-copy-{stamp}.md")
        try:
            if not self.library.is_library():
                raise OSError("invalid people directory")
            self.library.create_note(target, p.doc.to_bytes())
        except FileExistsError:
            self.prompter.info(self, tr("没能另存"), tr("副本文件名已存在，请稍后再试。"))
            return False
        except OSError:
            self.prompter.info(self, tr("没能另存"), tr("请检查资料库状态。"))
            return False
        self.notify(tr("你的版本保存在 {name}，原文件没有改动。", name=target.name))
        self.reload_current(force=True)
        self.rescan()
        return True

    def reload_current(self, force: bool = False) -> None:
        p = self.current
        if p is None or self.library is None:
            return
        if not force and self.editor.has_changes():
            if self.prompter.unsaved(self, p.name) != "discard":
                return
        try:
            fresh = self.library.load(p.path)
        except FileNotFoundError:
            self.people.pop(p.stem, None)
            self.current = None
            self.editor.set_person(None)
            self._show_ext(False)
            self.rescan()
            return
        except (OSError, FrontmatterError):
            self.prompter.info(self, tr("无法打开"), tr("这个文件现在读不了。"))
            return
        self.people[p.stem] = fresh
        self.current = fresh
        self.editor.set_person(fresh)
        self._show_ext(False)
        self._watch_current()
        self._refill_tags()
        self._refill_list()
        self.refresh_reminders()
        self._update_actions()
        self._update_title()

    def check_external(self) -> bool:
        """Show the reload bar if the open file changed on disk.  Returns True if it did."""
        p = self.current
        if p is None or self.library is None:
            return False
        if self.library.encrypted:
            return False
        changed = self.library.changed_on_disk(p)
        if changed:
            self.ext_label.setText(tr("这个文件在别处被删除或改名了。") if not p.path.exists()
                                   else tr("这个文件在别处被修改了。重新加载会放弃这里未保存的修改。"))
            self.ext_reload.setEnabled(p.path.exists())
        self._show_ext(changed)
        # Editors that save by rename make the watcher lose the path.
        if p.path.exists() and str(p.path) not in self.watcher.files():
            self.watcher.addPath(str(p.path))
        return changed

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.check_external()
            self._check_calendar_day()
        super().changeEvent(event)

    # -------------------------------------------------------- quick actions
    def action_contact(self) -> None:
        if self.current is None or self.current.read_only_reason:
            return
        p = self.current
        r = self.prompter.contact(self, self.today())
        if r:
            self.editor.record_contact(*r)

    def action_exchange(self) -> None:
        """「记一次往来」: a row in the 人情往来 table."""
        if self.current is None or self.current.read_only_reason:
            return
        r = self.prompter.exchange(self, self.today())
        if r:
            self.editor.record_exchange(*r)

    def action_edit_exchange(self, index: int) -> None:
        if self.current is None or self.current.read_only_reason:
            return
        entry = self.editor.exchange_at(index)
        if entry is None:
            return
        r = self.prompter.exchange(self, self.today(), entry)
        if r:
            self.editor.edit_exchange(index, *r)

    # -------------------------------------------------------------- avatars
    def _avatar_menu(self) -> None:
        if self.current is None or self.current.read_only_reason:
            return
        menu = QMenu(self)
        menu.addAction(tr("选择图片…"), self.action_choose_avatar)
        if self.avatars.has(self.current.stem):
            menu.addAction(tr("移除头像…"), self.action_remove_avatar)
        avatar = self.editor.avatar
        menu.exec(avatar.mapToGlobal(avatar.rect().bottomLeft()))

    def _avatar_changed(self, stem: str) -> None:
        self.avatars.forget(stem)
        self.editor.refresh_avatar()
        self.list.viewport().update()
        self.refresh_reminders()
        self._update_actions()

    def action_choose_avatar(self) -> bool:
        """Pick a photo, crop it, and store a small clean copy as the avatar."""
        if self.current is None or self.current.read_only_reason or self.library is None:
            return False
        person = self.current
        start = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        if not start or not Path(start).is_dir():
            start = str(Path.home())
        path = self.prompter.choose_image(self, start)
        if not path:
            return False
        try:
            image = load_source(path)
        except AvatarError as e:
            self.prompter.info(self, tr("不能用这张图片"), str(e))
            return False
        cropped = self.prompter.crop_avatar(self, image)
        del image
        if cropped is None or self.current is not person:
            return False
        try:
            self.library.set_avatar(person.stem, encode(cropped))
        except (OSError, ValueError):
            self.prompter.info(self, tr("头像没有保存"), tr("请检查库的状态、空间和权限。"))
            return False
        self._avatar_changed(person.stem)
        self.notify(tr("头像已更新"), 4000)
        return True

    def action_remove_avatar(self) -> bool:
        if self.current is None or self.current.read_only_reason or self.library is None:
            return False
        person = self.current
        if not self.prompter.remove_avatar(self, person.name):
            return False
        try:
            removed = self.library.remove_avatar(person.stem)
        except (OSError, ValueError):
            self.prompter.info(self, tr("头像没有移除"), tr("请检查库的状态和权限。"))
            return False
        self._avatar_changed(person.stem)
        self.notify(tr("头像已移除") if removed else tr("没有可移除的头像"), 4000)
        return removed

    def action_new_person(self) -> None:
        if self.library is None:
            return
        r = self.prompter.new_person(self, lambda stem: self.library.exists(self.library.people_dir / f"{stem}.md"))
        if not r:
            return
        name, stem = r
        if not self._confirm_leave():
            return
        try:
            person = self.library.create_person(stem, name)
        except FileExistsError:
            self.prompter.info(self, tr("文件已存在"), tr("这个文件名已经有人用了。"))
            return
        except (ValueError, OSError, FrontmatterError):
            self.prompter.info(self, tr("没能新建"), tr("请检查文件名，以及库目录能否写入。"))
            return
        self.current = None
        self.people[person.stem] = person
        self.search.clear()
        self.tag_filter.setCurrentIndex(0)
        self._refill_list()
        self.select(person.stem)

    # ---------------------------------------------------------------- trash
    def move_to_trash(self) -> bool:
        """移到回收站 at once, with 撤销 in the notice (HIG Alerts: avoid alerts
        for common, undoable actions).  Unsaved edits are saved first, so the
        note in the Trash is the one on screen."""
        person = self.current
        if person is None or self.library is None or person.read_only_reason:
            return False
        if self.editor.has_changes() and not self.save_current():
            return False
        if self.current is not person:
            return False
        lib = self.library
        try:
            entry = lib.trash(person)
        except OSError:
            self.prompter.info(self, tr("移动失败"), tr("请检查文件是否变化、目录权限和回收站。不会改用永久删除。"))
            return False
        self.current = None
        self.editor.set_person(None)
        self._watch_current()
        self._show_ext(False)
        self.assistant_page.reset()
        self.rescan()
        self._trash_undo = (lib, entry, person.stem, person.name)
        self.notify(tr("已将「{name}」移到回收站。", name=person.name), 10000,
                    action=(tr("撤销"), self.undo_trash))
        return True

    def undo_trash(self) -> bool:
        """Put the last note moved to the Trash back and open it."""
        undo, self._trash_undo = self._trash_undo, None
        if undo is None or undo[0] is not self.library:
            return False
        lib, entry, stem, name = undo
        try:
            lib.remove_entry(entry, restore=True)
        except FileExistsError:
            self.prompter.info(self, tr("未恢复"), tr("已有同名笔记。请先处理冲突，回收站中的版本仍保留。"))
            return False
        except OSError:
            self.prompter.info(self, tr("未恢复"), tr("请打开「回收站…」恢复，或检查目录权限。"))
            return False
        self.avatars.forget(stem)
        self.rescan()
        self.open_person(stem)
        self.notify(tr("已恢复「{name}」", name=name), 4000)
        return True

    # ------------------------------------------------------------ reminders
    def _check_calendar_day(self) -> None:
        if self.library is not None and self._reminders_day != self.today():
            self.refresh_reminders()

    def refresh_reminders(self) -> None:
        if self.library is None:
            self.reminders = None
            self.nav_reminders.set_count(0)
            return
        today = self.today()
        self._reminders_day = today
        people = list(self.people.values())
        self.reminders = today_mod.build(people, today, self.settings.due_days)
        self.nav_reminders.set_count(self.reminders.badge())
        self.editor.refresh_date_display()
        self.reminders_page.show_today(self.reminders, self.settings.due_days, people)
        self._update_content()

    # ------------------------------------------------------- 今天: actions
    def today_action(self, action: str, item, extra=None) -> bool:
        """Handle a row's action on 今天 (or 随手记录) by changing the
        person's file at once.  Returns True if the file was written."""
        if self.library is None:
            return False
        today = self.today()
        if action == tv.QUICK:
            stem = item
        elif isinstance(item, tuple):
            stem = item[0].stem
        else:
            stem = item.person.stem
        person = self.people.get(stem)
        if person is None or person.read_only_reason:
            return False
        if self.current is not None and self.current.stem == stem:
            return False          # the profile is open: its own buttons apply
        name = person.name
        when = lambda d: d.isoformat()   # noqa: E731

        if action == tv.QUICK:
            kind, text = extra
            if kind == tv.QUICK_TODO:
                def change(p):
                    p.add_task(text)
                    return tr("已加到 {name} 的待办事项", name=name)
            else:
                def change(p):
                    if not today_mod.record_contact(p, today, "", text):
                        self.notify(tr("下次联系的写法特殊，没有自动清掉，请在文本编辑器里改。"), 8000)
                    return tr("已记在 {name} 的往来记录里", name=name)
            if self._change_person(stem, change):
                self.reminders_page.quick.clear()
                return True
            return False

        if action == tv.CONTACT:
            occasion = ""
            if isinstance(item, today_mod.Upcoming) and item.kind != today_mod.PLANNED:
                occasion = item.title or tr("生日")
            r = self.prompter.contact(self, today, occasion, name=name)
            if not r:
                return False

            def change(p):
                if not today_mod.record_contact(p, *r):
                    self.notify(tr("下次联系的写法特殊，没有自动清掉，请在文本编辑器里改。"), 8000)
                # Wishing someone a happy birthday also takes care of the birthday.
                if isinstance(item, today_mod.Upcoming) and item.kind != today_mod.PLANNED:
                    today_mod.mark_date(p, item, today_mod.DATES_DONE, today)
                return tr("已记下和 {name} 的联系（{date}）", name=name, date=when(r[0]))
            return self._change_person(stem, change)

        if action == tv.EXCHANGE:
            r = self.prompter.exchange(self, today)
            if not r:
                return False
            day, kind, what, occasion, note, amount = r

            def change(p):
                p.record_exchange(day, kind, what, occasion, note, amount)
                # A gift for a birthday or a date also takes care of the day.
                if isinstance(item, today_mod.Upcoming) and item.kind != today_mod.PLANNED:
                    today_mod.mark_date(p, item, today_mod.DATES_DONE, today)
                return tr("已记在 {name} 的人情往来里", name=name)
            return self._change_person(stem, change)

        if action == tv.SNOOZE:
            if isinstance(item, tuple):
                task = item[1]
                earliest = max(today, task.due or today) + dt.timedelta(days=1)
                title = task.title or task.text
                day = extra or self.prompter.postpone(
                    self, tr(tv.CHANGE_DUE if task.due else tv.SET_DUE), tr("「{task}」（{name}）推迟到哪天？", task=title, name=name),
                    earliest, earliest)
                if day is None:
                    return False

                def change(p):
                    p.postpone_task(task, day)
                    return tr("「{task}」推迟到 {date}", task=title, date=when(day))
                return self._change_person(stem, change)
            current = item.date if isinstance(item, today_mod.Upcoming) else None
            earliest = max(today, current or today) + dt.timedelta(days=1)
            day = extra or self.prompter.postpone(
                self, tr("推迟提醒"), tr("哪天再提醒你联系 {name}？", name=name), earliest, earliest)
            if day is None:
                return False

            def change(p):
                today_mod.postpone_contact(p, day)
                return tr("{date} 再提醒你联系 {name}", date=when(day), name=name)
            return self._change_person(stem, change)

        if action == tv.SKIP:
            if isinstance(item, today_mod.Upcoming) and item.kind == today_mod.PLANNED:
                def change(p):
                    today_mod.drop_plan(p)
                    return tr("已取消和 {name} 约好的联系", name=name)
            elif isinstance(item, today_mod.Upcoming):
                def change(p):
                    today_mod.mark_date(p, item, today_mod.DATES_SKIPPED, today)
                    return tr("这次的{what}不再提醒", what=self._date_name(item))
            else:
                def change(p):
                    nxt = today_mod.skip_contact(p, today)
                    if nxt is None:
                        return tr("这次不再提醒你联系 {name}", name=name)
                    return tr("这次不再提醒你联系 {name}，下次提醒在 {date}", name=name, date=when(nxt))
            return self._change_person(stem, change)

        if action == tv.CANCEL and isinstance(item, tuple):
            task = item[1]

            def change(p):
                p.set_task_state(task, CANCELLED)
                return tr("「{task}」已取消", task=task.title or task.text)
            return self._change_person(stem, change)

        if action == tv.DONE:
            if isinstance(item, tuple):
                task = item[1]

                def change(p):
                    p.set_task(task, True)
                    return tr("「{task}」已完成", task=task.title or task.text)
            else:
                def change(p):
                    today_mod.mark_date(p, item, today_mod.DATES_DONE, today)
                    return tr("{what}已标记完成", what=self._date_name(item))
            return self._change_person(stem, change)
        return False

    @staticmethod
    def _date_name(item) -> str:
        if item.kind == "birthday":
            return tr("{name} 的生日", name=item.person.name)
        return tr("{name}的「{title}」", name=item.person.name, title=item.title)

    def _change_person(self, stem: str, change) -> bool:
        """Read the person fresh from disk, apply ``change`` (which returns
        the line to show), write it and show 今天 again with an undo."""
        old = self.people.get(stem)
        if old is None or self.library is None:
            return False
        try:
            fresh = self.library.load(old.path)
        except (OSError, FrontmatterError):
            self.prompter.info(self, tr("无法打开"), tr("这个文件现在读不了。"))
            self.rescan()
            return False
        if fresh.read_only_reason:
            self.prompter.info(self, tr("只读文件"), tr("这个文件只能看，不能在这里修改。"))
            return False
        before = fresh.doc.to_bytes()
        try:
            message = change(fresh)
        except (BadField, BodyError, today_mod.NotEditable, ValueError):
            self.prompter.info(self, tr("没能修改"),
                               tr("这一项在文件里的写法特殊，或者文件刚刚被改过。请打开资料或在文本编辑器里修改。"))
            self.people[stem] = fresh
            self.refresh_reminders()
            return False
        try:
            wrote = self.library.save(fresh)
        except ConflictError:
            self.prompter.info(self, tr("没能修改"), tr("这个文件刚刚在别处被改过，请再试一次。"))
            self.rescan()
            return False
        except (OSError, ReadOnlyError):
            self.prompter.info(self, tr("保存失败"), tr("请检查空间和权限。"))
            return False
        self.people[stem] = fresh
        self._today_undo = (fresh.path, before, fresh.disk_hash) if wrote else None
        self._refill_list()
        self.refresh_reminders()
        self.reminders_page.show_undo(message, can_undo=wrote)
        return True

    def undo_today(self) -> bool:
        """Put back the file as it was before the last change from 今天,
        if nothing else has changed it since."""
        undo, self._today_undo = self._today_undo, None
        self.reminders_page.hide_undo()
        if undo is None or self.library is None:
            return False
        path, before, written = undo
        try:
            fresh = self.library.load(path)
        except (OSError, FrontmatterError):
            fresh = None
        if fresh is None or fresh.disk_hash != written:
            self.prompter.info(self, tr("没能撤销"), tr("这个文件之后又被改过了，请打开资料检查。"))
            return False
        fresh.doc = Document.from_bytes(before)
        try:
            self.library.save(fresh)
        except (OSError, ConflictError, ReadOnlyError):
            self.prompter.info(self, tr("没能撤销"), tr("请检查空间和权限。"))
            return False
        self.people[fresh.stem] = fresh
        self._refill_list()
        self.refresh_reminders()
        self.notify(tr("已撤销"), 4000)
        return True

    def show_reminders(self) -> bool:
        """Leave the open person (asking about unsaved edits) and show 今天."""
        if self.library is None:
            return False
        if self.current is not None:
            self.view = "reminders"
            self.list.setCurrentRow(-1)
            if self.current is not None:          # the user kept the person open
                self._update_content()
                return False
        self.view = "reminders"
        self.refresh_reminders()
        return True

    def open_person(self, stem: str) -> bool:
        if stem not in self.people:
            return False
        if stem not in self.visible_stems():
            self.search.clear()
            self.tag_filter.setCurrentIndex(0)
        return self.select(stem)

    def action_reminder_settings(self) -> None:
        """「今天」's settings button: the Reminders pane of 设置."""
        self.open_settings("reminders")

    def action_ui_language(self, key: str) -> None:
        """设置 › 通用 › 界面语言: remembered now, used from the next start (every
        window and dialog is built in one language), so offer to restart."""
        if key not in settings_mod.UI_LANGUAGES:
            return
        if key == self.settings.ui_language:
            return
        self.settings.ui_language = key
        if not self._save_settings():
            return                      # a restart would come back in the old language
        lang = i18n.resolve(key)
        if lang == i18n.language():
            self.notify(tr("界面语言已经是这个了。"), 6000)
            return
        if not self.restart_for_language(lang):
            self.notify(tr("下次启动 Forest 时换成新的界面语言。"), 10000)

    def restart_for_language(self, lang: str) -> bool:
        """Ask to restart now.  True when this window has closed the way a
        quit closes it and __main__ will start forest again; False when the
        user said 稍后, cancelled the unsaved-changes question, or forest
        cannot start itself again (then the user is told to reopen it)."""
        cmd = self.relaunch_command()
        if self.prompter.language_restart(self, lang, cmd is not None) != "restart" or cmd is None:
            return False
        self.restart_command = cmd
        if self.close():                # closeEvent: unsaved changes, lock, stop the model
            return True
        self.restart_command = None
        return False

    # ---------------------------------------------------------------- model
    def show_model(self) -> bool:
        """本地模型 (from 助手 and 速记): the Settings window on its Local
        Model pane.  The open person and the page stay as they are."""
        self.open_settings("model")
        return True

    # ------------------------------------------------------------ assistant
    def show_capture(self):
        if not self.show_reminders():
            return False
        self.view = "capture"
        self._update_content()
        self.capture_page.input.setFocus()
        return True

    def show_assistant(self) -> bool:
        """Leave the open person (asking about unsaved edits) and show 助手.

        The first visit in a session starts the model if it is ready to go
        (spec 3: llama-server starts when the AI panel opens)."""
        if self.library is None:
            return False
        self.view = "assistant"
        if self.current is not None:
            self.list.setCurrentRow(-1)
            if self.current is not None:
                self.view = "reminders"
                self._update_content()
                return False
        self.assistant_page.set_people(self.people)
        self._update_content()
        if not self._assistant_autostarted and self.models.status.phase == "idle":
            m = self.models.current_model()
            if m.present and m.expected is not None:
                self._assistant_autostarted = True
                self.models.start()
        return True

    def log_contact_from_assistant(self, stem: str, occasion: str) -> None:
        """「记入往来记录」: open the person and the usual contact dialog.  The
        draft itself is never written; the change waits for 保存 like any edit."""
        if stem not in self.people or not self.open_person(stem):
            return
        if self.current is None or self.current.stem != stem or self.current.read_only_reason:
            return
        r = self.prompter.contact(self, self.today(), occasion)
        if r:
            self.editor.record_contact(*r)
            self.notify(tr("已记在往来记录里，检查后保存。"))
    # ------------------------------------------------------ menu entry
    def action_add_to_menu(self) -> bool:
        """Optional: a menu entry and icon that start this AppImage file."""
        image = self.appimage
        if image is None:
            return False
        try:
            bundle.add_to_menu(image)
        except OSError as e:
            self.prompter.info(self, tr("没能添加到应用菜单"), str(e) or type(e).__name__)
            return False
        self.notify(tr("在应用菜单的「办公」里能找到 Forest，它启动的是 {image}。以后把这个文件挪了位置或换了新版本，"
                       "再到「设置 › 通用」里点一次「添加到应用菜单」就行。「库 › 卸载 Forest…」会把菜单项一起删掉。",
                       image=image), 15000)
        return True

    # ------------------------------------------------------------ uninstall
    def action_uninstall(self) -> bool:
        """库 › 卸载 Forest…: list what forest put here, remove it after 卸载, quit."""
        if not self._confirm_leave():
            return False
        libraries = [self.settings.library, *self.settings.recent_libraries]
        if self.library is not None:
            libraries.append(str(self.library.root))
        items = uninstall.plan(libraries)
        if not [it for it in items if not it.blocked]:
            self.prompter.info(self, tr("没有要删的"), tr("没有找到 forest 在这台电脑上放的东西。"))
            return False
        libs = sorted({str(p) for p, why in uninstall.protected(libraries) if why == tr("笔记库")})
        keep = [(tr("笔记库"), "\n".join(libs) or tr("（还没打开过）"))]
        if self.appimage is not None:
            keep += [(tr("程序文件"), tr("{appimage}\n这是 forest 的 AppImage，退出后自己删掉它，forest 就完全没了", appimage=self.appimage))]
        elif not uninstall.running_bundle():
            keep += uninstall.program_notes()
        if not self.prompter.uninstall(self, items, keep):
            return False
        # Stop everything that could write into those folders first.
        for name in list(self.models._downloads):
            self.models.cancel_download(name)
        self.models.stop(wait=True)
        self.assistant.stop()
        deadline = dt.datetime.now() + dt.timedelta(seconds=15)
        while self.models._downloads and dt.datetime.now() < deadline:
            QApplication.processEvents()
        self._uninstalled = True
        failed = uninstall.remove(items)
        if failed:
            lines = "\n".join(tr("{path}（{error}）", path=it.path, error=err) for it, err in failed)
            self.prompter.info(self, tr("有几项没删掉"), tr("下面这些没能删除，可以退出后自己删：\n{lines}", lines=lines))
        elif self.appimage is not None:
            self.prompter.info(self, tr("已卸载"), tr("forest 放的东西都删掉了，笔记库没有动。最后一步：退出后删掉 AppImage 文件 {appimage}。", appimage=self.appimage))
        elif uninstall.running_bundle():
            self.prompter.info(self, tr("已卸载"), tr("forest 放的东西都删掉了。笔记库没有动。"))
        else:
            self.prompter.info(self, tr("已卸载"), uninstall.done_message())
        self.close()
        return True

    # -------------------------------------------------- encrypted export
    def action_export(self) -> bool:
        """Pack _template.md and people/ into one encrypted file."""
        if self.library is None:
            return False
        if not vaultcrypt.argon2id_available():
            self.prompter.info(self, tr("没法加密"), tr("这台机器上的 cryptography 没有 Argon2id，"
                               "请更新 python313-cryptography 后再试。"))
            return False
        if self.current is not None and self.editor.has_changes():
            choice = self.vault_prompts.export_unsaved(self, self.current.name)
            if choice == "cancel" or (choice == "save" and not self.save_current()):
                return False
        default = Path.home() / f"{self.library.root.name}-{self.today().isoformat()}{vaultcrypt.SUFFIX}"
        r = self.vault_prompts.export(self, str(default))
        if not r:
            return False
        target, passphrase = r
        overwrite = False
        if Path(target).exists():
            if not self.vault_prompts.confirm_overwrite(self, target):
                return False
            overwrite = True
        root = self.library.root
        try:
            result = self.vault_prompts.run_busy(
                self, tr("正在加密…"), tr("正在打包、加密并读回核对，大约一两秒。"),
                lambda: (vaultcrypt.export_private(self.library, target, passphrase, overwrite=overwrite)
                         if self.library.encrypted else
                         vaultcrypt.export_library(root, target, passphrase, overwrite=overwrite)))
        except FileExistsError:
            self.prompter.info(self, tr("没有导出"), tr("目标文件已经存在，没有替换。请换一个文件名。"))
            return False
        except vaultcrypt.VaultError:
            self.prompter.info(self, tr("没有导出"), tr("加密导出失败，库里的文件没有变化。"))
            return False
        except OSError:
            self.prompter.info(self, tr("没有导出"), tr("写不进保存位置。请检查 U 盘是否已挂载、有没有空间。"))
            return False
        finally:
            passphrase = r = None
        self.vault_prompts.export_done(self, result)
        return True

    def action_import(self) -> bool:
        """Unpack an encrypted export into a new, empty folder."""
        if not vaultcrypt.argon2id_available():
            self.prompter.info(self, tr("没法解密"), tr("这台机器上的 cryptography 没有 Argon2id，"
                               "请更新 python313-cryptography 后再试。"))
            return False
        default = Path.home() / f"forest-restored-{self.today().isoformat()}"
        r = self.vault_prompts.import_(self, str(default))
        if not r:
            return False
        src, dest, passphrase = r
        try:
            result = self.vault_prompts.run_busy(
                self, tr("正在解密…"), tr("正在核对密码并解开文件，大约一秒。"),
                lambda: vaultcrypt.import_library(src, dest, passphrase))
        except vaultcrypt.WrongPassphraseOrDamaged:
            self.prompter.info(self, tr("解不开"), tr("密码不对，或者文件被改动过、损坏了。没有写任何文件。"))
            return False
        except vaultcrypt.NotAnExport:
            self.prompter.info(self, tr("不是加密导出文件"), tr("这个文件不是 Forest 导出的加密文件。"))
            return False
        except vaultcrypt.DestinationNotEmpty:
            self.prompter.info(self, tr("没有导入"), tr("目标文件夹已经有东西了。导入只会解到新的空文件夹，"
                               "已有的文件一个都没动。"))
            return False
        except vaultcrypt.UnsupportedExport:
            self.prompter.info(self, tr("没有导入"), tr("这个文件的格式版本或参数不受支持，可能来自更新版本的 Forest。"))
            return False
        except vaultcrypt.UnsafeArchive:
            self.prompter.info(self, tr("没有导入"), tr("文件里有导出时不会出现的内容，已拒绝，没有写任何文件。"))
            return False
        except (vaultcrypt.VaultError, OSError):
            self.prompter.info(self, tr("没有导入"), tr("导入失败，没有留下任何文件。"))
            return False
        finally:
            passphrase = r = None
        if self.vault_prompts.import_done(self, result):
            self.open_library(result.root)
        return True

    # ------------------------------------------------------ contacts import
    def _stem_taken(self, stem: str) -> bool:
        """A note of this name exists, or waits in the 回收站 (its picture
        would otherwise pass to the new note)."""
        name = f"{stem}.md"
        return (self.library.exists(self.library.people_dir / name)
                or any(item.name == name for item in self.library.trashed()))

    def action_import_contacts(self) -> bool:
        """Read a .vcf or CSV file, show what would happen, write on 导入."""
        if self.library is None:
            return False
        path = self.prompter.choose_contacts_file(self, str(Path.home()))
        if not path:
            return False
        try:
            result = contacts_import.parse(contacts_import.read_source(path), Path(path).name)
        except contacts_import.ContactsError as e:
            self.prompter.info(self, tr("没有导入"), tr(IMPORT_ERRORS.get(e.reason, IMPORT_ERRORS["format"])))
            return False
        if not result.contacts:
            self.prompter.info(self, tr("没有导入"), tr("文件里没有带姓名、邮箱或电话的联系人。"))
            return False
        entries = contacts_import.plan(result.contacts, list(self.people.values()), self._stem_taken)
        names = {stem: p.name for stem, p in self.people.items()}
        if not self.prompter.import_contacts(self, result, entries, Path(path).name, names, self._stem_taken):
            return False
        merging_current = self.current is not None and any(
            e.action == contacts_import.MERGE and e.match == self.current.stem for e in entries)
        if merging_current and not self._confirm_leave():
            return False
        out = import_dialog.write_with_progress(self, self.library, entries,
                                                paused=lambda: self.idle_lock.running)
        for stem in out.created + out.merged:
            self.avatars.forget(stem)
        self.rescan()
        if merging_current:
            self.reload_current(force=True)
        self.prompter.info(self, *import_dialog.result_message(out))
        if len(out.created) == 1 and not out.merged:
            self.open_person(out.created[0])
        return bool(out.created or out.merged)

    # ---------------------------------------------------------------- close
    def closeEvent(self, event) -> None:
        if self._confirm_leave():
            self.capture_page.reset()
            self.idle_lock.arm(False)
            if self.library and self.library.encrypted:
                self.library.lock()
            self.models.stop(wait=True)
            event.accept()
        else:
            event.ignore()
