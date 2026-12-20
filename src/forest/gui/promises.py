"""The 待跟进事项 card on the person page.

Two lists: what the user promised the other person (我答应对方的) and what
the other person promised the user (对方答应我的).  The items themselves live
in the notes, as ``- [ ]`` / ``- [x]`` / ``- [-]`` lines under 「待跟进事项」.
This panel only shows them and asks for changes: it emits a signal and the
editor changes the notes, then hands the new list back with ``set_tasks``.
So the panel and the notes can never disagree.
"""

from __future__ import annotations

import datetime as dt
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QBoxLayout, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from .. import reminders as rem
from ..i18n import tr, tr_noop
from ..vault.body import CANCELLED, DONE, MINE, OPEN, THEIRS, Task
from . import theme
from .widgets import DateEdit, valid_date_text

EMPTY_HINT = tr_noop("还没有。选好是谁答应的，在下面写下这件事，按回车就记上了。")
DUE_PLACEHOLDER = tr_noop("截止日期（可不填）")
# The two lists, in the order they are shown.
DIRECTIONS = (MINE, THEIRS)
GROUP_TITLES = {MINE: tr_noop("我答应对方的"), THEIRS: tr_noop("对方答应我的")}
ADD_PLACEHOLDERS = {MINE: tr_noop("答应了对方什么？写好按回车"),
                    THEIRS: tr_noop("对方答应了什么？写好按回车")}
POSTPONE_DAYS = 7


def _label(text: str, name: str) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setText(text)
    lab.setObjectName(name)
    return lab


def _hairline() -> QFrame:
    f = QFrame()
    f.setObjectName("Hairline")
    f.setFrameShape(QFrame.Shape.NoFrame)
    return f


def _due_of(edit: DateEdit) -> dt.date | None:
    text = edit.text().strip()
    return dt.date.fromisoformat(text) if text else None


