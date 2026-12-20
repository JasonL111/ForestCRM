"""The 「今天」 page: the daily start, with everything handled in place.

The sections come from ``forest.today``.  Each row has its main action as a
button and the rest under ⋯; clicking the row itself opens the person.  The
page never writes anything: it emits ``act`` and the main window changes
the file, then shows the page again.
"""

from __future__ import annotations

from html import escape

import datetime as dt

from PySide6.QtCore import QDate, QEvent, QLocale, Qt, QTimer, Signal
from PySide6.QtGui import QAccessible, QAccessibleEvent, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from .. import important_dates as dates
from .. import reminders as rem
from .. import today as td
from .. import i18n
from ..i18n import tr, tr_noop, trn
from ..vault.body import THEIRS, Task
from ..vault.person import CONTACT_EVERY, MAX_CONTACT_EVERY, Person
from . import exchanges as X
from . import theme
from .editor import _Card, _Segmented, _centered, _label, field_label

AVATAR = 32
ROW_PAD = 8          # room for the hover highlight around the avatar and buttons
ROW_INSET = 18 + ROW_PAD + AVATAR + 12     # hairlines start under the text

# What a row can do.  ``act`` carries one of these, the row's item and,
# for SNOOZE, the chosen day (None: ask for one).
CONTACT, SNOOZE, SKIP, DONE, OPEN, QUICK = "contact", "snooze", "skip", "done", "open", "quick"
CANCEL, EXCHANGE = "cancel", "exchange"
QUICK_CONTACT, QUICK_TODO = "contact", "todo"

# Not just 「今天」: that is the page's own title (HIG Writing: every word
# should earn its place, and two headings with one name read as one).
SECTION_TODAY = tr_noop("今天要联系")
SECTION_UPCOMING = tr_noop("即将到来")
SECTION_TASKS = tr_noop("待办事项")
SECTION_QUIET = tr_noop("好久不见")
SECTION_RECENT = tr_noop("最近互动")
SECTION_QUICK = tr_noop("随手记录")

# A command that opens a dialog for more input ends in "…" (HIG Buttons, Menus).
LABELS = {
    CONTACT: tr_noop("记一次联系…"),
    SNOOZE: tr_noop("推迟提醒"),
    SKIP: tr_noop("忽略本次"),
    DONE: tr_noop("标记完成"),
    OPEN: tr_noop("查看资料"),
    CANCEL: tr_noop("标为已取消"),
    EXCHANGE: tr_noop("记一次往来…"),
}
# On a 待办 row SNOOZE moves the task's due date, so it says so (HIG Menus:
# a label describes what the item does).
SET_DUE = tr_noop("设截止日期")
CHANGE_DUE = tr_noop("改截止日期")


def long_date(day: dt.date) -> str:
    """「2027年3月5日星期五」 / "Friday, March 5, 2027", in the UI language."""
    locale = (QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)
              if i18n.language() == i18n.EN_ else
              QLocale(QLocale.Language.Chinese, QLocale.Country.China))
    return locale.toString(QDate(day.year, day.month, day.day), QLocale.FormatType.LongFormat)


def _joined(*parts: str) -> str:
    out = ""
    for part in parts:
        if part:
            out = tr("{first}，{second}", first=out, second=part) if out else part
    return out


class _ElidedLabel(QLabel):
    """One line that ends in "…" when the row is too narrow for it (HIG Lists
    and tables: keep clipped text recognizable).  ``text()`` and what a
    screen reader gets stay whole; the row's tooltip shows the rest."""

    def __init__(self, text: str, name: str):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setText(text)
        self.setObjectName(name)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def is_elided(self) -> bool:
        return self.fontMetrics().horizontalAdvance(self.text()) > self.contentsRect().width()

    def shown_text(self) -> str:
        return self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                             self.contentsRect().width())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        self.style().drawItemText(painter, self.contentsRect(),
                                  int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                  self.palette(), self.isEnabled(), self.shown_text(),
                                  self.foregroundRole())
        painter.end()


def due_text(days: int) -> tuple[str, str]:
    """Human wording for a due date and its tone (overdue, today, soon)."""
    if days < 0:
        return trn("过期 {n} 天", -days), "overdue"
    if days == 0:
        return tr("今天"), "today"
    if days == 1:
        return tr("明天"), "soon"
    return trn("{n} 天后", days), "soon"


