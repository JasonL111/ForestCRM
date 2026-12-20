"""Dialogs, behind one ``Prompter`` object so tests can answer them.

Every dialog has the same shape: a bold title, one line of explanation, the
fields in a rounded card, and the buttons at the bottom right with the main
action last and highlighted (HIG Alerts: the default button on the trailing
side, Cancel beside it and never the default; a destructive button is red and
never the default).
"""

from __future__ import annotations

from html import escape

import datetime as dt

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from .. import i18n
from ..i18n import tr, trn
from .. import mail
from ..vault.body import EXCHANGE_TYPES
from ..vault.naming import is_valid_stem, suggest_stem
from . import avatars, pickers
from . import exchanges as X
from .widgets import ChevronCombo, DateEdit
from ..llm.presets import VoicePart


def _editor():
    # Imported on use: editor imports important_dates, which builds on the
    # dialogs here, so a top-level import would be circular.
    from . import editor
    return editor


def _card():
    return _editor()._Card()


def _label(text: str, name: str) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setText(text)
    lab.setObjectName(name)
    lab.setWordWrap(True)
    return lab


BUTTON_MIN_WIDTH = 84


class _Button(QPushButton):
    """A dialog button at least 84 px wide that never gets narrower than its
    own text, so a long English label is not cut off (HIG Buttons: a button
    clearly communicates its purpose)."""

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        return QSize(max(BUTTON_MIN_WIDTH, s.width()), s.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class _Shell(QDialog):
    """Title, text, a body and a row of buttons."""

    fit_height = True       # False for a dialog whose list should keep its room

    def __init__(self, parent: QWidget | None, title: str, text: str = "", width: int = 420):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(24, 22, 24, 20)
        self.v.setSpacing(10)
        self.title_label = _label(title, "DialogTitle")
        self.v.addWidget(self.title_label)
        self.text_label = None
        if text:
            self.text_label = _label(text, "DialogText")
            self.v.addWidget(self.text_label)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        self.v.addLayout(self.body)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(8)
        self.buttons.addStretch(1)
        self.v.addSpacing(6)
        self.v.addLayout(self.buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # The first size comes from the size hint, before wrapped text knows its final width;
        # grow to fit, so the last line isn't cut off.
        lay = self.layout()
        # setMinimumWidth() above stops Qt from applying the layout's own
        # minimum, so a row of long (English) button labels could be squeezed
        # and cut off; widen to the layout's minimum instead.
        if lay is not None and lay.minimumSize().width() > self.minimumWidth():
            self.setMinimumWidth(lay.minimumSize().width())
        if lay is not None and lay.hasHeightForWidth():
            need = lay.totalHeightForWidth(self.width())
            # ... and shrink when the hint was taken at a narrower width, so no
            # gap opens between the title and the text.
            if need > self.height() or (self.fit_height and need < self.height()):
                self.resize(self.width(), need)

    def add_button(self, text: str, slot, primary: bool = False, danger: bool = False,
                   leading: bool = False) -> QPushButton:
        """Add a button to the row.  ``primary`` makes it the default (Return)
        and highlighted; ``danger`` paints it red and it is never the default;
        ``leading`` puts it on the far left, apart from the others."""
        b = _Button(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary and not danger:
            b.setProperty("primary", True)
            b.setDefault(True)
        else:
            b.setAutoDefault(False)
        if danger:
            b.setProperty("danger", True)
        b.clicked.connect(slot)
        if leading:
            self.buttons.insertWidget(self._stretch_index(), b)
        else:
            self.buttons.addWidget(b)
        return b

    def _stretch_index(self) -> int:
        lay = self.buttons
        for i in range(lay.count()):
            if lay.itemAt(i).spacerItem() is not None:
                return i
        return 0

    def button_row(self) -> list[QAbstractButton]:
        """The visible buttons, left to right."""
        out = []
        for i in range(self.buttons.count()):
            w = self.buttons.itemAt(i).widget()
            if isinstance(w, QAbstractButton) and not w.isHidden():
                out.append(w)
        return out


def _input_of(field: QWidget) -> QWidget:
    """The part of a field that takes typing."""
    if isinstance(field, QComboBox) and field.isEditable() and field.lineEdit() is not None:
        return field.lineEdit()
    return _editor().focus_target(field)


def mark_invalid(field: QWidget, message: str) -> None:
    """Draw ``field`` with the error border and tell assistive tech why
    (HIG Writing: show errors right next to the field).  The mark goes away
    as soon as the field is edited."""
    target = _input_of(field)
    target.setProperty("invalid", True)
    target.setAccessibleDescription(message)
    target.style().unpolish(target)
    target.style().polish(target)
    if isinstance(target, QLineEdit):
        if not target.property("_clears_invalid"):
            target.setProperty("_clears_invalid", True)
            target.textEdited.connect(lambda _t, w=target: clear_invalid(w))
        target.selectAll()
    target.setFocus(Qt.FocusReason.OtherFocusReason)


def clear_invalid(field: QWidget) -> None:
    target = _input_of(field)
    if not target.property("invalid"):
        return
    # A DateEdit keeps its own mark for a malformed date; leave that one.
    owner = target.parentWidget()
    if isinstance(owner, DateEdit) and not owner.is_valid():
        target.setAccessibleDescription("")
        return
    target.setProperty("invalid", False)
    target.setAccessibleDescription("")
    target.style().unpolish(target)
    target.style().polish(target)


class _FormDialog(_Shell):
    """A form: fields in a card, an error line under it, Cancel and the
    action.  ``validate`` returns "" or a message; it names the field at
    fault with ``self.fail(field, message)``, which is then marked and
    focused.  Tab goes through the fields in the order they are shown, then
    any extra controls, then Cancel and the action."""

    def __init__(self, parent: QWidget | None, title: str, text: str = "", action: str | None = None):
        super().__init__(parent, title, text)
        self.card = _card()
        self.body.addWidget(self.card)
        self.error = _label("", "DialogError")
        self.error.setProperty("tone", "error")
        self.error.setVisible(False)
        self.body.addWidget(self.error)
        self.fields: list[QWidget] = []      # in the order they are shown
        self.extra_focus: list[QWidget] = []  # after the fields, before the buttons
        self._bad: QWidget | None = None
        self.cancel_button = self.add_button(tr("取消"), self.reject)
        self.ok_button = self.add_button(action if action is not None else tr("完成"), self._try_accept,
                                         primary=True)

    def add_row(self, label: str, widget: QWidget) -> None:
        self.card.add_row(label, widget)
        self.fields.append(widget)

    def validate(self) -> str:
        return ""

    def fail(self, field: QWidget | None, message: str) -> str:
        """For ``validate``: name the field a message is about."""
        self._bad = field
        return message

    def show_error(self, message: str, field: QWidget | None = None) -> None:
        self.error.setText(message)
        self.error.setVisible(bool(message))
        if field is not None and message:
            mark_invalid(field, message)
            target = _input_of(field)
            if isinstance(target, QLineEdit) and not target.property("_clears_error"):
                target.setProperty("_clears_error", True)
                target.textEdited.connect(lambda _t: self.show_error(""))

    def _try_accept(self) -> None:
        for f in self.fields:
            clear_invalid(f)
        self._bad = None
        msg = self.validate()
        if msg:
            self.show_error(msg, self._bad)
            return
        self.show_error("")
        self._accept_valid()

    def _accept_valid(self) -> None:
        """The fields are valid: close (subclasses may try them first)."""
        self.accept()

    def tab_chain(self) -> list[QWidget]:
        chain: list[QWidget] = []
        for w in self.fields:
            inner = w if isinstance(w, QComboBox) else _input_of(w)
            chain.append(inner)
            extra = getattr(w, "button", None)      # DateEdit's calendar, a path row's 选择…
            if isinstance(extra, QWidget) and extra is not inner:
                chain.append(extra)
        chain += self.extra_focus
        chain += [b for b in self.button_row() if b not in chain]
        return chain

    def apply_tab_order(self) -> None:
        chain = [w for w in self.tab_chain() if w.focusPolicy() != Qt.FocusPolicy.NoFocus]
        for a, b in zip(chain, chain[1:]):
            QWidget.setTabOrder(a, b)

    def fit_labels(self) -> None:
        """Widen the label column when a label is longer than the profile's
        (English "Current Password"), so no label is cut off; the inset
        hairlines move with it."""
        labels = self.card.findChildren(QLabel, "FieldLabel")
        if not labels:
            return
        for lab in labels:
            lab.ensurePolished()
        width = labels[0].minimumWidth()
        grow = max(lab.fontMetrics().horizontalAdvance(lab.text()) + 2 for lab in labels) - width
        if grow <= 0:
            return
        for lab in labels:
            lab.setFixedWidth(width + grow)
        for sep in _layouts(self.card.layout()):
            line = sep.itemAt(0).widget() if sep.count() == 1 else None
            if line is not None and line.objectName() == "Hairline":
                m = sep.contentsMargins()
                sep.setContentsMargins(m.left() + grow, m.top(), m.right(), m.bottom())

    def showEvent(self, event) -> None:
        self.fit_labels()
        self.apply_tab_order()
        super().showEvent(event)


def _layouts(lay):
    """Every layout inside ``lay``, including those of its child widgets."""
    for i in range(lay.count()):
        item = lay.itemAt(i)
        sub = item.layout() or (item.widget().layout() if item.widget() is not None else None)
        if sub is not None:
            yield sub
            yield from _layouts(sub)


class ContactDialog(_FormDialog):
    """Log a contact. The date defaults to today and can be changed."""

    def __init__(self, parent, today: dt.date, occasion: str = "", name: str = ""):
        super().__init__(parent, tr("记一次和 {name} 的联系", name=name) if name else tr("记一次联系"),
                         tr("会写在「往来记录」最上面，并把上次联系改成这一天。"), tr("记下"))
        self.date = DateEdit(self)
        self.date.setText(today.isoformat())
        self.occasion = QLineEdit(occasion, self)
        self.occasion.setPlaceholderText(tr("微信、office hour、校友聚餐…"))
        self.content = QLineEdit(self)
        self.content.setPlaceholderText(tr("聊了什么"))
        self.add_row(tr("日期"), self.date)
        self.add_row(tr("场合"), self.occasion)
        self.add_row(tr("内容"), self.content)
        (self.content if occasion else self.occasion).setFocus()

    def validate(self) -> str:
        if not self.date.text().strip() or not self.date.is_valid():
            return self.fail(self.date, tr("日期要写成 YYYY-MM-DD"))
        return ""

    def values(self):
        return (dt.date.fromisoformat(self.date.text().strip()), self.occasion.text(), self.content.text())


class PostponeDialog(_FormDialog):
    """推迟提醒 › 选日期…: the day to be reminded (or the new due date).
    The action button repeats the title's verb ("Remind Me Later", "Change
    Due Date") unless ``action`` names it."""

    def __init__(self, parent, title: str, text: str, start: dt.date, earliest: dt.date,
                 action: str | None = None):
        super().__init__(parent, title, text, action or title)
        self.earliest = earliest
        self.date = DateEdit(self)
        self.date.setText(start.isoformat())
        self.add_row(tr("日期"), self.date)
        self.date.line.setFocus()
        self.date.line.selectAll()

    def validate(self) -> str:
        if not self.date.text().strip() or not self.date.is_valid():
            return self.fail(self.date, tr("日期要写成 YYYY-MM-DD"))
        if dt.date.fromisoformat(self.date.text().strip()) < self.earliest:
            return self.fail(self.date, tr("要选 {date} 或更晚的日子", date=self.earliest.isoformat()))
        return ""

    def values(self) -> dt.date:
        return dt.date.fromisoformat(self.date.text().strip())


class MailDialog(_FormDialog):
    """Who the email goes to, and its subject, before the mail program opens."""

    def __init__(self, parent, addresses: list[str], subject: str, name: str = ""):
        who = tr("{name} 的资料里", name=name) if name else tr("资料里")
        if not addresses:
            text = tr("{who}没有邮箱。可以在这里填，也可以留空，到邮件程序里再填。", who=who)
        else:
            text = trn("{who}有 {n} 个邮箱，选一个或者改写。", len(addresses), who=who)
        super().__init__(parent, tr("准备发送"), tr("{lead}Forest 不会自己发出去，在邮件程序里检查后再发。", lead=text),
                         tr("打开邮件程序…"))
        self.setMinimumWidth(480)
        self.to = ChevronCombo(self)
        self.to.setEditable(True)
        self.to.addItems(addresses)
        self.to.setCurrentIndex(0 if addresses else -1)
        self.to.lineEdit().setPlaceholderText("name@example.com")
        self.to.setMinimumWidth(260)
        self.subject = QLineEdit(subject, self)
        self.subject.setMaxLength(mail.MAX_SUBJECT)
        self.subject.setPlaceholderText(tr("可以不填"))
        self.subject.setCursorPosition(0)
        self.add_row(tr("收件人"), self.to)
        self.add_row(tr("主题"), self.subject)
        self.to.setFocus()

    def validate(self) -> str:
        _good, bad = mail.parse_addresses(self.to.currentText())
        if bad:
            return self.fail(self.to, tr("这个地址看起来不对：{address}", address=bad[0][:60]))
        return ""

    def values(self):
        return mail.parse_addresses(self.to.currentText())[0], " ".join(self.subject.text().split())


class ExchangeDialog(_FormDialog):
    """Record one exchange, or change one (``current``).  金额 stays out of
    sight until 「＋ 金额」 is clicked, or the entry already has one."""

    def __init__(self, parent, today: dt.date, current=None):
        super().__init__(parent, tr("编辑往来") if current else tr("记一次往来"),
                         tr("按日期写进「人情往来」表格。"), tr("保存") if current else tr("记下"))
        self.setMinimumWidth(460)
        self.date = DateEdit(self)
        self.date.setText(current.date if current else today.isoformat())
        self.kind = ChevronCombo(self)
        for kind in EXCHANGE_TYPES:
            self.kind.addItem(X.type_label(kind), kind)
            self.kind.setItemData(self.kind.count() - 1, tr(X.TYPE_TIPS[kind]), Qt.ItemDataRole.ToolTipRole)
        if current is not None and current.kind not in EXCHANGE_TYPES:
            self.kind.addItem(current.kind, current.kind)      # a type written by hand
        self.kind.setCurrentIndex(max(0, self.kind.findData(current.kind)) if current else 0)
        self.item = QLineEdit(self)
        self.occasion = QLineEdit(self)
        self.occasion.setPlaceholderText(tr("生日、拜访、聚会、求职…"))
        self.amount = QLineEdit(self)
        self.amount.setPlaceholderText(tr("比如：200 元"))
        self.note = QLineEdit(self)
        self.note.setPlaceholderText(tr("对方的反应、是否已致谢…可以留空"))
        self.add_row(tr("日期"), self.date)
        self.add_row(tr("类型"), self.kind)
        self.add_row(tr("内容"), self.item)
        self.add_row(tr("场合"), self.occasion)
        # 金额: a row of its own that stays hidden until asked for.
        self.amount_row = QWidget(self.card)
        av = QVBoxLayout(self.amount_row)
        av.setContentsMargins(0, 0, 0, 0)
        av.setSpacing(0)
        sep = QHBoxLayout()
        sep.setContentsMargins(18 + _editor().label_width() + 12, 0, 0, 0)
        sep.addWidget(_editor()._hairline())
        av.addLayout(sep)
        row = QHBoxLayout()
        row.setContentsMargins(18, 5, 14, 5)
        row.setSpacing(12)
        lab = _label(tr("金额"), "FieldLabel")
        lab.setWordWrap(False)
        lab.setFixedWidth(_editor().label_width())
        lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        _editor().name_field(lab, self.amount, tr("金额"))
        row.addWidget(lab)
        row.addWidget(self.amount, 1)
        av.addLayout(row)
        self.card.lay.addWidget(self.amount_row)
        self.fields.append(self.amount)
        self.add_row(tr("备注"), self.note)
        self.amount_button = QPushButton(tr("＋ 金额"))
        self.amount_button.setObjectName("ShowAmount")
        self.amount_button.setProperty("flat", True)
        self.amount_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.amount_button.setToolTip(tr("金额可以不记"))
        self.amount_button.clicked.connect(self.show_amount)
        self.amount_button.setAutoDefault(False)
        self.buttons.insertWidget(0, self.amount_button)
        self.extra_focus.append(self.amount_button)
        if current is not None:
            self.item.setText(current.item)
            self.occasion.setText(current.occasion)
            self.note.setText(current.note)
            self.amount.setText(current.amount)
        self.amount_row.setVisible(bool(current and current.amount))
        self.amount_button.setVisible(self.amount_row.isHidden())
        self.kind.currentIndexChanged.connect(self._hint)
        self._hint()
        self.item.setFocus()

    def _hint(self, *_a) -> None:
        kind = self.kind.currentData()
        self.item.setPlaceholderText(tr(X.ITEM_HINTS[kind]) if kind in X.ITEM_HINTS else tr("内容"))

    def show_amount(self) -> None:
        self.amount_row.setVisible(True)
        self.amount_button.setVisible(False)
        self.amount.setFocus()

    def validate(self) -> str:
        if not self.date.text().strip() or not self.date.is_valid():
            return self.fail(self.date, tr("日期要写成 YYYY-MM-DD"))
        if not self.item.text().strip():
            return self.fail(self.item, tr("请填写内容"))
        return ""

    def values(self):
        """(date, type, 内容, 场合, 备注, 金额)."""
        amount = self.amount.text() if not self.amount_row.isHidden() else ""
        return (dt.date.fromisoformat(self.date.text().strip()), self.kind.currentData(),
                self.item.text(), self.occasion.text(), self.note.text(), amount)


class NewPersonDialog(_FormDialog):
    def __init__(self, parent, exists):
        super().__init__(parent, tr("新建联系人"),
                         tr("保存为 people/<文件名>.md，中文名请填拼音。"), tr("创建"))
        self._exists = exists
        self._stem_touched = False
        self.name = QLineEdit(self)
        self.name.setPlaceholderText(tr("姓名"))
        self.stem = QLineEdit(self)
        self.stem.setPlaceholderText("xiao-wang")
        self.name.textEdited.connect(self._suggest)
        self.stem.textEdited.connect(lambda _t: setattr(self, "_stem_touched", True))
        self.add_row(tr("姓名"), self.name)
        self.add_row(tr("文件名"), self.stem)
        self.name.setFocus()

    def _suggest(self, text: str) -> None:
        if not self._stem_touched:
            self.stem.setText(suggest_stem(text))

    def validate(self) -> str:
        if not self.name.text().strip():
            return self.fail(self.name, tr("请填写姓名"))
        stem = self.stem.text().strip()
        if not is_valid_stem(stem):
            return self.fail(self.stem, tr("文件名只能用小写字母、数字和连字符，比如 xiao-wang"))
        if self._exists(stem):
            return self.fail(self.stem, tr("这个文件名已经有人用了"))
        return ""

    def values(self):
        return self.name.text().strip(), self.stem.text().strip()


class AddFieldDialog(_FormDialog):
    """Name and value of a new 资料 field.  ``check(name)`` says what is
    wrong with a name, or "" when it can be added."""

    def __init__(self, parent, check):
        from . import labels as L
        super().__init__(parent, tr(L.ADD_FIELD_TITLE), tr(L.ADD_FIELD_TEXT), tr(L.ADD_FIELD_OK))
        self._check = check
        self.name = QLineEdit(self)
        self.name.setPlaceholderText(tr("微信"))
        self.value = QLineEdit(self)
        self.value.setPlaceholderText(tr("未填写"))
        self.add_row(tr(L.ADD_FIELD_NAME), self.name)
        self.add_row(tr(L.ADD_FIELD_VALUE), self.value)
        self.name.setFocus()

    def validate(self) -> str:
        return self.fail(self.name, self._check(self.name.text()))

    def values(self):
        return self.name.text().strip(), self.value.text().strip()


def human_size(n: int) -> str:
    if n >= 1000**3:
        return f"{n / 1000**3:.1f} GB"
    if n >= 1000**2:
        return f"{n / 1000**2:.0f} MB"
    return trn("{n} 字节", n)


class TrustDialog(_FormDialog):
    """Trust a model file you put in the folder yourself."""

    def __init__(self, parent, name: str, size: int):
        super().__init__(parent, tr("信任「{name}」？", name=name),
                         tr("这个文件（{size}）不是预设模型。Forest 会算出它的 SHA-256 记下来，以后每次启动都核对，文件变了就拒绝加载。下载页面上有官方的 SHA-256 的话，贴在下面比对。模型可以读取选中的笔记，请检查草稿再发送。", size=human_size(size)), tr("信任"))
        self.official = QLineEdit(self)
        self.official.setPlaceholderText(tr("可以留空"))
        self.add_row("SHA-256", self.official)
        self.official.setFocus()

    def validate(self) -> str:
        v = self.official.text().strip()
        if v and not (len(v) == 64 and all(c in "0123456789abcdefABCDEF" for c in v)):
            return self.fail(self.official, tr("SHA-256 是 64 位十六进制，或者留空"))
        return ""

    def values(self) -> str:
        return self.official.text().strip().lower()


class ChoiceDialog(_Shell):
    """A question with named answers.  ``exec_choice`` returns the chosen key.

    choices: (key, label, kind), shown left to right.  kind is "" (plain),
    "primary" (highlighted, the default for Return), "danger" (red, never the
    default) or "aside" (plain, alone on the leading side).  The "cancel"
    answer is never the default (HIG Alerts); Esc always answers "cancel"."""

    def __init__(self, parent, title: str, text: str, choices: list[tuple[str, str, str]]):
        super().__init__(parent, title, text, width=440)
        self.choice = "cancel"
        self.button_for: dict[str, QPushButton] = {}
        for key, label, kind in choices:
            b = self.add_button(label, lambda _=False, k=key: self._pick(k),
                                primary=kind == "primary" and key != "cancel", danger=kind == "danger",
                                leading=kind == "aside")
            self.button_for[key] = b

    def _pick(self, key: str) -> None:
        self.choice = key
        self.accept()

    def exec_choice(self) -> str:
        self.exec()
        return self.choice


class Disclosure(QToolButton):
    """A disclosure triangle with its label (HIG Disclosure controls):
    points right while closed, down while open."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Disclosure")
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.toggled.connect(self._arrow)
        self._arrow(False)

    def _arrow(self, on: bool) -> None:
        self.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)


def add_diff_view(dlg: _Shell, diff) -> None:
    """Put a closed 显示差异 disclosure in an alert, so the differences are
    read in the alert itself instead of a second window on top of it (HIG
    Alerts: an accessory view; Sheets: one at a time).  ``diff()`` is asked
    only when it is first opened."""
    dlg.diff_toggle = Disclosure(tr("显示差异"), dlg)
    dlg.diff_box = QWidget(dlg)
    v = QVBoxLayout(dlg.diff_box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(6)
    v.addWidget(_label(tr("以 - 开头的行是磁盘上的版本，以 + 开头的是你这里的版本。"), "Hint"))
    dlg.diff_view = QPlainTextEdit(dlg.diff_box)
    dlg.diff_view.setObjectName("DiffView")
    dlg.diff_view.setReadOnly(True)
    dlg.diff_view.setTabChangesFocus(True)
    dlg.diff_view.setAccessibleName(tr("和磁盘上的版本对比"))
    dlg.diff_view.setMinimumHeight(240)
    v.addWidget(dlg.diff_view, 1)
    dlg.diff_box.setVisible(False)
    dlg.body.addWidget(dlg.diff_toggle, 0, Qt.AlignmentFlag.AlignLeft)
    dlg.body.addWidget(dlg.diff_box, 1)
    chain = [dlg.diff_toggle, dlg.diff_view] + dlg.button_row()
    for a, b in zip(chain, chain[1:]):
        QWidget.setTabOrder(a, b)
    closed_width = []

    def toggled(on: bool) -> None:
        if on and not dlg.diff_view.toPlainText():
            dlg.diff_view.setPlainText(diff() or tr("（没有差异）"))
        if on:
            closed_width[:] = [dlg.width()]
        dlg.diff_box.setVisible(on)
        dlg.layout().activate()         # the new minimum height, before resizing
        width = max(dlg.width(), 720) if on else (closed_width[0] if closed_width else dlg.width())
        dlg.resize(width, dlg.layout().totalHeightForWidth(width))

    dlg.diff_toggle.toggled.connect(toggled)


class UninstallDialog(_Shell):
    """List what forest put on this machine; remove it only on 卸载."""

    def __init__(self, parent, items, keep: list[tuple[str, str]]):
        super().__init__(parent, tr("卸载 Forest？"),
                         tr("下面这些会一起删除。删掉的模型要重新下载才能再用，删完 Forest 会退出。"),
                         width=640)
        card = _card()
        for it in items:
            card.add_row(it.label, _item_label(it))
        self.body.addWidget(card)
        self.body.addSpacing(4)
        self.body.addWidget(_label(tr("不会动"), "CardTitle"))
        kept = _card()
        for label, text in keep:
            kept.add_row(label, _label(text, "ReminderDetail"))
        self.body.addWidget(kept)
        self.cancel_button = self.add_button(tr("取消"), self.reject)
        self.remove_button = self.add_button(tr("卸载"), self.accept, danger=True)


def _item_label(it) -> QWidget:
    """Path on top, size or why it is kept underneath.  A long path breaks
    after a slash instead of being cut off; the full path is in the tooltip."""
    from ..uninstall import human_size
    tail = it.blocked or " · ".join(x for x in (human_size(it.size) if it.kind != "link" else "",
                                                it.detail) if x)
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 2, 0, 2)
    v.setSpacing(1)
    path = _label(str(it.path).replace("/", "/\u200b"), "UninstallPath")
    path.setToolTip("<qt>" + escape(str(it.path)) + "</qt>")
    v.addWidget(path)
    v.addWidget(_label(tail, "ReminderDetail"))
    return box


class CropDialog(_Shell):
    """Pick the round part of a photo to use as an avatar."""

    def __init__(self, parent, image):
        super().__init__(parent, tr("调整头像"),
                         tr("拖动或用方向键调整位置，用滚轮、＋/－或滑块缩放。圆圈里就是头像。"))
        self.view = avatars.CropView(image, self)
        self.body.addWidget(self.view, 0, Qt.AlignmentFlag.AlignHCenter)
        self.slider = avatars.zoom_slider(self.view)
        self.body.addWidget(self.slider)
        self.cancel_button = self.add_button(tr("取消"), self.reject)
        self.ok_button = self.add_button(tr("用作头像"), self.accept, primary=True)
        QWidget.setTabOrder(self.view, self.slider)
        QWidget.setTabOrder(self.slider, self.cancel_button)
        QWidget.setTabOrder(self.cancel_button, self.ok_button)
        self.view.setFocus()

    def result_image(self):
        return avatars.render(self.view.image, self.view.square())


class Prompter:
    """Real dialogs.  Tests replace this with an object that returns fixed answers."""

    def unsaved(self, parent, name: str) -> str:
        return ChoiceDialog(parent, tr("保存对「{name}」的修改吗？", name=name), tr("不保存的话，这些修改会丢失。"),
                            [("discard", tr("不保存"), "danger"), ("cancel", tr("取消"), ""),
                             ("save", tr("保存"), "primary")]).exec_choice()

    def conflict(self, parent, name: str, reason: str, diff=None) -> str:
        """The file changed or went away on disk: "reload", "copy" or
        "cancel".  ``diff()`` gives the differences, shown in the alert under
        a disclosure (HIG Alerts: up to three buttons)."""
        if reason == "deleted":
            text = tr("这个文件已经被删除或改名。为了安全，没有保存。你可以把这里的版本另存为一个新文件。")
            choices = [("cancel", tr("取消"), ""), ("copy", tr("另存为副本"), "primary")]
        else:
            text = tr("这个文件在别处被修改过。为了不覆盖那边的修改，没有保存。")
            choices = [("reload", tr("放弃修改"), "danger"), ("cancel", tr("取消"), ""),
                       ("copy", tr("另存为副本"), "primary")]
        dlg = ChoiceDialog(parent, tr("「{name}」在别处被改过", name=name), text, choices)
        if diff is not None and reason != "deleted":
            add_diff_view(dlg, diff)
            dlg.button_for["copy"].setFocus()
        return dlg.exec_choice()

    def important_date(self, parent, today, current=None):
        from .important_dates import DateDialog
        dlg = DateDialog(parent, today, current)
        return dlg.entry if dlg.exec() == QDialog.DialogCode.Accepted else None

    def confirm_link(self, parent, url: str) -> bool:
        host = QUrl(url).host(QUrl.ComponentFormattingOption.FullyEncoded)
        target = tr("目标主机：{host}\n", host=host) if host else ""
        return ChoiceDialog(parent, tr("打开这个链接？"), tr("{target}会用系统默认程序打开：\n{url}", target=target, url=url),
                            [("cancel", tr("取消"), ""), ("open", tr("打开"), "primary")]).exec_choice() == "open"

    def contact(self, parent, today: dt.date, occasion: str = "", name: str = ""):
        dlg = ContactDialog(parent, today, occasion, name)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def postpone(self, parent, title: str, text: str, start: dt.date, earliest: dt.date,
                 action: str | None = None):
        dlg = PostponeDialog(parent, title, text, start, earliest, action)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def prepare_mail(self, parent, addresses: list[str], subject: str, name: str = ""):
        dlg = MailDialog(parent, addresses, subject, name)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def exchange(self, parent, today: dt.date, current=None):
        dlg = ExchangeDialog(parent, today, current)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def new_person(self, parent, exists):
        dlg = NewPersonDialog(parent, exists)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def add_field(self, parent, check):
        dlg = AddFieldDialog(parent, check)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def choose_library(self, parent, start: str) -> str | None:
        path = pickers.folder(parent, tr("选择库目录（里面有 people 文件夹的那个）"), start)
        return path or None

    def choice(self, parent, title: str, text: str, choices: list[tuple[str, str, str]]) -> str:
        """A question with named answers; see ``ChoiceDialog``."""
        return ChoiceDialog(parent, title, text, choices).exec_choice()

    def info(self, parent, title: str, text: str) -> None:
        ChoiceDialog(parent, title, text, [("ok", tr("好"), "primary")]).exec_choice()

    def language_restart(self, parent, lang: str, can_restart: bool) -> str:
        """Right after 设置 › 界面语言: "restart" or "later".  Worded in the
        language just chosen, which the user can read.  稍后 is the default,
        for Enter and Escape alike."""
        with i18n.language_as(lang):
            if can_restart:
                dlg = ChoiceDialog(parent, tr("现在重启 Forest 吗？"),
                                   tr("新的界面语言要在 Forest 重新打开后生效。重启和平常退出一样："
                                      "没保存的修改会先问你，正在运行的模型会停下，加密的库会锁上。"),
                                   [("restart", tr("现在重启"), ""), ("later", tr("稍后"), "primary")])
            else:
                dlg = ChoiceDialog(parent, tr("重新打开 Forest 后换语言"),
                                   tr("这次没法自动重启。保存好修改，退出 Forest 再打开，就是新的界面语言了。"),
                                   [("later", tr("好"), "primary")])
        return "restart" if dlg.exec_choice() == "restart" and can_restart else "later"

    def language_restart_failed(self, parent, lang: str) -> None:
        with i18n.language_as(lang):
            dlg = ChoiceDialog(parent, tr("没能重新打开 Forest"),
                               tr("Forest 已经退出，新的界面语言也保存好了。请再手动打开一次。"),
                               [("ok", tr("好"), "primary")])
        dlg.exec_choice()

    def confirm_download(self, parent, preset) -> bool:
        text = (tr("约 {size}，从 Hugging Face 的 {repo} 下载到本机的模型文件夹。下载完会核对 SHA-256，不对就删掉。",
                   size=human_size(preset.size), repo=preset.repo))
        if isinstance(preset, VoicePart):
            title = tr("下载 {label} 的语音组件？", label=preset.label)
            text += tr("\n\n有了它，速记页的「听写」才能把你说的话转成文字。录音只在内存里，不存盘，也不联网。")
        else:
            title = tr("下载 {label}？", label=preset.label)
        return ChoiceDialog(parent, title, text,
                            [("cancel", tr("取消"), ""), ("ok", tr("下载"), "primary")]).exec_choice() == "ok"

    def trust_model(self, parent, name: str, size: int) -> str | None:
        dlg = TrustDialog(parent, name, size)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def delete_model(self, parent, label: str, name: str, size: int, running: bool) -> bool:
        if label != name:
            text = tr("会从模型文件夹里删掉 {name}，腾出 {size}。以后要用，可以重新下载。", name=name, size=human_size(size))
        else:
            text = (tr("会从模型文件夹里删掉你放进去的这个文件，腾出 {size}，记录的哈希也一起去掉。文件直接删除，不进回收站。", size=human_size(size)))
        if running:
            text += tr("\n\n这个模型正在运行，会先把它停掉。")
        return ChoiceDialog(parent, tr("删除 {label}？", label=label), text,
                            [("cancel", tr("取消"), ""), ("delete", tr("删除"), "danger")]).exec_choice() == "delete"

    def uninstall(self, parent, items, keep: list[tuple[str, str]]) -> bool:
        return UninstallDialog(parent, items, keep).exec() == QDialog.DialogCode.Accepted

    # ------------------------------------------------------------ contacts
    def choose_contacts_file(self, parent, start: str) -> str | None:
        path = pickers.open_file(parent, tr("选择通讯录文件"), start,
                                 tr("通讯录 (*.vcf *.vcard *.csv *.VCF *.CSV)"))
        return path or None

    def import_contacts(self, parent, result, entries, file_name: str, names, exists) -> bool:
        from .import_dialog import ImportDialog
        dlg = ImportDialog(parent, result, entries, file_name, names, exists)
        return dlg.exec() == QDialog.DialogCode.Accepted

    # ------------------------------------------------------------- avatars
    def choose_image(self, parent, start: str) -> str | None:
        names = {b"jpeg": "*.jpg *.jpeg *.JPG *.JPEG", b"png": "*.png *.PNG", b"webp": "*.webp *.WEBP"}
        pattern = " ".join(names[f] for f in avatars.readable_formats())
        path = pickers.open_file(parent, tr("选择头像图片"), start, tr("图片 ({pattern})", pattern=pattern))
        return path or None

    def crop_avatar(self, parent, image):
        dlg = CropDialog(parent, image)
        return dlg.result_image() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def remove_avatar(self, parent, name: str) -> bool:
        return ChoiceDialog(parent, tr("移除「{name}」的头像？", name=name),
                            tr("会删掉库里存的这张头像，改回显示名字的首字。你原来的照片文件不受影响。"),
                            [("cancel", tr("取消"), ""), ("remove", tr("移除"), "danger")]).exec_choice() == "remove"
