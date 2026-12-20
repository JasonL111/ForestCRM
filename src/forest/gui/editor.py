"""The person page: a profile header, grouped field cards, promises, notes.

The Person's Document is the single source of truth.  The 资料 page edits its
frontmatter and the 笔记 page its Markdown body.  ``flush()`` copies only
the widgets whose value differs from what was loaded into the Document, so a
field you did not touch is never rewritten.  ``refresh()`` loads the widgets
again from the Document.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolButton, QVBoxLayout,
    QWidget,
)

from .. import important_dates as dates
from .. import reminders as rem
from ..i18n import language, tr, tr_noop
from ..vault import body as bodyops
from ..vault.frontmatter import FrontmatterError, _yaml_printable
from ..vault.library import sha256
from ..vault.person import CONTACT_FIELDS, MAX_CONTACT_EVERY, VALIDATORS, Person, parse_days, valid_days
from . import labels as L
from . import theme
from .important_dates import DateDialog, REPEAT_LABELS, lead_label
from .people import detail_line
from .preview import SafeBrowser
from .exchanges import ExchangePanel
from .promises import PromisePanel
from .widgets import DateEdit, DaysEdit, TagEdit, valid_date_text

TEXT, LIST, DATE, DAYS = "text", "list", "date", "days"

KINDS: list[tuple[str, str]] = [
    ("name", TEXT),
    ("aliases", LIST),
    ("tags", LIST),
    ("email", LIST),
    ("phone", LIST),
    ("contact_every", DAYS),  # 联系频率: empty = no reminder
    ("role", TEXT),
    ("org", TEXT),
    ("field", TEXT),
    ("met", DATE),
    ("met_via", TEXT),
    ("introduced_by", TEXT),
    ("hometown", TEXT),
    ("birthday", TEXT),      # free text: people write 1998, 2007/11 or 1998-05-20
    ("location", TEXT),      # 常驻地; took the place of timezone
    ("language", TEXT),
    ("last_contact", DATE),
    ("next_contact", DATE),
    ("next_reason", TEXT),
]
KNOWN_FIELDS: list[tuple[str, str, str]] = [(k, L.FIELD_LABELS[k], kind) for k, kind in KINDS]
_KNOWN = {k for k, _, _ in KNOWN_FIELDS}

GROUPS: list[tuple[str, list[str]]] = [
    (L.GROUP_IDENTITY, ["name", "aliases", "tags"]),
    (L.GROUP_INFO, ["hometown", "birthday", "age", "location", "language"]),
    (L.GROUP_CONTACT, ["email", "phone", "contact_every"]),
    (L.GROUP_WORK, ["role", "org", "field"]),
    (L.GROUP_OTHER, ["met", "met_via", "introduced_by"]),  # other keys follow
]
field_label = L.field_label
# The two growing activity lists (待跟进事项, 人情往来) come after all the
# field cards, so the profile's fields stay together and near the top (HIG
# Layout: group related items; order content by importance).
PROMISES_AFTER = L.GROUP_OTHER
# last_contact / next_contact / next_reason are kept in the file untouched but
# not shown as fields: contact is logged with 记一次互动, which sets last_contact.
HIDDEN_KEYS = {"last_contact", "next_contact", "next_reason"}
COLUMN_WIDTH = 720
LABEL_WIDTH = 84


def label_width() -> int:
    """The profile's label column: 84 px, or wider when a known field's
    label needs it (English labels run longer, e.g. "Introduced by")."""
    font = QApplication.font()
    key = (language(), font.key())
    if key not in _label_widths:
        fm = QFontMetrics(font)
        need = max(fm.horizontalAdvance(field_label(k)) for k in L.FIELD_LABELS) + 2
        _label_widths[key] = max(LABEL_WIDTH, need)
    return _label_widths[key]


_label_widths: dict[tuple[str, str], int] = {}


def _ask_date(parent: QWidget, today: dt.date,
              current: dates.ImportantDate | None) -> dates.ImportantDate | None:
    dialog = DateDialog(parent, today, current)
    return dialog.entry if dialog.exec() else None


def _as_list(v) -> list[str]:
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, list) else [v]


def _single_line_ok(s: str) -> bool:
    return all(_yaml_printable(c) for c in s)


@dataclass
class _Binding:
    key: str
    kind: str
    widget: QWidget
    original: object          # value as loaded (None if the key was absent)
    editable: bool

    def current(self):
        if self.kind == LIST:
            return self.widget.values()
        return self.widget.text()

    def unchanged(self) -> bool:
        cur = self.current()
        if self.kind == LIST:
            return cur == _as_list(self.original)
        return cur == ("" if self.original is None else self.original)


def _label(text: str, name: str) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setText(text)
    lab.setObjectName(name)
    return lab


def _inset_label(text: str, name: str) -> QLabel:
    """A label in a card's value column, its text where a field's text sits."""
    lab = _label(text, name)
    lab.setContentsMargins(theme.VALUE_INSET, 0, 0, 0)
    return lab


def _hairline() -> QFrame:
    f = QFrame()
    f.setObjectName("Hairline")
    f.setFrameShape(QFrame.Shape.NoFrame)
    return f


class _Card(QFrame):
    """A rounded card with rows separated by inset hairlines."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 6, 0, 6)
        self.lay.setSpacing(0)
        self._rows = 0

    def add_row(self, label: str | None, widget: QWidget, inset: int | None = None) -> None:
        if self._rows:
            sep = QHBoxLayout()
            if inset is None:
                inset = 18 + (label_width() + 12 if label is not None else 0)
            sep.setContentsMargins(inset, 0, 0, 0)
            sep.addWidget(_hairline())
            self.lay.addLayout(sep)
        row = QHBoxLayout()
        row.setContentsMargins(18, 7, 18, 7)
        row.setSpacing(12)
        if label is not None:
            lab = _label(label, "FieldLabel")
            lab.setFixedWidth(label_width())
            lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(lab)
            name_field(lab, widget, label)
        row.addWidget(widget, 1)
        self.lay.addLayout(row)
        self._rows += 1


def focus_target(widget: QWidget) -> QWidget:
    """The part of a compound field that takes the keyboard: the text box of
    a DateEdit or DaysEdit, the input of a TagEdit, a path row's edit."""
    for attr in ("line", "input", "edit"):
        inner = getattr(widget, attr, None)
        if isinstance(inner, QWidget):
            return inner
    return widget