def follow_up_detail(person: Person, task: Task) -> str:
    """Who owes whom: 「我答应 Lena」 or 「Lena 答应我」."""
    if task.direction == THEIRS:
        return tr("{name} 答应我", name=person.name)
    return tr("我答应 {name}", name=person.name)


def postpone_label(days: int) -> str:
    if days == 1:
        return tr("明天")
    if days == 7:
        return tr("一周后")
    if days == 30:
        return tr("一个月后")
    # Not 「{n} 天后」: that is the pill's sentence-case text, and a menu item
    # takes title-style capitals (HIG Menus).
    return trn("{n} 天以后", days)


def every_text(every: int | None) -> str:
    return trn("每 {n} 天联系一次", every) if every else ""


class _Row(QFrame):
    """One item: avatar, what it is, a pill, the main action and ⋯.

    Clicking the row (not a button) opens the person; right-clicking shows
    the ⋯ menu.  A row with nothing to do but open the person has a
    「查看资料」 button and no ⋯ (HIG Pull-down buttons: not for one item)."""

    clicked = Signal(str)
    act = Signal(str, object, object)        # action, item, day or None

    def __init__(self, person: Person, item, title: str, detail: str, pill: str = "",
                 tone: str = "", main: str | None = None, more: tuple[str, ...] = (),
                 snooze_after: dt.date | None = None, today: dt.date | None = None,
                 snooze_label: str | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("ReminderRow")
        # Feedback under the pointer (HIG Lists and tables): see #ReminderRow:hover.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.stem = person.stem
        self.person_name = person.name
        self.item = item
        self.read_only = bool(person.read_only_reason)
        if self.read_only:
            # Nothing can be done here, so say why (HIG Feedback); the status
            # the pill showed moves into the detail rather than being lost.
            main, more = None, ()
            detail = _joined(detail, pill)
            pill, tone = tr("只读"), "neutral"
        self.tone = tone
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        h = QHBoxLayout(self)
        h.setContentsMargins(ROW_PAD, 4, ROW_PAD, 4)
        h.setSpacing(12)
        self.avatar = QLabel()
        self.avatar.setTextFormat(Qt.TextFormat.PlainText)
        self.avatar.setFixedSize(AVATAR, AVATAR)
        self.avatar.setPixmap(theme.avatar_pixmap(person.name, person.stem, AVATAR, 2.0))
        h.addWidget(self.avatar)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.title = _ElidedLabel(title, "ReminderTitle")
        self.detail = _ElidedLabel(detail, "ReminderDetail")
        self.detail.setVisible(bool(detail))
        text.addWidget(self.title)
        text.addWidget(self.detail)
        h.addLayout(text, 1)
        self.setToolTip(self._tooltip())
        self.pill = _label(pill, "Pill")
        self.pill.setProperty("tone", tone or "plain")
        self.pill.setVisible(bool(pill))
        h.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        # What a screen reader says for the row and its buttons: which item,
        # and the status the pill shows (HIG Accessibility: label elements).
        about = _joined(detail, pill)
        self.setAccessibleName(title)
        self.setAccessibleDescription(about)

        self.menu_button = QToolButton()
        self.menu_button.setObjectName("RowMenu")
        self.menu_button.setText("⋯")
        self.menu_button.setToolTip(tr("更多操作"))
        self.menu_button.setAccessibleName(tr("{title} 的更多操作", title=title))
        self.menu_button.setAccessibleDescription(about)
        self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.menu_button)
        self.actions_shown: list[str] = []
        for key in more:
            if key == SNOOZE:
                sub = self.menu.addMenu(tr(snooze_label or LABELS[SNOOZE]))
                base = today or dt.date.today()
                for n in td.POSTPONE_DAYS:
                    day = base + dt.timedelta(days=n)
                    if snooze_after is not None and day <= snooze_after:
                        continue      # not later than it already is
                    a = sub.addAction(tr("{when}（{date}）", when=postpone_label(n),
                                         date=f"{day.month}/{day.day}"))
                    a.triggered.connect(lambda _c=False, d=day: self.trigger(SNOOZE, d))
                sub.addSeparator()
                a = sub.addAction(tr("选日期…"))
                a.triggered.connect(lambda _c=False: self.trigger(SNOOZE, None))
            else:
                if key == OPEN and self.actions_shown:
                    self.menu.addSeparator()
                a = self.menu.addAction(tr(LABELS[key]))
                a.triggered.connect(lambda _c=False, k=key: self.trigger(k))
            self.actions_shown.append(key)
        if OPEN not in more:
            if self.actions_shown:
                self.menu.addSeparator()
            a = self.menu.addAction(tr(LABELS[OPEN]))
            a.triggered.connect(lambda _c=False: self.trigger(OPEN))
            self.actions_shown.append(OPEN)
        self.menu_button.setMenu(self.menu)
        if self.actions_shown == [OPEN]:
            main = main or OPEN
            self.menu_button.hide()

        self.main_action = main
        self.button: QPushButton | None = None
        if main is not None:
            label = tr(LABELS[main])
            self.button = QPushButton(label)
            self.button.setObjectName("RowAction")
            self.button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.button.setAccessibleName(tr("{action}：{title}", action=label.rstrip("…"), title=title))
            self.button.setAccessibleDescription(about)
            self.button.clicked.connect(lambda _=False: self.trigger(main))
            h.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(self.menu_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: self.menu.exec(self.mapToGlobal(pos)))

    def set_prominent(self, on: bool) -> None:
        """Tint the main action: only for what needs doing now, so the page
        has few accent buttons (HIG Buttons)."""
        if self.button is not None:
            self.button.setProperty("prominent", on)
            self.button.style().unpolish(self.button)
            self.button.style().polish(self.button)

    def focus_target(self) -> QWidget:
        if self.button is not None:
            return self.button
        return self.menu_button

    def _tooltip(self) -> str:
        """What a click does, after the full title and detail when the row
        is too narrow to show them."""
        lines = []
        if self.title.is_elided() or (self.detail.text() and self.detail.is_elided()):
            lines += [t for t in (self.title.text(), self.detail.text()) if t]
        if self.read_only:
            lines.append(tr("这个文件只能看，不能在这里修改。"))
        else:
            lines.append(tr("打开 {name}", name=self.person_name))
        return "<qt>" + "<br>".join(escape(s) for s in lines) + "</qt>"

    def event(self, e) -> bool:
        if e.type() == QEvent.Type.ToolTip:
            self.setToolTip(self._tooltip())
        return super().event(e)

    def trigger(self, action: str, day: dt.date | None = None) -> None:
        if action == OPEN:
            self.clicked.emit(self.stem)
        else:
            self.act.emit(action, self.item, day)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.stem)
        super().mouseReleaseEvent(event)


