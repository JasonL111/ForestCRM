"""The 人情往来 card on the person page.

Exchanges live in the notes, as rows of the 「人情往来」 table.  Like the
promises card, this panel only shows them and asks for changes: the editor
changes the notes and hands the new rows back with ``set_entries``.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

from ..i18n import tr, tr_noop
from ..vault.body import EXCHANGE_TYPES, Exchange

TYPE_LABELS = dict(zip(EXCHANGE_TYPES, (
    tr_noop("送礼"), tr_noop("收礼"), tr_noop("请客"), tr_noop("受邀"), tr_noop("帮忙"), tr_noop("受助"),
)))
TYPE_TIPS = dict(zip(EXCHANGE_TYPES, (
    tr_noop("我送给对方的礼物"), tr_noop("对方送给我的礼物"), tr_noop("我请对方吃饭、喝茶等"),
    tr_noop("对方请我吃饭、喝茶等"), tr_noop("我帮了对方的忙"), tr_noop("对方帮了我的忙"),
)))
ITEM_HINTS = dict(zip(EXCHANGE_TYPES, (
    tr_noop("送了什么，比如：茶叶"), tr_noop("收到什么，比如：一本书"), tr_noop("请了什么，比如：晚餐"),
    tr_noop("对方请了什么，比如：午餐"), tr_noop("帮了什么忙，比如：改简历"),
    tr_noop("对方帮了什么，比如：引荐朋友"),
)))
EMPTY_HINT = tr_noop("还没有。送礼、收礼、请客、帮忙……都可以在这里记一笔。")
ADD = tr_noop("＋ 记一次往来…")
SHOWN = 5          # newest rows shown before 「显示全部」


def type_label(kind: str) -> str:
    """The type as the interface shows it; a type written by hand as is."""
    return tr(TYPE_LABELS[kind]) if kind in TYPE_LABELS else kind


def _label(text: str, name: str, wrap: bool = False) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setText(text)
    lab.setObjectName(name)
    if wrap:
        lab.setWordWrap(True)
        lab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return lab


def _hairline() -> QFrame:
    f = QFrame()
    f.setObjectName("Hairline")
    f.setFrameShape(QFrame.Shape.NoFrame)
    return f


def row_texts(panel: "ExchangePanel") -> list[tuple[str, ...]]:
    """What each shown row says, cell by cell (for tests and screenshots),
    whether the rows are drawn as a table or, when narrow, in two lines."""
    return list(panel.row_values)


def _wrap_min(lab: QLabel, chars: int = 10) -> QLabel:
    """A wrapping cell is never narrower than a word or two, so a narrow
    column can't break its text one character per line."""
    lab.ensurePolished()            # measure with the style sheet's font
    lab.setMinimumWidth(lab.fontMetrics().horizontalAdvance("M" * chars))
    return lab