class Tick(QAbstractButton):
    """A round tick box: an empty ring while open, a filled circle with a
    check mark once kept, a ring with a dash once cancelled."""

    SIZE = 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cancelled = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.SIZE + 4, self.SIZE + 4)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self):
        return QSize(self.SIZE + 4, self.SIZE + 4)

    def paintEvent(self, _event) -> None:
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(2.75, 2.75, self.SIZE - 1.5, self.SIZE - 1.5)
        on = self.isChecked()
        hover = self.underMouse() and self.isEnabled()
        if self.hasFocus():
            # Keyboard focus: a 2 px ring outside the circle, like every
            # other control (HIG Focus and selection), not just a hover tint.
            p.setPen(QPen(QColor(t.focus_ring), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(1, 1, self.SIZE + 2, self.SIZE + 2))
        ring = QColor(t.accent if on or hover else t.border)
        fill = QColor(t.accent if on else t.card)
        if not self.isEnabled():
            ring.setAlphaF(0.45)
            fill.setAlphaF(0.45 if on else 1.0)
        p.setPen(QPen(ring, 1.5))
        p.setBrush(fill)
        p.drawEllipse(r)
        if self.cancelled and not on:
            pen = QPen(QColor(t.tertiary), 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            y = r.center().y()
            p.drawLine(QPointF(r.left() + r.width() * 0.3, y), QPointF(r.right() - r.width() * 0.3, y))
        if on:
            path = QPainterPath(QPointF(r.left() + r.width() * 0.28, r.top() + r.height() * 0.52))
            path.lineTo(QPointF(r.left() + r.width() * 0.44, r.top() + r.height() * 0.67))
            path.lineTo(QPointF(r.left() + r.width() * 0.72, r.top() + r.height() * 0.36))
            pen = QPen(QColor(t.accent_text), 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.end()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class _Entry(QWidget):
    """A text box and an optional due date: the add row, and a row being edited."""

    submitted = Signal(str, object)      # text, due date (or None)
    cancelled = Signal()

    def __init__(self, placeholder: str, button: str, cancel: bool, parent=None):
        super().__init__(parent)
        # The text box, then the due date and the buttons; when the row is
        # narrow the second part moves under the text box (HIG Layout: adapt
        # to the space), so the row never sets the window's minimum width.
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.tail = h
        self.text = QLineEdit()
        self.text.setObjectName("PromiseInput")
        self.text.setPlaceholderText(placeholder)
        self.text.setAccessibleName(tr("要跟进的事"))
        self.due = DateEdit()
        self.due.setObjectName("PromiseDue")
        self.due.line.setPlaceholderText(tr(DUE_PLACEHOLDER))
        self.due.line.setAccessibleName(tr("截止日期"))
        fm = self.due.line.fontMetrics()
        self.due.line.setMinimumWidth(fm.horizontalAdvance(tr(DUE_PLACEHOLDER)) + 30)
        self.due.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        # A plain button: Return already submits, and the page's own 保存 is
        # the one primary button on screen (HIG Buttons).
        self.btn = QPushButton(button)
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.box.addWidget(self.text, 1)
        self.box.addLayout(h)
        self.box.setAlignment(h, Qt.AlignmentFlag.AlignLeft)
        h.addWidget(self.due)
        h.addWidget(self.btn)
        self.btn_cancel = None
        if cancel:
            self.btn_cancel = QPushButton(tr("取消"))
            self.btn_cancel.setProperty("flat", True)
            self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_cancel.clicked.connect(self.cancelled)
            h.addWidget(self.btn_cancel)
        self.text.returnPressed.connect(self.submit)
        self.due.line.returnPressed.connect(self.submit)
        self.btn.clicked.connect(self.submit)
        self.text.textChanged.connect(self._update)
        self.due.changed.connect(self._update)
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self._escape)
        self._update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        need = (self.text.fontMetrics().horizontalAdvance("M" * 16) + self.box.spacing()
                + self.tail.sizeHint().width())
        direction = QBoxLayout.Direction
        self.box.setDirection(direction.TopToBottom if self.width() < need else direction.LeftToRight)

    def narrow(self) -> bool:
        return self.box.direction() == QBoxLayout.Direction.TopToBottom

    def ready(self) -> bool:
        return bool(self.text.text().strip()) and valid_date_text(self.due.text())

    def _update(self, *_a) -> None:
        self.btn.setEnabled(self.ready())

    def submit(self) -> None:
        if self.ready():
            self.submitted.emit(self.text.text().strip(), _due_of(self.due))

    def _escape(self) -> None:
        # In a row being edited Esc cancels the edit.  The add row has
        # nothing to cancel: Esc keeps what was typed (it couldn't be got
        # back, HIG Undo and redo) and keeps the focus where it is, so the
        # keyboard doesn't lose its place.
        if self.btn_cancel is not None:
            self.cancelled.emit()

    def set_values(self, text: str, due: dt.date | None) -> None:
        self.text.setText(text)
        self.due.setText(due.isoformat() if due else "")
        self._update()

    def clear(self) -> None:
        self.set_values("", None)


class _PostponeEntry(QWidget):
    """The item's text and, under it, 「延期到」 and a date: shown in place
    of a row being postponed."""

    submitted = Signal(object)           # the new due date
    cancelled = Signal()

    def __init__(self, task: Task, today: dt.date, parent=None):
        super().__init__(parent)
        self.task = task
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self.title = _label(task.title or task.text, "PromiseText")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.title.setContentsMargins(Tick.SIZE + 4 + 10, 0, 0, 0)    # under the row's text
        h = QHBoxLayout()
        h.setContentsMargins(Tick.SIZE + 4 + 10, 0, 0, 0)
        h.setSpacing(6)
        self.caption = _label(tr("延期到"), "Hint")
        self.due = DateEdit()
        self.due.setObjectName("PromiseDue")
        self.due.line.setAccessibleName(tr("新的截止日期"))
        self.due.line.setMinimumWidth(self.due.line.fontMetrics().horizontalAdvance("0000-00-00") + 30)
        self.due.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        base = max(task.due or today, today)
        self.due.setText((base + dt.timedelta(days=POSTPONE_DAYS)).isoformat())
        self.btn = QPushButton(tr("延期"))
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel = QPushButton(tr("取消"))
        self.btn_cancel.setProperty("flat", True)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        h.addWidget(self.caption)
        h.addWidget(self.due)
        h.addStretch(1)
        h.addWidget(self.btn)
        h.addWidget(self.btn_cancel)
        v.addWidget(self.title)
        v.addLayout(h)
        self.btn.clicked.connect(self.submit)
        self.due.line.returnPressed.connect(self.submit)
        self.btn_cancel.clicked.connect(self.cancelled)
        self.due.changed.connect(self._update)
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self.cancelled)
        self._update()
        self.setMinimumHeight(self.sizeHint().height())

    def ready(self) -> bool:
        text = self.due.text().strip()
        return bool(text) and valid_date_text(text) and dt.date.fromisoformat(text) != self.task.due

    def _update(self, *_a) -> None:
        self.btn.setEnabled(self.ready())

    def submit(self) -> None:
        if self.ready():
            self.submitted.emit(dt.date.fromisoformat(self.due.text().strip()))


class _Row(QWidget):
    """One follow-up: a tick, its text, when it is due, and a ⋯ menu."""

    def __init__(self, task: Task, pill: tuple[str, str], parent=None):
        super().__init__(parent)
        self.task = task
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 4, 0, 4)
        h.setSpacing(10)
        self.check = Tick()
        self.check.setObjectName("PromiseCheck")
        self.check.setChecked(task.done)
        self.check.cancelled = task.cancelled
        self.check.setAccessibleName(task.title)
        self.check.setToolTip(tr("标记为没做完") if task.done
                              else tr("恢复为待办") if task.cancelled else tr("标记为做到了"))
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(0)
        self.label = _label(task.title or task.text, "PromiseText")
        self.label.setProperty("done", not task.is_open)
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.label.setCursor(Qt.CursorShape.PointingHandCursor)
        if task.due is not None:
            self.label.setToolTip(tr("截止 {date}", date=task.due.isoformat()))
        # A postponed one says so, with the date it was first due.
        self.note = _label("", "PromiseNote")
        self.note.setWordWrap(True)
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if task.postponed and task.is_open:
            self.note.setText(tr("原定 {date}，已延期", date=task.first_due.isoformat()))
        self.note.setVisible(bool(self.note.text()))
        text.addWidget(self.label)
        text.addWidget(self.note)
        if task.cancelled:
            pill = (tr("已取消"), "neutral")
        self.pill = _label(pill[0], "Pill")
        self.pill.setProperty("tone", pill[1] or "plain")
        self.pill.setVisible(bool(pill[0]))
        self.menu_button = QToolButton()
        self.menu_button.setObjectName("RowMenu")
        self.menu_button.setText("⋯")
        self.menu_button.setToolTip(tr("更多操作"))
        self.menu_button.setAccessibleName(tr("更多操作：{item}", item=task.title or task.text))
        self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.menu_button)
        self.act_edit = self.menu.addAction(tr("编辑"))
        self.act_postpone = self.menu.addAction(tr("延期…"))
        self.act_postpone.setVisible(task.is_open and task.due is not None)
        self.act_cancel = self.menu.addAction(tr("标为已取消"))
        self.act_cancel.setVisible(task.is_open)
        self.act_reopen = self.menu.addAction(tr("恢复为待办"))
        self.act_reopen.setVisible(task.cancelled)
        self.menu.addSeparator()
        self.act_delete = self.menu.addAction(tr("删除"))
        self.menu_button.setMenu(self.menu)
        h.addWidget(self.check, 0, Qt.AlignmentFlag.AlignTop)
        h.addLayout(text, 1)
        h.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(self.menu_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.on_double_click: Callable[[], None] = lambda: None

    def next_state(self) -> str:
        """What a click on the tick does: open ones get done, the rest reopen."""
        return DONE if self.task.is_open else OPEN

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.on_double_click()
        super().mouseDoubleClickEvent(event)


class _DirectionPicker(QFrame):
    """「我答应对方的 | 对方答应我的」: which list a new item goes to."""

    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for i, direction in enumerate(DIRECTIONS):
            b = QPushButton(tr(GROUP_TITLES[direction]))
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(b, i)
            lay.addWidget(b)
            self.buttons[direction] = b
        self.buttons[MINE].setChecked(True)
        self.group.idClicked.connect(lambda i: self.changed.emit(DIRECTIONS[i]))

    def direction(self) -> str:
        return DIRECTIONS[max(self.group.checkedId(), 0)]

    def set_direction(self, direction: str) -> None:
        self.buttons[direction].setChecked(True)
        self.changed.emit(direction)


class PromisePanel(QWidget):
    """Both lists of follow-ups with a tick each, plus a row to add one.

    Signals carry the item's position in the notes (both lists together);
    the editor checks that the notes still hold the same item there before
    it changes anything."""

    state_changed = Signal(int, str)       # index, OPEN / DONE / CANCELLED
    added = Signal(str, object, str)       # text, due date or None, direction
    edited = Signal(int, str, object)      # index, text, due date or None
    postponed = Signal(int, object)        # index, new due date
    deleted = Signal(int)
    rows_changed = Signal()                # rows rebuilt or swapped: redo the tab order

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PromiseList")
        self.tasks: list[Task] = []
        self.rows: list[_Row] = []
        self.editing: int | None = None
        self._read_only = False
        self._today = dt.date.today()
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 2, 0, 2)
        self.lay.setSpacing(0)
        self.groups: dict[str, QWidget] = {}
        self.group_titles: dict[str, QLabel] = {}
        self.group_lays: dict[str, QVBoxLayout] = {}
        for direction in DIRECTIONS:
            box = QWidget()
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(0)
            title = _label(tr(GROUP_TITLES[direction]), "PromiseGroup")
            title.setContentsMargins(0, 8 if direction == DIRECTIONS[0] else 14, 0, 2)
            v.addWidget(title)
            rows = QVBoxLayout()
            rows.setContentsMargins(0, 0, 0, 0)
            rows.setSpacing(0)
            v.addLayout(rows)
            self.groups[direction] = box
            self.group_titles[direction] = title
            self.group_lays[direction] = rows
            self.lay.addWidget(box)
        self.empty = _label(tr(EMPTY_HINT), "Hint")
        self.empty.setWordWrap(True)
        self.empty.setContentsMargins(0, 6, 0, 6)
        self.add_line = _hairline()
        self.picker = _DirectionPicker()
        self.picker.changed.connect(self._on_direction)
        picker_row = QWidget()
        pr = QHBoxLayout(picker_row)
        pr.setContentsMargins(0, 10, 0, 0)
        pr.addWidget(self.picker)
        pr.addStretch(1)
        self.picker_row = picker_row
        self.entry = _Entry(tr(ADD_PLACEHOLDERS[MINE]), tr("添加"), cancel=False)
        self.entry.setContentsMargins(0, 6, 0, 2)
        self.entry.submitted.connect(self._on_add)
        self.edit_entry: _Entry | _PostponeEntry | None = None
        self.lay.addWidget(self.empty)
        self.lay.addWidget(self.add_line)
        self.lay.addWidget(self.picker_row)
        self.lay.addWidget(self.entry)

    # ------------------------------------------------------------- content
    def set_tasks(self, tasks: list[Task], today: dt.date, due_days: int = rem.DEFAULT_DUE_DAYS) -> None:
        """Show ``tasks``; any row being edited goes back to plain text.
        Keyboard focus on a row stays on the row in that place, so ticking or
        deleting with the keyboard doesn't drop the focus."""
        refocus = self._focused_row()
        self.tasks = list(tasks)
        self._today = today
        self.editing = None
        self.edit_entry = None
        for rows in self.group_lays.values():
            while rows.count():
                w = rows.takeAt(0).widget()
                if w is not None:
                    w.hide()
                    w.deleteLater()
        self.rows = []
        for i, t in enumerate(self.tasks):
            rows = self.group_lays[t.direction if t.direction in self.group_lays else MINE]
            if rows.count():
                rows.addWidget(_hairline())
            row = _Row(t, rem.promise_due(t, today, due_days))
            row.check.clicked.connect(lambda _c=False, i=i, r=row: self.state_changed.emit(i, r.next_state()))
            row.act_edit.triggered.connect(lambda _c=False, i=i: self.start_edit(i))
            row.act_postpone.triggered.connect(lambda _c=False, i=i: self.start_postpone(i))
            row.act_cancel.triggered.connect(lambda _c=False, i=i: self.state_changed.emit(i, CANCELLED))
            row.act_reopen.triggered.connect(lambda _c=False, i=i: self.state_changed.emit(i, OPEN))
            row.act_delete.triggered.connect(lambda _c=False, i=i: self.deleted.emit(i))
            row.on_double_click = lambda i=i: self.start_edit(i)
            rows.addWidget(row)
            self.rows.append(row)
        for direction, box in self.groups.items():
            box.setVisible(self.group_lays[direction].count() > 0)
        self.empty.setVisible(not self.tasks)
        self._apply_read_only()
        self.rows_changed.emit()
        if refocus is not None:
            index, on_menu = refocus
            if self.rows and not self._read_only:
                row = self.rows[min(index, len(self.rows) - 1)]
                (row.menu_button if on_menu else row.check).setFocus()
            elif not self._read_only:
                self.entry.text.setFocus()

    def _focused_row(self) -> tuple[int, bool] | None:
        """The row that has keyboard focus, and whether it is on its ⋯."""
        focus = QApplication.focusWidget()
        if focus is None or not self.isAncestorOf(focus):
            return None
        for i, row in enumerate(self.rows):
            if row.isAncestorOf(focus):
                return i, focus is row.menu_button
        if self.edit_entry is not None and self.edit_entry.isAncestorOf(focus) and self.editing is not None:
            return self.editing, False
        return None

    def rows_in(self, direction: str) -> list[_Row]:
        return [r for r in self.rows if r.task.direction == direction]

    def set_read_only(self, ro: bool) -> None:
        self._read_only = ro
        self._apply_read_only()

    def _apply_read_only(self) -> None:
        ro = self._read_only
        for row in self.rows:
            row.check.setEnabled(not ro)
            row.menu_button.setVisible(not ro)
        self.add_line.setVisible(not ro)
        self.picker_row.setVisible(not ro)
        self.entry.setVisible(not ro)
        self.empty.setText(tr("还没有。") if ro else tr(EMPTY_HINT))

    def reset_input(self) -> None:
        self.entry.clear()

    def direction(self) -> str:
        return self.picker.direction()

    def set_direction(self, direction: str) -> None:
        self.picker.set_direction(direction)

    def _on_direction(self, direction: str) -> None:
        self.entry.text.setPlaceholderText(tr(ADD_PLACEHOLDERS[direction]))

    # ------------------------------------------------------------- editing
    def _on_add(self, text: str, due) -> None:
        self.added.emit(text, due, self.picker.direction())

    def _swap_in(self, index: int, entry: QWidget) -> None:
        """Hide the row at ``index`` and show ``entry`` in its place."""
        if self.editing is not None:
            self.cancel_edit()
        row = self.rows[index]
        rows = self.group_lays[row.task.direction if row.task.direction in self.group_lays else MINE]
        at = rows.indexOf(row)
        row.hide()
        rows.insertWidget(at + 1, entry)
        self.editing = index
        self.edit_entry = entry
        self.rows_changed.emit()

    def start_edit(self, index: int) -> None:
        """Swap the row at ``index`` for a text box and a due date."""
        if self._read_only or not (0 <= index < len(self.rows)):
            return
        row = self.rows[index]
        # 完成, not 保存: this only puts the text back into the unsaved
        # notes; the page's 保存 writes the file (HIG Writing: be clear).
        entry = _Entry(tr("要跟进什么？"), tr("完成"), cancel=True)
        entry.setContentsMargins(0, 4, 0, 4)
        entry.set_values(row.task.title or row.task.text, row.task.due)
        entry.submitted.connect(lambda text, due, i=index: self.edited.emit(i, text, due))
        entry.cancelled.connect(self.cancel_edit)
        self._swap_in(index, entry)
        entry.text.setFocus()
        entry.text.selectAll()

    def start_postpone(self, index: int) -> None:
        """Swap the row at ``index`` for 「延期到」 and a date a week on."""
        if self._read_only or not (0 <= index < len(self.rows)):
            return
        task = self.rows[index].task
        if not task.is_open or task.due is None:
            return
        entry = _PostponeEntry(task, self._today)
        entry.setContentsMargins(0, 4, 0, 4)
        entry.submitted.connect(lambda due, i=index: self.postponed.emit(i, due))
        entry.cancelled.connect(self.cancel_edit)
        self._swap_in(index, entry)
        entry.due.line.setFocus()
        entry.due.line.selectAll()

    def cancel_edit(self) -> None:
        if self.editing is None or self.edit_entry is None:
            return
        entry = self.edit_entry
        row = self.rows[self.editing]
        row.show()
        for rows in self.group_lays.values():
            rows.removeWidget(entry)
        entry.hide()
        entry.deleteLater()
        self.editing = None
        self.edit_entry = None
        self.rows_changed.emit()
        row.check.setFocus()