def name_field(label: QLabel, widget: QWidget, text: str) -> None:
    """Tie a row's visible label to its field, so a screen reader announces
    the field by that label and the label's mnemonic focuses it (HIG
    Accessibility: label every element)."""
    target = focus_target(widget)
    label.setBuddy(target)
    for w in {widget, target}:
        if not w.accessibleName():
            w.setAccessibleName(text)


class _Segmented(QFrame):
    def __init__(self, labels: list[str], parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        for i, text in enumerate(labels):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(b, i)
            lay.addWidget(b)
            self.buttons.append(b)
        self.buttons[0].setChecked(True)


def _same(task: bodyops.Task) -> tuple:
    """What makes two reads of a follow-up the same item in the same place."""
    return task.state, task.direction, task.text


def _centered(widget: QWidget) -> QWidget:
    """Wrap ``widget`` so that it stays a readable column in the middle."""
    outer = QWidget()
    h = QHBoxLayout(outer)
    h.setContentsMargins(28, 0, 28, 0)
    h.addStretch(1)
    widget.setMaximumWidth(COLUMN_WIDTH)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    h.addWidget(widget, 100)
    h.addStretch(1)
    return outer


class _AvatarButton(QPushButton):
    """Keep the original image for high-DPI display and clear it on lock."""

    def __init__(self):
        super().__init__()
        self.setObjectName("PersonAvatar")
        self.set_clickable(False)

    def set_clickable(self, on: bool) -> None:
        self.setEnabled(on)
        self.setCursor(Qt.CursorShape.PointingHandCursor if on else Qt.CursorShape.ArrowCursor)
        self.setToolTip(tr("点击更换头像") if on else "")
        self.setAccessibleName(self.toolTip() or tr("头像"))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        # The ring is drawn here, round like the picture: a style sheet's
        # border on a button this size comes out square (HIG Focus and
        # selection: a 2 px ring that follows the control's shape).
        if not self.isEnabled() or not (self.hasFocus() or self.underMouse()):
            return
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(t.focus_ring if self.hasFocus() else t.secondary), 2))
        p.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        p.end()

    def setPixmap(self, image):
        self._image = image
        self.setIconSize(image.deviceIndependentSize().toSize())
        self.setIcon(QIcon(image))

    def pixmap(self):
        return self._image

    def clear(self):
        self._image = None
        self.setIcon(QIcon())