class QuickNote(QWidget):
    """随手记录: a person, what kind of note, and the text."""

    submitted = Signal(str, str, str)        # stem, QUICK_CONTACT / QUICK_TODO, text

    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 6, 0, 6)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.person = QComboBox()
        self.person.setObjectName("QuickPerson")
        self.person.setEditable(True)
        self.person.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.person.lineEdit().setPlaceholderText(tr("选择联系人"))
        self.person.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.person.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.person.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.person.setAccessibleName(tr("选择联系人"))
        # Sized by a few characters, not by the longest name, so one long name
        # can't push the page wider than a narrow window (HIG Layout).
        self.person.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.person.setMinimumContentsLength(10)
        self.person.view().setTextElideMode(Qt.TextElideMode.ElideRight)
        self.person.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.kind = _Segmented([tr("记一次联系"), tr("记一条待办")])
        top.addWidget(self.person, 1)
        top.addWidget(self.kind, 0)
        v.addLayout(top)
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        self.text = QLineEdit()
        self.text.setObjectName("PromiseInput")
        self.text.returnPressed.connect(self.submit)
        self.button = QPushButton(tr("记下"))
        self.button.setProperty("primary", True)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self.submit)
        bottom.addWidget(self.text, 1)
        bottom.addWidget(self.button, 0)
        v.addLayout(bottom)
        self.hint = _label("", "Hint")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)
        self.kind.group.idToggled.connect(lambda *_: self._update())
        self.person.currentTextChanged.connect(lambda *_: self._update())
        self.text.textChanged.connect(lambda *_: self._update())
        self._people: list[tuple[str, str]] = []
        self._update()

    def set_people(self, people: list[Person]) -> None:
        keep = self.person.currentText()
        self._people = sorted(((p.name, p.stem) for p in people if not p.read_only_reason),
                              key=lambda ns: ns[0].casefold())
        self.person.blockSignals(True)
        self.person.clear()
        for name, stem in self._people:
            self.person.addItem(name, stem)
        self.person.setCurrentIndex(-1)
        self.person.setEditText(keep)
        self.person.blockSignals(False)
        self._update()

    def kind_key(self) -> str:
        return QUICK_TODO if self.kind.group.checkedId() == 1 else QUICK_CONTACT

    def stem(self) -> str | None:
        text = self.person.currentText().strip()
        for name, stem in self._people:
            if text and (text == name or text == stem):
                return stem
        matches = [stem for name, stem in self._people if text and text.casefold() in name.casefold()]
        return matches[0] if len(matches) == 1 else None

    def _update(self) -> None:
        todo = self.kind_key() == QUICK_TODO
        self.text.setPlaceholderText(tr("要做什么？") if todo else tr("聊了什么？"))
        self.text.setAccessibleName(self.text.placeholderText())
        self.hint.setText(tr("记在这个人「待跟进事项」的「我答应对方的」里。") if todo else
                          tr("记在这个人的「往来记录」最上面，日期是今天。"))
        self.button.setEnabled(self.stem() is not None and bool(self.text.text().strip()))

    def submit(self) -> None:
        stem = self.stem()
        if stem is None or not self.text.text().strip():
            return
        self.submitted.emit(stem, self.kind_key(), self.text.text().strip())

    def clear(self) -> None:
        self.text.clear()
        self.person.setCurrentIndex(-1)
        self.person.setEditText("")


