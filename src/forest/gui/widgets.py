"""Small input widgets: tag chips, a date field that may be empty, a switch,
a combo box with its own chevron and a number field with a stepper."""

from __future__ import annotations

import datetime as dt
import re

from PySide6.QtCore import QDate, QEvent, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QSpinBox, QStyle, QStyleOptionSpinBox,
    QCalendarWidget, QDialog, QHBoxLayout, QLabel, QLineEdit, QToolButton, QVBoxLayout,
    QWidget, QDialogButtonBox, QSizePolicy, QLayout,
)
from ..i18n import tr
from ..vault.person import MAX_CONTACT_EVERY, valid_days

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def valid_date_text(text: str) -> bool:
    text = text.strip()
    if text == "":
        return True
    if not _DATE_RE.match(text):
        return False
    try:
        dt.date.fromisoformat(text)
    except ValueError:
        return False
    return True


class ChipLayout(QHBoxLayout):
    """Wrap chips, keeping space for the trailing text field."""

    def minimumSize(self):
        margins = self.contentsMargins()
        size = QSize(0, 0)
        for i in range(self.count()):
            size = size.expandedTo(self.itemAt(i).minimumSize())
        return size + QSize(margins.left() + margins.right(), 0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        QLayout.setGeometry(self, rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        area = rect.marginsRemoved(self.contentsMargins())
        x, y, height = 0, 0, 0
        for i in range(self.count()):
            item = self.itemAt(i)
            hint = item.sizeHint()
            last = i == self.count() - 1
            width = min(hint.width(), area.width())
            if x and x + width > area.width():
                x = 0
                y += height + self.spacing()
                height = 0
            if last:
                width = max(0, area.width() - x)
            if apply:
                item.setGeometry(QRect(area.x() + x, area.y() + y, width, hint.height()))
            x += width + self.spacing()
            height = max(height, hint.height())
        return y + height


class _Chip(QToolButton):
    """A tag chip.  Only its × takes a mouse click, so a click on the text
    can't remove the tag by accident; from the keyboard, Space removes the
    focused chip, which announces itself as 「移除…」."""

    def hitButton(self, pos) -> bool:
        cross = self.fontMetrics().horizontalAdvance("×") + 16
        return self.rect().contains(pos) and pos.x() >= self.width() - cross


class TagEdit(QWidget):
    """Removable chips plus an input box.  Enter or a comma adds a tag;
    Backspace in the empty box removes the last one."""

    changed = Signal()
    removed = Signal(str, int)        # the tag, where it stood (for an undo)

    def __init__(self, parent=None, placeholder: str = tr("输入后回车添加"), chip_inset: int = 0):
        super().__init__(parent)
        self._values: list[str] = []
        # How far in the first chip starts, so that its edge lines up with the
        # text of the fields above and below (see theme.VALUE_INSET).  With no
        # chips the input box needs no inset: its text already sits there.
        self._chip_inset = chip_inset
        self._layout = ChipLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.input = QLineEdit(self)
        self.input.setPlaceholderText(placeholder)
        self.input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.input.returnPressed.connect(self._commit_input)
        self.input.textEdited.connect(self._on_edited)
        self.input.installEventFilter(self)
        self._layout.addWidget(self.input)

    def values(self) -> list[str]:
        pending = self._split(self.input.text())
        return self._values + [p for p in pending if p not in self._values]

    def set_values(self, values: list[str]) -> None:
        self._values = list(values)
        self.input.clear()
        self._rebuild()

    def add(self, text: str) -> None:
        for part in self._split(text):
            if part not in self._values:
                self._values.append(part)
        self._rebuild()
        self.changed.emit()

    def remove(self, text: str) -> None:
        if text in self._values:
            index = self._values.index(text)
            self._values.remove(text)
            self._rebuild()
            self.changed.emit()
            self.removed.emit(text, index)

    def insert(self, index: int, text: str) -> None:
        """Put a tag back where it was (an undo)."""
        if text and text not in self._values:
            self._values.insert(max(0, min(index, len(self._values))), text)
            self._rebuild()
            self.changed.emit()

    def eventFilter(self, obj, event) -> bool:
        if (obj is self.input and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Backspace and not self.input.text()
                and not self.input.isReadOnly() and self._values):
            self.remove(self._values[-1])
            return True
        return super().eventFilter(obj, event)

    def chips(self) -> list[QToolButton]:
        return [w for w in self.findChildren(QToolButton) if w.property("chip") is not None]

    def setReadOnly(self, ro: bool) -> None:
        self.input.setReadOnly(ro)
        for c in self.chips():
            c.setEnabled(not ro)

    # -- internals
    @staticmethod
    def _split(text: str) -> list[str]:
        return [p.strip() for p in re.split(r"[,，、]", text) if p.strip()]

    def _commit_input(self) -> None:
        text = self.input.text()
        self.input.clear()
        if text.strip():
            self.add(text)

    def _on_edited(self, text: str) -> None:
        if re.search(r"[,，、]$", text):
            self._commit_input()
        else:
            self.changed.emit()

    def _rebuild(self) -> None:
        for c in self.chips():
            self._layout.removeWidget(c)
            c.deleteLater()
        for i, v in enumerate(self._values):
            b = _Chip(self)
            b.setText(f"{v}  ×")
            b.setProperty("chip", v)
            b.setToolTip(tr("移除「{tag}」", tag=v))
            b.setAccessibleName(tr("移除「{tag}」", tag=v))
            b.setAutoRaise(False)
            b.clicked.connect(lambda _=False, v=v: self.remove(v))
            self._layout.insertWidget(i, b)
        self._layout.setContentsMargins(self._chip_inset if self._values else 0, 0, 0, 0)


class _CalendarButton(QToolButton):
    """The date field's calendar button: a small drawn calendar, named
    「选择日期…」 for screen readers and in its tooltip (HIG Buttons: an icon
    button needs a label people can find)."""

    def sizeHint(self):
        h = max(26, self.fontMetrics().height() + 10)
        return QSize(h + 4, h)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        from . import theme
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(t.text if self.isEnabled() else t.tertiary)
        pen = QPen(color, 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        c = QRectF(self.rect()).center()
        box = QRectF(c.x() - 7, c.y() - 6, 14, 13)
        p.drawRoundedRect(box, 2.5, 2.5)
        p.drawLine(QPointF(box.left(), box.top() + 4), QPointF(box.right(), box.top() + 4))
        for x in (box.left() + 4, box.right() - 4):
            p.drawLine(QPointF(x, box.top() - 2), QPointF(x, box.top() + 1.5))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for row in (0, 1):
            for col in range(3):
                p.drawEllipse(QPointF(box.left() + 3.5 + col * 3.5, box.top() + 7 + row * 3.2), 0.9, 0.9)
        p.end()


class DateEdit(QWidget):
    """A YYYY-MM-DD text box with a calendar button.  Empty is allowed."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.line = QLineEdit(self)
        self.line.setPlaceholderText("YYYY-MM-DD")
        self.line.textEdited.connect(self._on_edited)
        self.button = _CalendarButton(self)
        self.button.setObjectName("CalendarButton")
        self.button.setToolTip(tr("选择日期…"))
        self.button.setAccessibleName(tr("选择日期…"))
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self.pick)
        lay.addWidget(self.line)
        lay.addWidget(self.button)

    def text(self) -> str:
        return self.line.text()

    def setText(self, text: str) -> None:
        self.line.setText(text)
        self._style()

    def is_valid(self) -> bool:
        return valid_date_text(self.line.text())

    def setReadOnly(self, ro: bool) -> None:
        self.line.setReadOnly(ro)
        self.button.setEnabled(not ro)

    def set_date(self, day: dt.date | None) -> None:
        self.line.setText(day.isoformat() if day else "")
        self._style()
        self.changed.emit()

    def pick(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("选择日期"))
        cal = QCalendarWidget(dlg)
        cal.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        if self.is_valid() and self.line.text().strip():
            d = dt.date.fromisoformat(self.line.text().strip())
            cal.setSelectedDate(QDate(d.year, d.month, d.day))
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dlg)
        box.button(QDialogButtonBox.StandardButton.Ok).setText(tr("选定"))
        box.button(QDialogButtonBox.StandardButton.Ok).setProperty("primary", True)
        box.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("取消"))
        clear = box.addButton(tr("清空"), QDialogButtonBox.ButtonRole.ResetRole)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        clear.clicked.connect(lambda: dlg.done(2))
        cal.activated.connect(lambda _d: dlg.accept())
        cal.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        cal.setGridVisible(False)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(16, 16, 16, 14)
        v.setSpacing(12)
        v.addWidget(cal)
        v.addWidget(box)
        r = dlg.exec()
        if r == QDialog.DialogCode.Accepted:
            q = cal.selectedDate()
            self.set_date(dt.date(q.year(), q.month(), q.day()))
        elif r == 2:
            self.set_date(None)

    def _on_edited(self, _text: str) -> None:
        self._style()
        self.changed.emit()

    def _style(self) -> None:
        self.line.setProperty("invalid", not self.is_valid())
        self.line.style().unpolish(self.line)
        self.line.style().polish(self.line)
        self.line.setToolTip("" if self.is_valid() else tr("日期要写成 YYYY-MM-DD，或者留空"))


class DaysEdit(QWidget):
    """联系频率: a number of days, or empty for no reminder.  The words after
    the box say what the number does, or how to turn the reminder on."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.line = QLineEdit(self)
        self.line.setObjectName("DaysEdit")
        self.line.setPlaceholderText(tr("不提醒"))
        fm = self.line.fontMetrics()
        self.line.setFixedWidth(max(fm.horizontalAdvance("0" * 5), fm.horizontalAdvance(tr("不提醒"))) + 24)
        self.line.textEdited.connect(self._on_edited)
        self.suffix = QLabel(self)
        self.suffix.setObjectName("FieldHint")   # styled like a label, but not one
        self.suffix.setTextFormat(Qt.TextFormat.PlainText)
        self.suffix.setWordWrap(True)
        lay.addWidget(self.line)
        lay.addWidget(self.suffix, 1)
        self._style()

    def text(self) -> str:
        return self.line.text()

    def setText(self, text: str) -> None:
        self.line.setText(text)
        self._style()

    def is_valid(self) -> bool:
        return valid_days(self.line.text())

    def setReadOnly(self, ro: bool) -> None:
        self.line.setReadOnly(ro)
        self._style()

    def setFocus(self) -> None:
        self.line.setFocus()

    def _on_edited(self, _text: str) -> None:
        self._style()
        self.changed.emit()

    def _style(self) -> None:
        ok = self.is_valid()
        self.line.setProperty("invalid", not ok)
        self.line.style().unpolish(self.line)
        self.line.style().polish(self.line)
        self.line.setToolTip("" if ok else tr("要写成 1 到 {max} 之间的天数，或者留空", max=MAX_CONTACT_EVERY))
        if self.line.text().strip():
            self.suffix.setText(tr("天没联系就提醒"))
        else:
            self.suffix.setText("" if self.line.isReadOnly() else tr("填天数就开启提醒，比如 30"))


class Switch(QCheckBox):
    """An on/off switch: a rounded track with a sliding knob."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.sizeHint())

    def sizeHint(self):
        return QSize(46, 30)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        from . import theme
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        on = self.isChecked()
        if self.hasFocus():
            p.setPen(QPen(QColor(t.accent), 2))
            p.drawRoundedRect(QRectF(1, 1, 44, 28), 14, 14)
            p.setPen(Qt.PenStyle.NoPen)
        p.translate(4, 4)
        track = QColor(t.accent if on else t.tertiary)
        if not self.isEnabled():
            track.setAlphaF(0.45)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 0, 38, 22), 11, 11)
        p.setBrush(QColor(t.accent_text if on else "#ffffff"))
        x = 18 if on else 2
        p.drawEllipse(QRectF(x, 2, 18, 18))
        p.end()


class ChevronCombo(QComboBox):
    """A combo box that draws its own small chevron, since the styled
    drop-down in the theme hides the native arrow."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        from . import theme
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(t.secondary), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        x, y = self.width() - 15.0, self.height() / 2.0
        p.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])
        p.end()


class Stepper(QSpinBox):
    """A number field with a small up/down stepper (HIG Steppers: a stepper
    sits beside a field that shows its value).  The theme hides Qt's own
    arrows, which the styled field would draw broken, so the chevrons are
    drawn here, dimmed at either end of the range."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        from . import theme
        t = theme.current()
        opt = QStyleOptionSpinBox()
        self.initStyleOption(opt)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.stepEnabled()
        for sub, up, flag in ((QStyle.SubControl.SC_SpinBoxUp, True, QSpinBox.StepEnabledFlag.StepUpEnabled),
                              (QStyle.SubControl.SC_SpinBoxDown, False, QSpinBox.StepEnabledFlag.StepDownEnabled)):
            r = self.style().subControlRect(QStyle.ComplexControl.CC_SpinBox, opt, sub, self)
            on = self.isEnabled() and bool(enabled & flag)
            pen = QPen(QColor(t.secondary if on else t.border), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            x = r.center().x() - 2.0
            y = r.bottom() - 2.0 if up else r.top() + 2.0
            d = -1 if up else 1
            p.drawPolyline([QPointF(x - 3.5, y), QPointF(x, y + 3 * d), QPointF(x + 3.5, y)])
        p.end()