class PersonEditor(QWidget):
    edited = Signal()                 # any widget edited by the user
    message = Signal(str)             # short notice for the status bar
    avatar_clicked = Signal()         # the header avatar was clicked
    add_field_requested = Signal()    # 「添加资料」 was clicked
    exchange_edit_requested = Signal(int)   # ⋯ 编辑 on a 人情往来 row

    def __init__(self, parent=None, confirm_link: Callable[[str], bool] | None = None,
                 today: Callable[[], dt.date] = dt.date.today):
        super().__init__(parent)
        self.setObjectName("Content")
        self.person: Person | None = None
        self._bindings: list[_Binding] = []
        self._body_touched = False
        self._loading = False
        self._today = today
        self._tasks: list[bodyops.Task] = []
        self._exchanges: list[bodyops.Exchange] = []
        self.due_days: Callable[[], int] = lambda: rem.DEFAULT_DUE_DAYS
        # Asks for an important date; the window can answer through its
        # Prompter, like the exchange dialog.
        self.ask_important_date: Callable[[dt.date, dates.ImportantDate | None],
                                          dates.ImportantDate | None] = \
            lambda today, current: _ask_date(self, today, current)

        # ---- header
        self.avatar_image: Callable[[str], object] = lambda stem: None   # own picture, if any
        self.avatar = _AvatarButton()
        self.avatar.setFixedSize(76, 76)
        self.avatar.clicked.connect(self.avatar_clicked)
        self.title = _label("", "Display")
        self.subtitle = _label("", "Subtitle")
        self.hint = _label("", "Hint")
        for lab in (self.title, self.subtitle, self.hint):
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addStretch(1)
        names.addWidget(self.title)
        names.addWidget(self.subtitle)
        names.addWidget(self.hint)
        names.addStretch(1)

        self.btn_contact = QPushButton(tr("记一次互动…"))
        self.btn_exchange = QPushButton(tr("记一次往来…"))
        for b in (self.btn_contact, self.btn_exchange):
            b.setProperty("pill", True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)

        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(self.avatar)
        top.addLayout(names, 1)
        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(10)
        self.header_actions.addWidget(self.btn_contact)
        self.header_actions.addWidget(self.btn_exchange)
        # Stacked under the name, the buttons keep their own width, at the left.
        self.header_actions.addStretch(1)
        self.header_row = QHBoxLayout()
        self.header_row.setSpacing(12)
        self.header_row.addLayout(top, 1)
        self.header_row.addLayout(self.header_actions)
        self.title.setWordWrap(True)
        # A long name wraps instead of setting the window's minimum width.
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.subtitle.setWordWrap(True)
        self.hint.setWordWrap(True)

        self.tabs = _Segmented([tr("资料"), tr("笔记")])
        self.btn_profile, self.btn_notes = self.tabs.buttons
        self.save_state = _label("", "SaveState")
        self.btn_save = QPushButton(tr("保存"))
        self.btn_save.setProperty("primary", True)
        self.btn_save.setToolTip("Ctrl+S")
        self.btn_save.setEnabled(False)
        bar = QHBoxLayout()
        bar.addWidget(self.tabs)
        bar.addStretch(1)
        bar.addWidget(self.save_state)
        bar.addSpacing(8)
        bar.addWidget(self.btn_save)

        self.banner = _label("", "Banner")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)

        # After a delete on this page: what went, and a way to take it back
        # (HIG Undo and redo; Forest's rule: undo rather than confirm).  It
        # stays until the next delete, a save, or another person.
        self._undo = None
        self.undo_bar = QFrame()
        self.undo_bar.setObjectName("UndoBar")
        ub = QHBoxLayout(self.undo_bar)
        ub.setContentsMargins(14, 6, 8, 6)
        self.undo_label = _label("", "UndoText")
        self.undo_label.setWordWrap(True)
        self.undo_button = QPushButton(tr("撤销"))
        self.undo_button.setProperty("flat", True)
        self.undo_button.setToolTip("Ctrl+Z")
        self.undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_button.clicked.connect(self.undo)
        ub.addWidget(self.undo_label, 1)
        ub.addWidget(self.undo_button, 0)
        self.undo_bar.hide()
        # Ctrl+Z outside a text box reaches undo() through the window's
        # Edit › Undo (a second shortcut here would make Ctrl+Z ambiguous).

        header = QWidget()
        hv = QVBoxLayout(header)
        hv.setContentsMargins(4, 32, 4, 12)
        hv.setSpacing(14)
        hv.addLayout(self.header_row)
        hv.addWidget(self.banner)
        hv.addLayout(bar)
        hv.addWidget(self.undo_bar)
        self._header, self._header_top, self._header_bar = header, top, bar

        # ---- profile page
        self.column = QWidget()
        self.column_lay = QVBoxLayout(self.column)
        self.column_lay.setContentsMargins(0, 8, 0, 28)
        self.column_lay.setSpacing(10)
        # 待跟进事项: tick, add, edit, postpone, cancel and delete follow-ups,
        # both ways.  They are stored as task lines in the notes, so every
        # change goes through the notes.
        self.promises = PromisePanel()
        self.promises.state_changed.connect(self.set_task_state)
        self.promises.added.connect(self.add_task)
        self.promises.edited.connect(self.edit_task)
        self.promises.postponed.connect(self.postpone_task)
        self.promises.deleted.connect(self.delete_task)
        self.promises.rows_changed.connect(self._fix_tab_order)
        # The promise panel outlives each rebuilt form (so a half-typed promise
        # survives a save).  Between forms it waits inside this hidden holder:
        # a widget with no parent that is shown becomes a window of its own.
        self._parked = QWidget(self)
        self._parked.hide()
        self.promises.setParent(self._parked)
        # 人情往来: rows of a table in the notes, shown newest first.  Adding
        # and editing open the exchange dialog (the window does that).
        self.exchanges = ExchangePanel(self._parked)
        self.exchanges.add_requested.connect(self.btn_exchange.click)
        self.exchanges.edit_requested.connect(self.exchange_edit_requested)
        self.exchanges.delete_requested.connect(self.delete_exchange)
        self.exchanges.rows_changed.connect(self._fix_tab_order)
        self.btn_delete = QPushButton(tr("删除…"), self._parked)
        self.btn_delete.setProperty("danger", True)
        self.btn_delete.setToolTip(tr("移入回收站，可恢复"))
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        profile = QScrollArea()
        profile.setWidgetResizable(True)
        profile.setFrameShape(QFrame.Shape.NoFrame)
        profile.setWidget(_centered(self.column))

        # ---- notes page
        self.body_edit = QPlainTextEdit()
        self.body_edit.setObjectName("BodyEdit")
        self.body_edit.document().setDocumentMargin(20)
        self.body_edit.textChanged.connect(self._on_body_changed)
        self.preview = SafeBrowser(confirm=confirm_link)
        self.preview.setObjectName("Preview")
        self.preview.document().setDocumentMargin(20)
        self.body_stack = QStackedWidget()
        self.body_stack.addWidget(self.body_edit)
        self.body_stack.addWidget(self.preview)
        self.btn_preview = QPushButton(tr("预览"))
        self.btn_preview.setCheckable(True)
        self.btn_preview.setProperty("flat", True)
        self.btn_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview.toggled.connect(self._toggle_preview)
        notes_col = QWidget()
        nl = QVBoxLayout(notes_col)
        nl.setContentsMargins(0, 4, 0, 24)
        nl.setSpacing(6)
        nrow = QHBoxLayout()
        nrow.addWidget(_label("Markdown", "Hint"))
        nrow.addStretch(1)
        nrow.addWidget(self.btn_preview)
        nl.addLayout(nrow)
        nl.addWidget(self.body_stack, 1)
        notes = _centered(notes_col)

        self.pages = QStackedWidget()
        self.pages.addWidget(profile)
        self.pages.addWidget(notes)
        self.tabs.group.idClicked.connect(self.pages.setCurrentIndex)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(_centered(header))
        lay.addWidget(self.pages, 1)
        self.set_person(None)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_header()

    def _layout_header(self) -> None:
        """Name and actions side by side when they fit, else stacked."""
        direction = QBoxLayout.Direction
        for w in (self.title, self.btn_contact, self.btn_exchange):
            w.ensurePolished()          # measure with the style sheet's font
        available = min(COLUMN_WIDTH, self.width() - 56) - 8
        actions = self.btn_contact.sizeHint().width() + self.btn_exchange.sizeHint().width() + 10
        # The name as it is (up to most of the row): a long name puts the
        # actions on a row of their own instead of squeezing into a column.
        name = self.title.fontMetrics().horizontalAdvance(self.title.text() or "M" * 16)
        identity = max(self.avatar.width() + 16 + min(name, int(available * 0.6)),
                       self._header_top.minimumSize().width())
        # (24: the row's spacing plus room for the measured name to breathe.)
        self.header_row.setDirection(direction.TopToBottom if available < identity + actions + 24
                                     else direction.LeftToRight)
        self.header_actions.setDirection(direction.TopToBottom if available < actions
                                         else direction.LeftToRight)
        # The header asks only for what it needs once stacked, so the
        # side-by-side row never holds the window wider than that (HIG
        # Layout: adapt gracefully); it stacks before it would be squeezed.
        widest = max(b.sizeHint().width() for b in (self.btn_contact, self.btn_exchange))
        margins = self._header.layout().contentsMargins()
        self._header.setMinimumWidth(max(widest, self._header_top.minimumSize().width(),
                                         self._header_bar.minimumSize().width())
                                     + margins.left() + margins.right())

    def show_page(self, index: int) -> None:
        self.tabs.buttons[index].setChecked(True)
        self.pages.setCurrentIndex(index)

    # ------------------------------------------------------------- loading
    def set_person(self, person: Person | None) -> None:
        if person is not self.person:
            self.promises.reset_input()
            self.exchanges.collapse()
            self.clear_undo()
        self.person = person
        self.refresh()

    def refresh(self) -> None:
        self._loading = True
        try:
            self._build_form()
            p = self.person
            self.body_edit.setPlainText(p.body if p else "")
            self._body_touched = False
            self._refresh_tasks(force=True)
            self._refresh_exchanges(force=True)
            if self.btn_preview.isChecked():
                self._render_preview()
            ro = p is None or p.read_only_reason is not None
            self.body_edit.setReadOnly(ro)
            self.btn_contact.setEnabled(not ro)
            self.btn_exchange.setEnabled(not ro)
            self.promises.set_read_only(ro)
            self.exchanges.set_read_only(ro)
            if p is not None and p.read_only_reason:
                reason = {"symlink": tr("这是一个软链接文件"), "unclosed": tr("frontmatter 没有闭合的 ---")}
                self.show_banner(tr("只读：{reason}，应用不会修改它。", reason=reason.get(p.read_only_reason, p.read_only_reason)))
            else:
                self.hide_banner()
            self._update_header()
            self.set_dirty(False)
            self.clear_undo()
            self._fix_tab_order()
        finally:
            self._loading = False

    # ----------------------------------------------------------- keyboard
    def _focus_chain(self) -> list[QWidget]:
        """The profile's controls that take Tab, top to bottom as drawn."""
        out: list[QWidget] = []

        def walk_layout(lay: QLayout) -> None:
            for i in range(lay.count()):
                item = lay.itemAt(i)
                if item.widget() is not None:
                    walk_widget(item.widget())
                elif item.layout() is not None:
                    walk_layout(item.layout())

        def walk_widget(w: QWidget) -> None:
            if w.isHidden():
                return
            if w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.isEnabled():
                out.append(w)
            if w.layout() is not None:
                walk_layout(w.layout())

        walk_layout(self.column_lay)
        return out

    def _fix_tab_order(self) -> None:
        """Rows built after the form (follow-ups, exchanges, important
        dates) would come last in the Tab order; put the whole profile back
        in the order it is drawn (HIG Keyboards)."""
        chain = self._focus_chain()
        prev: QWidget = self.btn_save
        for w in [self.undo_button] if not self.undo_bar.isHidden() else []:
            QWidget.setTabOrder(prev, w)
            prev = w
        for w in chain:
            QWidget.setTabOrder(prev, w)
            prev = w

    def _clear_form(self) -> None:
        self.btn_add_field = None
        self.age_label = None
        self.birthday_status = None
        self._date_rows = None
        self.promises.setParent(self._parked)
        self.exchanges.setParent(self._parked)
        self.btn_delete.setParent(self._parked)
        self.btn_delete.hide()
        while self.column_lay.count():
            item = self.column_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._bindings = []

    def _add_section(self, title: str, card: QWidget) -> None:
        head = _label(title, "CardTitle")
        head.setContentsMargins(4, 20, 0, 2)
        self.column_lay.addWidget(head)
        self.column_lay.addWidget(card)

    def _build_form(self) -> None:
        self._clear_form()
        p = self.person
        self.btn_delete.setEnabled(p is not None)
        if p is None:
            self.column_lay.addStretch(1)
            return
        doc = p.doc
        read_only_person = p.read_only_reason is not None
        promises_added = False
        if not doc.has_frontmatter:
            note = _Card()
            note.add_row(None, _label(tr("这个文件没有 frontmatter，只能在「笔记」里编辑正文。"), "Hint"))
            self._add_section(tr("资料"), note)
        else:
            labels = {k: (lab, kind) for k, lab, kind in KNOWN_FIELDS}
            extras = [k for k in doc.keys() if k not in _KNOWN and k not in ("age", dates.KEY)
                      and not self._retired(k)]
            for title, keys in GROUPS:
                if title == L.GROUP_OTHER:
                    keys = keys + extras
                card = _Card()
                for key in keys:
                    if key == "age":
                        # Worked out from the birthday, so read-only, but drawn
                        # as a field like its neighbours: same font, same
                        # column, same row height.
                        self.age_label = QLineEdit()
                        self.age_label.setObjectName("AgeValue")
                        self.age_label.setReadOnly(True)
                        # Not a field to fill in: say where the value comes from.
                        self.age_label.setPlaceholderText(tr("填写完整生日后自动计算"))
                        self.age_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                        self.age_label.setAccessibleName(field_label(key))
                        card.add_row(field_label(key), self.age_label)
                        continue
                    kind = labels[key][1] if key in labels else None
                    label = field_label(key)
                    present = doc.has(key)
                    original = doc.get(key) if present else None
                    editable = doc.is_editable(key) and not read_only_person
                    if kind is None:
                        kind = LIST if isinstance(original, list) else TEXT
                    if kind in (DATE, TEXT, DAYS) and isinstance(original, list):
                        kind = LIST
                    if isinstance(original, str) and not _single_line_ok(original):
                        editable = False
                    widget = self._make_widget(kind, original, editable, present, key)
                    if isinstance(widget, TagEdit):
                        widget.removed.connect(lambda v, i, k=key, w=widget: self._tag_removed(k, w, v, i))
                    if key == "birthday" and isinstance(widget, QLineEdit):
                        widget.textChanged.connect(self.refresh_date_display)
                    shown = widget
                    if key not in _KNOWN and not read_only_person:
                        shown = self._with_remove(widget, key)
                    card.add_row(label, shown)
                    self._bindings.append(_Binding(key, kind, widget, original,
                                                   editable and widget.isEnabled()))
                if title == L.GROUP_OTHER and not read_only_person:
                    self.btn_add_field = QPushButton(tr(L.ADD_FIELD))
                    self.btn_add_field.setObjectName("AddField")
                    self.btn_add_field.setProperty("flat", True)
                    self.btn_add_field.setCursor(Qt.CursorShape.PointingHandCursor)
                    self.btn_add_field.clicked.connect(self.add_field_requested)
                    row = QWidget()
                    rl = QHBoxLayout(row)
                    rl.setContentsMargins(0, 0, 0, 0)
                    rl.addWidget(self.btn_add_field)
                    rl.addStretch(1)
                    card.add_row("", row)
                self._add_section(tr(title), card)
                if title == L.GROUP_INFO:
                    self._add_important_dates()
                if title == PROMISES_AFTER:
                    self._add_promises()
                    self._add_exchanges()
                    promises_added = True
        if not promises_added:
            self._add_promises()
            self._add_exchanges()
        # (btn_add_field is rebuilt with the form; None when there is none.)
        self.column_lay.addStretch(1)
        self.column_lay.addSpacing(20)
        self.column_lay.addWidget(self.btn_delete, 0, Qt.AlignmentFlag.AlignRight)
        self.btn_delete.show()

    def _retired(self, key: str) -> bool:
        """An empty field from an older template that is no longer built in."""
        doc = self.person.doc
        return (key in L.RETIRED_WHEN_EMPTY and doc.is_editable(key)
                and not _as_list(doc.get(key)))

    def _with_remove(self, widget: QWidget, key: str) -> QWidget:
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        h.addWidget(widget, 1)
        btn = QToolButton()
        btn.setObjectName("RemoveField")
        btn.setText("×")
        btn.setAutoRaise(True)
        btn.setToolTip(tr(L.REMOVE_FIELD_TIP))
        btn.setAccessibleName(tr("{tip}：{label}", tip=tr(L.REMOVE_FIELD_TIP), label=field_label(key)))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setProperty("field_key", key)
        btn.clicked.connect(lambda _=False, k=key: self.remove_field(k))
        h.addWidget(btn)
        # The row's label names the field inside, not this holder.
        box.edit = focus_target(widget)
        return box

    def remove_buttons(self) -> dict[str, QToolButton]:
        return {b.property("field_key"): b for b in self.column.findChildren(QToolButton)
                if b.objectName() == "RemoveField"}

    # ------------------------------------------------- adding and removing
    def check_field_name(self, name: str) -> str:
        """Why ``name`` can't be added as a field; "" if it can."""
        p = self.person
        if not name.strip():
            return tr(L.ERR_NAME_EMPTY)
        key = L.key_for_name(name, p.doc.keys() if p else [])
        if key is None:
            return tr(L.ERR_NAME_FORM)
        if key in ("age", dates.KEY):
            return tr("请在资料页管理年龄和重要日期。")
        if key in HIDDEN_KEYS:
            return tr("「{label}」由「记一次互动」自动填写", label=field_label(key))
        if p is not None and p.doc.has(key) and not p.doc.is_editable(key):
            return tr("「{label}」是多行写法，请在文本编辑器里修改", label=field_label(key))
        return ""

    def add_field(self, name: str, value: str) -> str:
        """Add a 资料 field named ``name`` (a label or a key).  A field that
        is already there gets the value instead.  Returns an error or ""."""
        p = self.person
        if p is None or p.read_only_reason or not p.doc.has_frontmatter:
            return tr("这个文件不能添加资料")
        err = self.check_field_name(name)
        if err:
            return err
        key = L.key_for_name(name, p.doc.keys())
        value = value.strip()
        b = self.binding(key)
        if b is not None:
            if not b.editable:
                return tr("「{label}」在界面里只读", label=field_label(key))
            if value:
                if b.kind == LIST:
                    b.widget.add(value)
                else:
                    b.widget.setText(value)
                self._on_edited()
            self.message.emit(tr(L.MSG_FIELD_EXISTS, label=field_label(key)))
            (b.widget.input if b.kind == LIST else b.widget).setFocus()
            return ""
        self.flush()
        try:
            p.set(key, value)
        except (ValueError, TypeError, FrontmatterError):
            return tr("内容里有没法写进文件的字符")
        self.refresh()
        self.edited.emit()
        b = self.binding(key)
        if b is not None:
            b.widget.setFocus()
        return ""

    def remove_field(self, key: str) -> None:
        """Take a custom field out of the file (on the next save)."""
        p = self.person
        if p is None or p.read_only_reason or key in _KNOWN:
            return
        self.flush()
        if p.doc.remove(key):
            p.dirty = True
            self.refresh()
            self.edited.emit()

    def _add_important_dates(self) -> None:
        card = _Card()
        self.birthday_status = _inset_label("", "Hint")
        self.birthday_status.setWordWrap(True)
        card.add_row(None, self.birthday_status)
        self._date_rows = QWidget()
        lay = QVBoxLayout(self._date_rows)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        card.add_row(None, self._date_rows)
        self._add_section(tr("重要日期"), card)
        self.refresh_date_display()
        self._refresh_important_date_rows()

    def refresh_date_display(self, *_args) -> None:
        if self.age_label is None:
            return
        birthday = dates.full_date(self._value("birthday"))
        age = dates.age_on(birthday, self._today())
        # Keep older manually recorded ages, but don't infer from partial birthdays.
        legacy_age = self.person.field("age")
        self.age_label.setText(str(age) if age is not None else legacy_age or "")
        self.age_label.setCursorPosition(0)
        self.age_label.setToolTip(tr("根据完整生日计算周岁") if age is not None else "")
        if self.birthday_status is not None:
            if age is not None:
                self.birthday_status.setText(tr(
                    "生日 · 每年 {month}/{day} · 提前 7 天提醒",
                    month=birthday.month, day=birthday.day))
            else:
                self.birthday_status.setText(tr("填写完整生日后，自动添加每年生日提醒。"))

    def _refresh_important_date_rows(self) -> None:
        p = self.person
        lay = self._date_rows.layout()
        while lay.count():
            item = lay.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        entries = dates.records(p.doc.get(dates.KEY))
        editable = p.read_only_reason is None and p.doc.is_editable(dates.KEY)
        unreadable = p.doc.has(dates.KEY) and not p.doc.is_editable(dates.KEY)
        for index, raw in enumerate(entries):
            entry = dates.ImportantDate.decode(raw)
            if entry is None:
                unreadable = True
                continue
            # The date itself reads as content (title in body text, the
            # details under it in secondary text); its actions sit behind the
            # same ⋯ menu as follow-ups and exchanges (HIG Typography: use
            # weight, size and colour for hierarchy).
            row = QWidget()
            row.setObjectName("ImportantDateRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            text = QVBoxLayout()
            text.setContentsMargins(0, 0, 0, 0)
            text.setSpacing(1)
            title = _inset_label(entry.title, "ReminderTitle")
            title.setWordWrap(True)
            detail = _inset_label(" · ".join((entry.date.isoformat(), tr(REPEAT_LABELS[entry.repeat]),
                                              lead_label(entry.lead))), "ReminderDetail")
            detail.setWordWrap(True)
            text.addWidget(title)
            text.addWidget(detail)
            h.addLayout(text, 1)
            if editable:
                btn = QToolButton()
                btn.setObjectName("RowMenu")
                btn.setText("⋯")
                btn.setToolTip(tr("更多操作"))
                btn.setAccessibleName(tr("更多操作：{item}", item=entry.title))
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                menu = QMenu(btn)
                menu.addAction(tr("编辑…"), lambda i=index: self._edit_important_date(i))
                menu.addAction(tr("删除"), lambda i=index: self._delete_important_date(i))
                btn.setMenu(menu)
                h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(row)
        if unreadable:
            warning = _inset_label(tr("部分重要日期无法在界面中读取，原始内容已保留。"), "Hint")
            warning.setWordWrap(True)
            lay.addWidget(warning)
        if editable:
            btn = QPushButton(tr("＋ 添加重要日期…"))
            btn.setObjectName("AddImportantDate")
            btn.setProperty("flat", True)
            btn.clicked.connect(lambda: self._edit_important_date())
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignLeft)
        self._fix_tab_order()

    def important_date_menus(self) -> dict[str, QToolButton]:
        """The ⋯ button of each important date, by its title."""
        if self._date_rows is None:
            return {}
        return {b.accessibleName(): b for b in self._date_rows.findChildren(QToolButton)
                if b.objectName() == "RowMenu"}

    def _edit_important_date(self, index=None) -> None:
        p = self.person
        if p is None or p.read_only_reason or not p.doc.is_editable(dates.KEY):
            return
        entries = dates.records(p.doc.get(dates.KEY))
        current = dates.ImportantDate.decode(entries[index]) if index is not None else None
        entry = self.ask_important_date(self._today(), current)
        if entry is not None and self.person is p:
            if index is None:
                entries.append(entry.encode())
            else:
                entries[index] = entry.encode()
            self._save_important_dates(entries)

    def _delete_important_date(self, index: int) -> None:
        p = self.person
        if p is None or p.read_only_reason or not p.doc.is_editable(dates.KEY):
            return
        entries = dates.records(p.doc.get(dates.KEY))
        if 0 <= index < len(entries):
            before = list(entries)
            entry = dates.ImportantDate.decode(entries[index])
            del entries[index]
            if self._save_important_dates(entries):
                self._offer_undo(tr("已删除「{item}」", item=entry.title if entry else ""),
                                 ("dates", p, before, list(entries)))

    def _save_important_dates(self, entries: list[str]) -> bool:
        # Like custom fields, this marks the same contact document dirty. No new
        # sidecar file, autosave, background service or unencrypted storage.
        if self.person.set(dates.KEY, entries):
            self._refresh_important_date_rows()
            self.edited.emit()
            return True
        return False

    def _add_promises(self) -> None:
        card = _Card()
        card.add_row(None, self.promises)
        self.promises.show()
        self._add_section(tr(L.PROMISES), card)

    def _add_exchanges(self) -> None:
        card = _Card()
        card.add_row(None, self.exchanges)
        self.exchanges.show()
        self._add_section(tr("人情往来"), card)

    def _make_widget(self, kind, original, editable, present, key) -> QWidget:
        if present and not self.person.doc.is_editable(key) and original is None:
            w = _label(tr("多行或特殊写法，原样保留；请在文本编辑器里修改"), "Verbatim")
            w.setEnabled(False)
            return w
        if kind == LIST:
            w = TagEdit(placeholder=tr(L.PLACEHOLDERS.get(key, tr_noop("添加…"))),
                        chip_inset=theme.VALUE_INSET)
            w.set_values(_as_list(original))
            w.changed.connect(self._on_edited)
        elif kind == DATE:
            w = DateEdit()
            w.setText(original or "")
            w.changed.connect(self._on_edited)
        elif kind == DAYS:
            w = DaysEdit()
            w.setText(original or "")
            w.changed.connect(self._on_edited)
        else:
            w = QLineEdit()
            w.setText(original or "")
            w.setPlaceholderText(tr("未填写"))
            w.textEdited.connect(self._on_edited)
        if not editable:
            w.setReadOnly(True)
            w.setToolTip(tr("这个字段的写法在界面里只读，原样保留"))
        return w

    def refresh_promises(self) -> None:
        """Redraw the promises, e.g. after the reminder settings changed."""
        self._refresh_tasks(force=True)

    def _refresh_tasks(self, force: bool = False) -> None:
        """Show the promises in the notes as they stand, unsaved edits included."""
        tasks = bodyops.list_tasks(self.body_edit.toPlainText()) if self.person else []
        if not force and [_same(t) for t in tasks] == [_same(t) for t in self._tasks]:
            self._tasks = tasks
            return
        self._tasks = tasks
        self.promises.set_tasks(tasks, self._today(), self.due_days())

    def _refresh_exchanges(self, force: bool = False) -> None:
        """Show the 人情往来 rows in the notes as they stand, unsaved edits included."""
        rows = bodyops.list_exchanges(self.body_edit.toPlainText()) if self.person else []
        if not force and [e.raw for e in rows] == [e.raw for e in self._exchanges]:
            self._exchanges = rows
            return
        self._exchanges = rows
        self.exchanges.set_entries(rows)

    # -------------------------------------------------------------- header
    def _value(self, key: str) -> str:
        b = self.binding(key)
        if b is not None and b.kind != LIST and hasattr(b.widget, "text"):
            return b.current().strip()
        return self.person.field(key).strip() if self.person else ""

    def refresh_avatar(self) -> None:
        """Redraw the header avatar after its picture or the Chinese font changed."""
        self._update_header()

    def _update_header(self) -> None:
        p = self.person
        if p is None:
            self.avatar.clear()
            self.avatar.set_clickable(False)
            for lab in (self.title, self.subtitle, self.hint):
                lab.setText("")
            return
        name = self._value("name") or p.stem
        if name != self.title.text():
            self.title.setText(name)
            self._layout_header()
        self.avatar.setPixmap(theme.avatar_pixmap(name, p.stem, 68, max(2.0, self.devicePixelRatioF()),
                                                  self.avatar_image(p.stem)))
        self.avatar.set_clickable(p.read_only_reason is None)
        role, org = self._value("role"), self._value("org")
        sub = " · ".join(x for x in (role, org) if x) or detail_line(p)
        self.subtitle.setText(sub)
        self.subtitle.setVisible(bool(sub))
        nxt, why, last = self._value("next_contact"), self._value("next_reason"), self._value("last_contact")
        if nxt:
            hint = tr("下次联系 {date}", date=nxt) + (tr("，{why}", why=why) if why else "")
        elif last:
            hint = tr("上次联系 {date}", date=last)
        else:
            hint = tr("还没有联系记录")
        self.hint.setText(hint)

    def set_dirty(self, dirty: bool) -> None:
        p = self.person
        editable = p is not None and p.read_only_reason is None
        self.btn_save.setEnabled(dirty and editable)
        if p is None:
            text = ""
        elif not editable:
            text = tr("只读")
        else:
            text = tr("有未保存的修改") if dirty else tr("已保存")
        self.save_state.setText(text)
        self.save_state.setProperty("dirty", bool(dirty and editable))
        theme.repolish(self.save_state)

    # ------------------------------------------------------------ editing
    def binding(self, key: str) -> _Binding | None:
        return next((b for b in self._bindings if b.key == key), None)

    def _on_edited(self, *_a) -> None:
        if not self._loading:
            self._update_header()
            self.edited.emit()

    def _on_body_changed(self) -> None:
        if not self._loading:
            self._body_touched = True
            self._refresh_tasks()
            self._refresh_exchanges()
            self.edited.emit()

    def validate(self) -> list[str]:
        """Labels of fields that cannot be saved as they are."""
        bad = []
        for b in self._bindings:
            if not b.editable or b.unchanged():
                continue
            if b.kind == DATE and not valid_date_text(b.current()):
                bad.append(b.key)
            elif b.kind == DAYS and not valid_days(b.current()):
                bad.append(b.key)
            elif b.key in VALIDATORS and not all(VALIDATORS[b.key](v) for v in _as_list(b.current())):
                bad.append(b.key)
        return bad

    def problem_text(self, bad: list[str]) -> str:
        """One sentence per field that ``validate`` refused, for a dialog."""
        parts = []
        for key in bad:
            label = field_label(key)
            b = self.binding(key)
            if key in VALIDATORS and b is not None:
                wrong = [v for v in _as_list(b.current()) if not VALIDATORS[key](v)]
                parts.append(tr("{label}「{values}」{hint}", label=label,
                                values=tr("、").join(wrong), hint=tr(L.BAD_HINTS[key])))
            elif b is not None and b.kind == DAYS:
                parts.append(tr("{label}要写成 1 到 {max} 之间的天数，或者留空", label=label,
                                max=MAX_CONTACT_EVERY))
            else:
                parts.append(tr("{label}要写成 YYYY-MM-DD 或留空", label=label))
        return tr("；").join(parts) + tr("。")

    def flush(self) -> list[str]:
        """Copy changed widgets into the Document.  Returns fields that were invalid."""
        p = self.person
        if p is None or p.read_only_reason:
            return []
        bad = self.validate()
        for b in self._bindings:
            if not b.editable or b.key in bad or b.unchanged():
                continue
            value = b.current()
            if b.kind == DATE:
                value = value.strip()
            elif b.kind == DAYS:
                days = parse_days(value)       # valid: validate() passed
                value = "" if days is None else str(days)
            if b.original is None and value in ("", []):
                continue
            if b.key in CONTACT_FIELDS and len(value) <= 1 and not isinstance(b.original, list):
                # One address stays a plain ``email: a@b.org`` line, as a
                # person would write it by hand; two or more become a list.
                value = value[0] if value else ""
            p.set(b.key, value)
            b.original = p.doc.get(b.key)
        if self._body_touched:
            text = self.body_edit.toPlainText()
            orig = p.body.replace("\r\n", "\n").replace("\r", "\n")
            if text != orig:
                nl = p.doc.newline
                p.set_body(text.replace("\n", nl) if nl != "\n" else text)
            self._body_touched = False
        return bad

    def has_changes(self) -> bool:
        """True if the Document (after flushing) differs from the file as loaded."""
        p = self.person
        if p is None or p.read_only_reason:
            return False
        self.flush()
        return sha256(p.doc.to_bytes()) != p.disk_hash or bool(self.validate())

    # ------------------------------------------------------- quick actions
    def record_contact(self, day: dt.date, occasion: str, content: str) -> None:
        self.flush()
        self.person.record_contact(day, occasion, content)
        # A due (or overdue) next contact is done once you've been in touch.
        if self.person.clear_due_next_contact(day) is None:
            self.message.emit(tr("下次联系的写法特殊，没有自动清掉，请在文本编辑器里改。"))
        self.refresh()
        self.edited.emit()

    # ---------------------------------------------------------- exchanges
    def exchange_at(self, index: int) -> bodyops.Exchange | None:
        """The 人情往来 row the panel shows as ``index``."""
        return self._exchanges[index] if 0 <= index < len(self._exchanges) else None

    def _change_exchanges(self, index: int | None, change) -> bool:
        """Like ``_change_promises``, for the 人情往来 table."""
        p = self.person
        if p is None or p.read_only_reason:
            return False
        shown = list(self._exchanges)
        self.flush()
        entry = None
        if index is not None:
            fresh = p.exchanges()
            if (not (0 <= index < len(shown)) or index >= len(fresh)
                    or fresh[index].raw != shown[index].raw):
                self.message.emit(tr("笔记已改动，人情往来已刷新，请再试一次。"))
                self._reload_body()
                return False
            entry = fresh[index]
        try:
            change(entry)
        except bodyops.LineMismatch:
            self.message.emit(tr("笔记已改动，人情往来已刷新，请再试一次。"))
            self._reload_body()
            return False
        self._reload_body()
        self.edited.emit()
        return True

    def record_exchange(self, day: dt.date, kind: str, item: str, occasion: str = "",
                        note: str = "", amount: str = "") -> bool:
        return self._change_exchanges(None, lambda _e: self.person.record_exchange(
            day, kind, item, occasion, note, amount))

    def edit_exchange(self, index: int, day: dt.date, kind: str, item: str, occasion: str = "",
                      note: str = "", amount: str = "") -> bool:
        return self._change_exchanges(index, lambda e: self.person.edit_exchange(
            e, day, kind, item, occasion, note, amount))

    def delete_exchange(self, index: int) -> bool:
        shown = self.exchange_at(index)
        return self._with_undo(
            lambda: self._change_exchanges(index, lambda e: self.person.delete_exchange(e)),
            tr("已删除「{item}」", item=shown.item if shown else ""))

    # ----------------------------------------------------------- promises
    def _change_promises(self, index: int | None, change: Callable[[bodyops.Task | None], None]) -> bool:
        """Apply ``change`` to the notes and show the result in both places.

        Unsaved edits are kept: the notes text is copied into the Document
        first, and the form is not rebuilt, so a half-typed field stays as it
        is.  ``index`` is the promise's place in the panel; if the notes no
        longer hold that promise there, nothing changes."""
        p = self.person
        if p is None or p.read_only_reason:
            return False
        shown = list(self._tasks)
        self.flush()
        task = None
        if index is not None:
            fresh = p.tasks()
            if (not (0 <= index < len(shown)) or index >= len(fresh)
                    or _same(fresh[index]) != _same(shown[index])):
                self.message.emit(tr("笔记已改动，待跟进事项已刷新，请再试一次。"))
                self._reload_body()
                return False
            task = fresh[index]
        try:
            change(task)
        except bodyops.LineMismatch:
            self.message.emit(tr("笔记已改动，待跟进事项已刷新，请再试一次。"))
            self._reload_body()
            return False
        self._reload_body()
        self.edited.emit()
        return True

    def _reload_body(self) -> None:
        """Show the Document's body in the notes and the panel again."""
        self._loading = True
        try:
            self.body_edit.setPlainText(self.person.body)
            self._body_touched = False
            self._refresh_tasks(force=True)
            self._refresh_exchanges(force=True)
            if self.btn_preview.isChecked():
                self._render_preview()
        finally:
            self._loading = False

    def toggle_task(self, index: int, done: bool) -> bool:
        return self.set_task_state(index, bodyops.DONE if done else bodyops.OPEN)

    def set_task_state(self, index: int, state: str) -> bool:
        return self._change_promises(index, lambda t: self.person.set_task_state(t, state))

    def add_task(self, text: str, due: dt.date | None = None,
                 direction: str = bodyops.MINE) -> bool:
        if not text.strip():
            return False
        ok = self._change_promises(None, lambda _t: self.person.add_task(text, due, direction))
        if ok:
            self.promises.reset_input()
        return ok

    def edit_task(self, index: int, text: str, due: dt.date | None = None) -> bool:
        if not text.strip():
            return False
        return self._change_promises(index, lambda t: self.person.edit_task(t, text, due))

    def postpone_task(self, index: int, due: dt.date) -> bool:
        return self._change_promises(index, lambda t: self.person.postpone_task(t, due))

    def delete_task(self, index: int) -> bool:
        shown = self._tasks[index] if 0 <= index < len(self._tasks) else None
        return self._with_undo(
            lambda: self._change_promises(index, lambda t: self.person.delete_task(t)),
            tr("已删除「{item}」", item=(shown.title or shown.text) if shown else ""))

    # --------------------------------------------------------------- undo
    def _with_undo(self, change: Callable[[], bool], text: str) -> bool:
        """Run a delete on the notes and offer to take it back."""
        p = self.person
        if p is None or p.read_only_reason:
            return False
        self.flush()
        before = p.body
        if not change():
            return False
        self._offer_undo(text, ("body", p, before, p.body))
        return True

    def _tag_removed(self, key: str, widget: TagEdit, value: str, index: int) -> None:
        if not self._loading:
            self._offer_undo(tr("已移除「{item}」", item=value), ("tag", self.person, key, widget, value, index))

    def _offer_undo(self, text: str, undo: tuple) -> None:
        self._undo = undo
        self.undo_label.setText(text)
        self.undo_bar.show()
        self._fix_tab_order()

    def clear_undo(self) -> None:
        # The label names what was deleted: don't keep that text around.
        self._undo = None
        self.undo_bar.hide()
        self.undo_label.clear()

    def can_undo(self) -> bool:
        return self._undo is not None

    def undo(self) -> bool:
        """Take back the last delete, if nothing has changed it since."""
        undo, p = self._undo, self.person
        had_focus = self.undo_bar.isAncestorOf(QApplication.focusWidget())
        self.clear_undo()
        if undo is None or p is None or undo[1] is not p or p.read_only_reason:
            return False
        kind = undo[0]
        ok = False
        if kind == "body":
            before, after = undo[2], undo[3]
            self.flush()
            if p.body == after:
                p.set_body(before)
                self._reload_body()
                ok = True
        elif kind == "dates":
            before, after = undo[2], undo[3]
            if dates.records(p.doc.get(dates.KEY)) == after and p.doc.is_editable(dates.KEY):
                ok = self._save_important_dates(before)
        elif kind == "tag":
            key, widget, value, index = undo[2:]
            b = self.binding(key)
            if b is not None and b.widget is widget and value not in widget.values():
                widget.insert(index, value)
                ok = True
        if not ok:
            self.message.emit(tr("内容已改动，无法撤销。"))
            return False
        self.edited.emit()
        if had_focus:                     # the bar that had focus is gone
            target = self.btn_save if self.btn_save.isEnabled() else next(iter(self._focus_chain()), None)
            if target is not None:
                target.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    # ------------------------------------------------------------ preview
    def _toggle_preview(self, on: bool) -> None:
        if on:
            self._render_preview()
            self.body_stack.setCurrentWidget(self.preview)
            self.btn_preview.setText(tr("编辑"))
        else:
            self.body_stack.setCurrentWidget(self.body_edit)
            self.btn_preview.setText(tr("预览"))

    def _render_preview(self) -> None:
        base = self.person.path.parent if self.person else None
        self.preview.show_markdown(bodyops.current_section_headings(self.body_edit.toPlainText()),
                                   base, root=base.parent if base else None)

    # ------------------------------------------------------------- banner
    def show_banner(self, text: str) -> None:
        self.banner.setText(text)
        self.banner.setVisible(True)

    def hide_banner(self) -> None:
        self.banner.setVisible(False)