class TodayPage(QWidget):
    open_person = Signal(str)
    settings_requested = Signal()
    find_person_requested = Signal()         # the window's 查找联系人
    act = Signal(str, object, object)        # action, item, extra
    undo_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data: td.Today | None = None
        self.rows: list[_Row] = []
        self.avatar = lambda stem: None      # the person's own picture, if any
        self._acted_row: int | None = None   # the row the keyboard was on before a rebuild

        self.title = _label(tr("今天"), "Display")
        self.subtitle = _label("", "Subtitle")
        self.subtitle.setWordWrap(True)   # English runs longer
        self.btn_settings = QPushButton(tr("提醒设置…"))
        self.btn_settings.setProperty("flat", True)
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self.settings_requested)
        head = QWidget()
        hv0 = QVBoxLayout(head)
        hv0.setContentsMargins(4, 32, 4, 4)
        hv0.setSpacing(5)
        hv0.addWidget(self.title)
        sub = QHBoxLayout()
        sub.setSpacing(12)
        sub.addWidget(self.subtitle, 1, Qt.AlignmentFlag.AlignVCenter)
        sub.addWidget(self.btn_settings, 0, Qt.AlignmentFlag.AlignVCenter)
        hv0.addLayout(sub)

        # After an action: what was written, and a way to take it back.
        self.undo_bar = QFrame()
        self.undo_bar.setObjectName("UndoBar")
        ub = QHBoxLayout(self.undo_bar)
        ub.setContentsMargins(14, 6, 8, 6)
        self.undo_label = _label("", "UndoText")
        self.undo_label.setWordWrap(True)
        self.undo_button = QPushButton(tr("撤销"))
        self.undo_button.setProperty("flat", True)
        self.undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_button.setToolTip(QKeySequence(QKeySequence.StandardKey.Undo).toString(
            QKeySequence.SequenceFormat.NativeText))
        # Return takes the change back while 撤销 has the focus (it gets the
        # focus after a change made with the keyboard).
        self.undo_button.setAutoDefault(True)
        self.undo_button.clicked.connect(self.undo_requested)
        ub.addWidget(self.undo_label, 1)
        ub.addWidget(self.undo_button, 0)
        self.undo_bar.hide()
        # Ctrl+Z is the window's Edit › 撤销 (HIG Undo and redo), which takes
        # this change back too; no second shortcut here, or the key would be
        # ambiguous.

        self.quick = QuickNote()
        self._quick_card: _Card | None = None
        self.quick.submitted.connect(lambda stem, kind, text: self.act.emit(QUICK, stem, (kind, text)))

        self.column = QWidget()
        self.column_lay = QVBoxLayout(self.column)
        self.column_lay.setContentsMargins(0, 0, 0, 28)
        self.column_lay.setSpacing(10)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(0)
        hv.addWidget(_centered(head))
        undo_wrap = QWidget()
        uw = QVBoxLayout(undo_wrap)
        uw.setContentsMargins(0, 8, 0, 0)
        uw.addWidget(self.undo_bar)
        hv.addWidget(_centered(undo_wrap))
        hv.addWidget(_centered(self.column))
        hv.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(holder)
        # Tab stops on the page itself (arrow keys scroll it); say which page.
        self.scroll.setAccessibleName(tr("今天"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.scroll)

    # ------------------------------------------------------------- undo bar
    def show_undo(self, text: str, can_undo: bool = True) -> None:
        """Say what was written.  When the change came from a row by keyboard,
        the 撤销 button takes the focus, so the result is read out and Return
        takes it back (HIG Focus and selection)."""
        self.undo_label.setText(text)
        self.undo_bar.setAccessibleName(text)
        self.undo_button.setAccessibleDescription(text)
        self.undo_button.setVisible(can_undo)
        self.undo_bar.show()
        if can_undo and self._acted_row is not None:
            self._keyboard_focus(self.undo_button)
        if QAccessible.isActive():
            QAccessible.updateAccessibility(QAccessibleEvent(self.undo_bar, QAccessible.Event.Alert))

    def hide_undo(self) -> None:
        if self.undo_button.hasFocus() and self._acted_row is not None and self.rows:
            # Back to the row the change came from, not to the top of the page.
            self._keyboard_focus(self.rows[min(self._acted_row, len(self.rows) - 1)].focus_target())
        self.undo_bar.hide()
        # The bar names a person; keep no hidden copies once it is gone.
        self.undo_label.setText("")
        self.undo_bar.setAccessibleName("")
        self.undo_button.setAccessibleDescription("")

    # ------------------------------------------------------------- content
    def section_titles(self) -> list[str]:
        """The headings shown, without their counts."""
        return [head.findChild(QLabel, "CardTitle").text() for head in self._heads()]

    def section_count(self, title: str) -> int | None:
        """The count shown beside a heading (``title`` translated), or None."""
        for head in self._heads():
            if head.findChild(QLabel, "CardTitle").text() == title:
                n = head.findChild(QLabel, "SectionCount")
                return int(n.text()) if n is not None and not n.isHidden() else None
        raise KeyError(title)

    def _heads(self) -> list[QWidget]:
        out = []
        for i in range(self.column_lay.count()):
            w = self.column_lay.itemAt(i).widget()
            if w is not None and w.objectName() == "SectionHead":
                out.append(w)
        return out

    def rows_in(self, title: str) -> list[_Row]:
        return [r for r in self.rows if r.property("section") == title]

    def _clear(self) -> None:
        while self.column_lay.count():
            item = self.column_lay.takeAt(0)
            w = item.widget()
            if w is self._quick_card:
                # Kept, with whatever is typed in it.  Left in place rather than
                # unparented: a parentless widget is a window of its own, and
                # making one takes the focus from the main window.
                continue
            if w is not None:
                w.hide()                   # gone now, not when Qt gets round to it
                w.deleteLater()
        self.rows = []

    def _title(self, title: str, count: int | None) -> None:
        """A heading, and its count apart in a quieter colour so it doesn't
        read as part of the name (HIG Typography: weight and colour for
        hierarchy)."""
        head = QWidget()
        head.setObjectName("SectionHead")
        h = QHBoxLayout(head)
        h.setContentsMargins(4, 20, 0, 2)
        h.setSpacing(8)
        name = _label(tr(title), "CardTitle")
        h.addWidget(name, 0, Qt.AlignmentFlag.AlignVCenter)
        if count:
            n = _label(str(count), "SectionCount")
            h.addWidget(n, 0, Qt.AlignmentFlag.AlignVCenter)
            head.setAccessibleName(f"{tr(title)} {count}")
        h.addStretch(1)
        self.column_lay.addWidget(head)

    def _note(self, text: str, find: bool = False) -> None:
        """A hint under a section; with ``find``, a 查找联系人 button under it
        that leads to the profiles the hint talks about (HIG Writing: a
        button, not a description of where the setting is)."""
        n = _label(text, "Hint")
        n.setContentsMargins(18, 2, 0, 0)
        n.setWordWrap(True)
        self.column_lay.addWidget(n)
        if find:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(18, 0, 0, 0)          # its edge under the hint's text
            h.addWidget(self._find_button())
            h.addStretch(1)
            self.column_lay.addWidget(row)

    def _find_button(self) -> QPushButton:
        b = QPushButton(tr("查找联系人"))
        b.setObjectName("FindPerson")
        b.setProperty("flat", True)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(self.find_person_requested)
        return b

    def _section(self, title: str, rows: list[_Row], note: str = "") -> None:
        """A heading and its rows; nothing at all when there are no rows."""
        if not rows:
            return
        self._title(title, len(rows))
        card = _Card()
        for r in rows:
            image = self.avatar(r.stem)
            if image is not None:
                r.avatar.setPixmap(theme.avatar_pixmap(r.person_name, r.stem, AVATAR, 2.0, image))
            r.setProperty("section", title)
            r.set_prominent(title == SECTION_TODAY or (title == SECTION_TASKS and r.tone == "overdue"))
            r.clicked.connect(self.open_person)
            r.act.connect(self.act)
            card.add_row(None, r, inset=ROW_INSET)
            self.rows.append(r)
        self.column_lay.addWidget(card)
        if note:
            self._note(note)

    def _empty(self, find: bool) -> None:
        """Nothing to do today: one message, what brings people here and,
        when there is anyone, a way to their profiles (HIG Writing: clear
        next steps on a blank screen)."""
        box = QWidget()
        box.setObjectName("TodayEmpty")
        v = QVBoxLayout(box)
        v.setContentsMargins(4, 24, 4, 4)
        v.setSpacing(6)
        v.addWidget(_label(tr("今天没有要处理的事"), "EmptyTitle"))
        text = _label(tr("在一个人的资料里设好「下次联系」或「联系频率」，到时候就会列在这里。"
                         "也可以在下面记一次联系或一条待办。"), "EmptyText")
        text.setWordWrap(True)
        v.addWidget(text)
        if find:
            v.addWidget(self._find_button(), 0, Qt.AlignmentFlag.AlignLeft)
        self.column_lay.addWidget(box)

    def _keyboard_focus(self, widget: QWidget) -> None:
        """Move the keyboard focus for the user, keeping the window's
        "focus came from the keyboard" state, so the ring stays drawn and
        the next action is again treated as a keyboard one."""
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        self.window().setAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange, True)
        # Scroll it into view once the rebuilt page is laid out: the focus
        # has to be where the user can see it (HIG Focus and selection).
        QTimer.singleShot(0, self, lambda: self._reveal(widget))

    def _reveal(self, widget: QWidget) -> None:
        if self.window().focusWidget() is widget:      # still focused, so still alive
            self.scroll.ensureWidgetVisible(widget)

    def _keyboard_row(self) -> int | None:
        """The row whose button has the keyboard focus, if the user got
        there with the keyboard (a click leaves the focus where it was)."""
        window = self.window()
        if not window.testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
            return None
        fw = window.focusWidget()
        if fw is None:
            return None
        for i, r in enumerate(self.rows):
            if fw is r or r.isAncestorOf(fw):
                return i
        return None

    def show_today(self, data: td.Today, due_days: int, people: list[Person]) -> None:
        self.data = data
        today = data.today
        # Rebuilding deletes the focused button: note which row had it so the
        # keyboard can carry on from there rather than from the window's top.
        acted = self._keyboard_row()
        if acted is None and self.undo_button.hasFocus():
            acted = self._acted_row
        self._acted_row = acted
        self._clear()
        self.subtitle.setText(long_date(today))
        if data.empty() and not data.bad_fields:
            self._empty(bool(people))
        self._section(SECTION_TODAY, [self._contact_row(c, today) for c in data.contacts])
        self._section(SECTION_UPCOMING, [self._upcoming_row(u, today) for u in data.upcoming],
                      trn("约好的联系提前 {n} 天列在这里。", due_days))
        self._section(SECTION_TASKS, [self._task_row(p, t, today, due_days) for p, t in data.tasks])
        self._section(SECTION_QUIET, [self._contact_row(c, today) for c in data.quiet])
        if not data.empty() and not data.quiet and not any(p.field(CONTACT_EVERY).strip() for p in people):
            # Nobody has a 联系频率 yet: say what this section would show.
            self._title(SECTION_QUIET, None)
            self._note(tr("在资料里设好「联系频率」，超过这么多天没联系就会列在这里。"), find=True)
        self._section(SECTION_RECENT, [self._recent_row(r) for r in data.recent])
        self._title(SECTION_QUICK, None)
        if self._quick_card is None:
            card = _Card()
            card.add_row(None, self.quick)
            self._quick_card = card
        self.quick.set_people(people)
        self.column_lay.addWidget(self._quick_card)
        if data.bad_fields:
            self._bad_section(data.bad_fields)
        # Lay the new sections out now: otherwise the first pass squeezes
        # the headings to nothing until the scroll area catches up.
        self.column_lay.activate()
        if acted is not None and self.rows:
            self._keyboard_focus(self.rows[min(acted, len(self.rows) - 1)].focus_target())

    # ------------------------------------------------------------- rows
    def _contact_row(self, c: td.ContactItem, today: dt.date) -> _Row:
        more = (SNOOZE, SKIP, OPEN)
        if c.kind == td.PLANNED:
            pill, tone = due_text(c.days)
            detail = c.reason or tr("约在 {date}", date=c.date.isoformat())
        elif c.kind == td.CYCLE:
            if c.days == 0:
                pill, tone = tr("今天"), "today"
            else:
                pill, tone = trn("过期 {n} 天", -c.days), "overdue"
            detail = tr("上次联系 {date} · {every}", date=c.last.isoformat(), every=every_text(c.every))
        else:
            pill, tone = "", ""
            detail = tr("还没有联系记录 · {every}", every=every_text(c.every))
        return _Row(c.person, c, c.person.name, detail, pill, tone, CONTACT, more, today=today)

    def _upcoming_row(self, u: td.Upcoming, today: dt.date) -> _Row:
        pill, tone = due_text(u.days)
        when = f"{u.date.month}/{u.date.day}"
        if u.kind == td.PLANNED:
            title = u.person.name
            detail = tr("约好联系 · {reason}", reason=u.reason) if u.reason else tr("约好联系")
            return _Row(u.person, u, title, detail, pill, tone, CONTACT, (SNOOZE, SKIP, OPEN),
                        snooze_after=u.date, today=today)
        if u.kind == "birthday":
            title = tr("{name} 的生日", name=u.person.name)
            age = dates.age_on(dates.full_date(u.person.field("birthday")), u.date)
            detail = tr("{date} · 满 {n} 岁", date=when, n=age) if age else when
        else:
            title = u.title
            detail = f"{u.person.name} · {when}"
        return _Row(u.person, u, title, detail, pill, tone, DONE, (CONTACT, EXCHANGE, SKIP, OPEN), today=today)

    def _task_row(self, p: Person, t, today: dt.date, due_days: int) -> _Row:
        pill, tone = rem.promise_due(t, today, due_days)
        return _Row(p, (p, t), t.title or t.text, follow_up_detail(p, t), pill, tone, DONE, (SNOOZE, CANCEL, OPEN),
                    snooze_after=t.due, today=today, snooze_label=CHANGE_DUE if t.due else SET_DUE)

    def _recent_row(self, r: td.Recent) -> _Row:
        pill = tr("今天") if r.days == 0 else trn("{n} 天前", r.days)
        if r.exchange is not None:
            detail = tr("{kind} · {item}", kind=X.type_label(r.exchange.kind), item=r.exchange.item)
        else:
            detail = r.entry or tr("上次联系 {date}", date=r.last.isoformat())
        return _Row(r.person, r, r.person.name, detail, pill, "neutral", None, (CONTACT, EXCHANGE, OPEN))

    def _bad_section(self, bad: list[tuple[Person, str]]) -> None:
        rows = [_Row(p, None, p.name,
                     (tr("{field}要写成 1 到 {max} 之间的天数", field=field_label(k), max=MAX_CONTACT_EVERY)
                      if k == CONTACT_EVERY else
                      tr("{field}的日期要写成 YYYY-MM-DD", field=field_label(k))))
                for p, k in bad]
        title = tr_noop("资料写法不对")
        self._title(title, len(rows))
        card = _Card()
        for r in rows:
            r.setProperty("section", title)
            r.clicked.connect(self.open_person)
            card.add_row(None, r, inset=ROW_INSET)
            self.rows.append(r)
        self.column_lay.addWidget(card)
        # Each row's 查看资料 opens the profile, where the field can be
        # corrected (HIG Writing: point to the control, not a text editor).
        self._note(tr("改正之前，「今天」会跳过这些字段。点「查看资料」去改。"))