class ExchangePanel(QWidget):
    """The newest exchanges as a small table, a ⋯ menu on each, and a way to
    record one.  Signals carry the row's place in ``entries`` (file order);
    the editor checks that the notes still hold that row before changing it."""

    add_requested = Signal()
    edit_requested = Signal(int)
    delete_requested = Signal(int)
    rows_changed = Signal()            # rows rebuilt: redo the tab order

    COLUMNS = (tr_noop("日期"), tr_noop("类型"), tr_noop("内容"), tr_noop("场合"),
               tr_noop("金额"), tr_noop("备注"))
    AMOUNT = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ExchangeList")
        self.entries: list[Exchange] = []
        self.shown: list[int] = []            # indexes into entries, top to bottom
        self.menu_buttons: list[QToolButton] = []
        self.heads: list[QLabel] = []
        self.row_labels: list[list[QLabel]] = []   # the labels of each shown row
        self.row_values: list[tuple[str, ...]] = []  # what each shown row says, cell by cell
        self.compact = False                 # two lines per row instead of a table
        self._table_need = 0                 # the table's own minimum width, as last built
        self.show_all = False
        self._read_only = False
        self.has_amounts = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(0)
        self.table = QWidget()
        self.grid = QGridLayout(self.table)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(0)
        self.empty = _label(tr(EMPTY_HINT), "Hint", wrap=True)
        self.empty.setContentsMargins(0, 6, 0, 6)
        self.foot_line = _hairline()
        foot = QWidget()
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(0, 6, 0, 0)
        fl.setSpacing(8)
        self.btn_add = QPushButton(tr(ADD))
        self.btn_add.setObjectName("AddExchange")
        self.btn_add.setProperty("flat", True)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self.add_requested)
        self.btn_more = QPushButton()
        self.btn_more.setProperty("flat", True)
        self.btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_more.clicked.connect(self._toggle_all)
        fl.addWidget(self.btn_add)
        fl.addStretch(1)
        fl.addWidget(self.btn_more)
        self.foot = foot
        lay.addWidget(self.table)
        lay.addWidget(self.empty)
        lay.addWidget(self.foot_line)
        lay.addWidget(foot)
        # The table's minimum must not hold the window wide: below the width
        # it needs, the rows become two lines instead.
        self.setMinimumWidth(self.fontMetrics().horizontalAdvance("M") * 24)

    # ------------------------------------------------------------- content
    def set_entries(self, entries: list[Exchange]) -> None:
        """Show ``entries`` (as written in the notes), newest first."""
        self.entries = list(entries)
        self._rebuild()

    def collapse(self) -> None:
        """Back to the newest rows only (for another person)."""
        self.show_all = False

    def _order(self) -> list[int]:
        """Newest first; undated rows after dated ones, later rows first."""
        def key(i: int):
            d = self.entries[i].day
            return (d is not None, d.toordinal() if d else 0, i)
        return sorted(range(len(self.entries)), key=key, reverse=True)

    def _clear(self) -> None:
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        for c in range(self.grid.columnCount()):
            self.grid.setColumnStretch(c, 0)

    def compact_width(self) -> int:
        """Below this width the table can't keep its cells readable, so each
        row becomes two lines (HIG Lists and tables: when a table is narrow,
        keep content recognizable and easy to read)."""
        return max(self.fontMetrics().horizontalAdvance("M") * 60, self._table_need)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self.compact:
            self._table_need = self.table.minimumSizeHint().width()   # as drawn now
        compact = self.width() < self.compact_width()
        if compact != self.compact:
            self.compact = compact
            self._rebuild()

    def _menu_button(self, i: int, e: Exchange) -> QToolButton:
        btn = QToolButton()
        btn.setObjectName("RowMenu")
        btn.setText("⋯")
        btn.setToolTip(tr("更多操作"))
        btn.setAccessibleName(tr("更多操作：{item}", item=e.item))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(btn)
        menu.addAction(tr("编辑…"), lambda i=i: self.edit_requested.emit(i))
        menu.addAction(tr("删除"), lambda i=i: self.delete_requested.emit(i))
        btn.setMenu(menu)
        self.menu_buttons.append(btn)
        return btn

    def _pill(self, e: Exchange) -> QLabel:
        # Every type gets the same neutral pill: the words already say who
        # gave and who received, and a colour would read as a status (HIG
        # Color: don't rely on colour alone; keep its meaning consistent).
        pill = _label(type_label(e.kind), "Pill")
        pill.setProperty("tone", "neutral")
        if e.kind in TYPE_TIPS:
            pill.setToolTip(tr(TYPE_TIPS[e.kind]))
        return pill

    def _rebuild(self) -> None:
        refocus = self._focused_row()
        self._clear()
        self.menu_buttons = []
        self.heads = []
        self.row_labels = []
        self.row_values = []
        order = self._order()
        self.shown = order if self.show_all else order[:SHOWN]
        self.has_amounts = any(e.amount for e in self.entries)
        if self.compact:
            self._rebuild_compact()
        else:
            self._rebuild_table()
            self.grid.activate()
            self._table_need = self.table.minimumSizeHint().width()
            if self.isVisible() and self.width() < self.compact_width():
                self.compact = True
                self._clear()
                self.menu_buttons, self.heads, self.row_labels, self.row_values = [], [], [], []
                self._rebuild_compact()
        self.table.setVisible(bool(self.entries))
        self.empty.setVisible(not self.entries)
        hidden = len(self.entries) - SHOWN
        self.btn_more.setVisible(hidden > 0)
        self.btn_more.setText(tr("收起") if self.show_all
                              else tr("显示全部 {n} 条", n=len(self.entries)))
        self._apply_read_only()
        self.rows_changed.emit()
        if refocus is not None and not self._read_only:
            if self.menu_buttons:
                self.menu_buttons[min(refocus, len(self.menu_buttons) - 1)].setFocus()
            else:
                self.btn_add.setFocus()

    def _focused_row(self) -> int | None:
        focus = QApplication.focusWidget()
        return self.menu_buttons.index(focus) if focus in self.menu_buttons else None

    def _values(self, e: Exchange) -> tuple[str, ...]:
        cells = [e.date, type_label(e.kind), e.item, e.occasion]
        if self.has_amounts:
            cells.append(e.amount)
        cells.append(e.note)
        return tuple(cells)

    def _rebuild_table(self) -> None:
        columns = [c for k, c in enumerate(self.COLUMNS) if self.has_amounts or k != self.AMOUNT]
        menu_col = len(columns)
        for c, title in enumerate(columns):
            head = _label(tr(title), "ColumnHead")
            head.setContentsMargins(0, 2, 0, 6)
            self.grid.addWidget(head, 0, c)
            self.heads.append(head)
        row = 1
        for i in self.shown:
            e = self.entries[i]
            self.grid.addWidget(_hairline(), row, 0, 1, menu_col + 1)
            row += 1
            date = _label(e.date, "ExchangeDate")
            pill = self._pill(e)
            cells = [date, pill, _wrap_min(_label(e.item, "ExchangeText", wrap=True), 12),
                     _wrap_min(_label(e.occasion, "ExchangeMeta", wrap=True))]
            if self.has_amounts:
                cells.append(_label(e.amount, "ExchangeMeta"))
            cells.append(_wrap_min(_label(e.note, "ExchangeMeta", wrap=True)))
            self.row_labels.append(cells)
            self.row_values.append(self._values(e))
            for c, w in enumerate(cells):
                if w is pill:       # the pill keeps its own height, centred in the row
                    self.grid.addWidget(w, row, c, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                else:
                    w.setContentsMargins(0, 8, 0, 8)
                    self.grid.addWidget(w, row, c, Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self._menu_button(i, e), row, menu_col, Qt.AlignmentFlag.AlignVCenter)
            row += 1
        item_col = 2
        self.grid.setColumnStretch(item_col, 3)
        self.grid.setColumnStretch(item_col + 1, 2)
        self.grid.setColumnStretch(menu_col - 1, 3)

    def _rebuild_compact(self) -> None:
        """Each row as two lines: the date, the type and what it was; then
        the occasion, the amount and the notes in secondary text."""
        row = 0
        for i in self.shown:
            e = self.entries[i]
            if row:
                self.grid.addWidget(_hairline(), row, 0, 1, 2)
                row += 1
            block = QWidget()
            v = QVBoxLayout(block)
            v.setContentsMargins(0, 8, 0, 8)
            v.setSpacing(2)
            first = QHBoxLayout()
            first.setContentsMargins(0, 0, 0, 0)
            first.setSpacing(10)
            date = _label(e.date, "ExchangeDate")
            pill = self._pill(e)
            item = _label(e.item, "ExchangeText", wrap=True)
            first.addWidget(date, 0, Qt.AlignmentFlag.AlignTop)
            first.addWidget(pill, 0, Qt.AlignmentFlag.AlignTop)
            first.addWidget(item, 1)
            v.addLayout(first)
            labels = [date, pill, item]
            meta = " · ".join(x for x in (e.occasion, e.amount if self.has_amounts else "", e.note) if x)
            if meta:
                line = _label(meta, "ExchangeMeta", wrap=True)
                v.addWidget(line)
                labels.append(line)
            self.row_labels.append(labels)
            self.row_values.append(self._values(e))
            self.grid.addWidget(block, row, 0)
            self.grid.addWidget(self._menu_button(i, e), row, 1, Qt.AlignmentFlag.AlignVCenter)
            row += 1
        self.grid.setColumnStretch(0, 1)

    def _toggle_all(self) -> None:
        self.show_all = not self.show_all
        self._rebuild()

    def set_read_only(self, ro: bool) -> None:
        self._read_only = ro
        self._apply_read_only()

    def _apply_read_only(self) -> None:
        ro = self._read_only
        for b in self.menu_buttons:
            b.setVisible(not ro)
        self.btn_add.setVisible(not ro)
        more = not self.btn_more.isHidden()
        self.foot_line.setVisible(not ro or more)
        self.foot.setVisible(not ro or more)
        self.empty.setText(tr("还没有。") if ro else tr(EMPTY_HINT))
