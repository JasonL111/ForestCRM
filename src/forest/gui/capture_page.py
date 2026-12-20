"""Memory-only Capture review. Only the GUI thread owns the active library."""

import threading
from copy import deepcopy
from dataclasses import replace
from datetime import date

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QIcon, QIconEngine, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QProgressBar,
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QComboBox,
    QLineEdit,
    QCheckBox,
    QFrame,
)

from ..capture import LISTS, Change, plain
from ..i18n import tr, tr_noop, trn
from ..llm.capture import Session, Capacity, InvalidResponse, identity
from ..vault import batch
from ..llm import client
from ..llm.dictation import LlamaTranscriber, join
from .. import mic
from . import theme
from .labels import field_label
from .theme import VALUE_INSET
from .exchanges import type_label
from .storage import confirm


LIMIT = 2000
# Status lines that report a failure; set_status shows them in the error
# tone (HIG Feedback: show when a command can't be carried out).
ERRORS = (
    tr_noop("超过 2000 字，请缩短后再整理。"),
    tr_noop("有资料无法读取，请检查资料库。"),
    tr_noop("请在模型管理中检查模型。"),
    tr_noop("模型返回的内容无法核对，请重试或简化原文。"),
    tr_noop("模型连接异常，请检查模型状态后重试。"),
    tr_noop("上下文不足，请缩短输入或调整模型。"),
    tr_noop("整理失败，请重试。"),
    tr_noop("模型已停止，整理未完成。请重新启动模型后再试。"),
    tr_noop("归档失败，请检查资料库并重新整理。"),
)


def label(text):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    return w


def button(layout, text, callback):
    w = QPushButton(text)
    w.clicked.connect(lambda: callback())
    layout.addWidget(w)
    return w


def line(layout):
    row = QHBoxLayout()
    layout.addLayout(row)
    return row


def caption(text, style="Hint"):
    w = label(text)
    w.setObjectName(style)
    return w


def tone(widget, error):
    """Show a label in the error tone, or back in its own."""
    if bool(widget.property("tone")) != error:
        widget.setProperty("tone", "error" if error else None)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def link(layout, text, action):
    w = button(layout, text, action)
    w.setProperty("flat", True)
    return w


def title(c):
    names = dict(
        impression=tr("人物印象"),
        interests=tr("近期关注"),
        help=tr("我能提供的帮助"),
        expertise=tr("专长与资源"),
        introduction=tr("引荐"),
        interaction=tr("往来记录"),
        exchange=tr("人情往来"),
        mine=tr("我答应对方的"),
        theirs=tr("对方答应我的"),
        complete=tr("完成待办"),
        important=tr("重要日期"),
        remove=tr("删除资料"),
    )
    return names.get(c.op, field_label(c.key)) + (
        " · " + field_label(c.key) if c.op == "remove" else ""
    )


def reason_text(code):
    """Why a suggestion was left out, in the user's terms."""
    return {
        "source": tr("引用的原文在速记里找不到"),
        "value": tr("内容不是原文里的话"),
        "date": tr("日期无法从原文确定"),
        "kind": tr("无法判断是送礼、收礼还是其他往来"),
        "repeat": tr("无法判断重复频率"),
        "format": tr("格式不对"),
        "op": tr("不是可以记录的资料"),
        "exists": tr("这项资料已经存在"),
        "remove": tr("原文没有说这项资料不再使用"),
        "promise": tr("原文里没有承诺"),
        "uncertain": tr("说法不确定"),
        "task": tr("找不到对应的待办"),
        "locked": tr("这项资料只能在编辑器里修改"),
    }.get(code, tr("无法与原文核对"))


def hint_text(code):
    """Why a suggestion is shown as the user's own sentence instead."""
    return {
        "hearsay": tr("说法不确定，按原句记录。勾选前请核对。"),
        "reworded": tr("模型的概括和原文对不上，改为记录原句。勾选前请核对。"),
        "lunar": tr("农历日期需要手动整理，先按原句记录。勾选前请核对。"),
    }.get(code, "")


def target_text(p):
    """A contact as the review lists it: name, then what tells namesakes apart."""
    return " · ".join(filter(None, (
        p.field("name"), p.field("org"), p.field("role"), p.field("location"),
    )))


LIMIT = 2000           # characters in one 速记
SHORTEST = 0.5         # seconds: anything shorter is a click, not speech


class MicIcon(QIconEngine):
    """A microphone drawn in the current text colour, like the sidebar's
    icons, so it follows light and dark without image files."""

    def paint(self, painter, rect, mode, state):
        t = theme.current()
        color = QColor(t.secondary if mode == QIcon.Mode.Disabled else t.text)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(rect.topLeft())
        painter.scale(rect.width() / 16, rect.height() / 16)
        pen = QPen(color, 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(5.5, 1.5, 5, 8.5), 2.5, 2.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        arc = QPainterPath(QPointF(3, 7.5))
        arc.cubicTo(3, 11.5, 13, 11.5, 13, 7.5)
        painter.drawPath(arc)
        painter.drawLine(QPointF(8, 11), QPointF(8, 14.5))
        painter.restore()

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, pm.rect(), mode, state)
        p.end()
        return pm

    def clone(self):
        return MicIcon()


def clock(seconds):
    seconds = int(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


class Problem(ValueError):
    """A selection that cannot be saved, with the message the footer shows."""


def detail_rows(layout):
    """Indent values below the heading text, clear of its checkbox."""
    details = QVBoxLayout()
    details.setContentsMargins(25, 0, 0, 0)
    details.setSpacing(9)
    layout.addLayout(details)
    return details


def review_row(layout, name, widget):
    """Keep the same label gutter across sections, people and translations."""
    row = line(layout)
    row.setSpacing(14)
    key = caption(name, "FieldLabel")
    metrics = key.fontMetrics()
    widest = max(metrics.horizontalAdvance(text) for text in (
        tr("重复频率"), tr("原有内容"), tr("建议内容"), tr("归入"),
    ))
    key.setFixedWidth(widest + 4)
    key.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    if isinstance(widget, QLabel):
        if not widget.objectName():
            widget.setObjectName("CaptureValue")
        # QLineEdit adds a two-pixel text margin inside its styled border.
        widget.setContentsMargins(VALUE_INSET + 2, 0, VALUE_INSET, 0)
    else:
        key.setBuddy(widget)
    row.addWidget(key)
    row.addWidget(widget, 1)
    return key


class Item:
    def __init__(self, layout, c, p, update):
        self.change = c
        self.editors = {}
        old = c.old(p)
        # A phone, email, tag or alias is added beside the existing ones.
        conflict = bool(old) and c.key not in LISTS
        self.safe = not (conflict or c.uncertain or c.op == "remove")
        self.check = QCheckBox(title(c).replace("&", "&&"))
        self.check.setObjectName("CaptureSection")
        self.check.setChecked(self.safe)
        divider = QFrame()
        divider.setObjectName("Hairline")
        divider.setFixedHeight(1)
        layout.addSpacing(6)
        layout.addWidget(divider)
        heading = line(layout)
        heading.setContentsMargins(0, 5, 0, 4)
        heading.addWidget(self.check)
        if not self.safe:
            heading.addWidget(caption(tr("存在冲突") if conflict else tr("待确认"), "CaptureWarning"))
        heading.addStretch()
        details = detail_rows(layout)
        if c.hint:
            details.addWidget(caption(hint_text(c.hint)))
        if c.kind:
            self.kind_label = label(type_label(c.kind))
            review_row(details, tr("类型"), self.kind_label)
        if old:
            review_row(details, tr("原有内容"), label(old))
        if c.op not in ("remove", "complete"):
            editor = QLineEdit(c.value)
            editor.setAccessibleName(tr("建议内容"))
            review_row(details, tr("建议内容") if conflict else tr("内容"), editor)
            self.editors["value"] = editor
        elif not old:
            review_row(details, tr("内容"), label(c.value))
        if c.repeat:
            repeat = dict(
                once=tr("一次"),
                weekly=tr("每周"),
                monthly=tr("每月"),
                yearly=tr("每年"),
            )[c.repeat]
            review_row(details, tr("重复频率"), label(repeat))
        for key, name in (
            ("day", tr("日期")),
            ("occasion", tr("场合")),
            ("amount", tr("金额")),
            ("note", tr("备注")),
        ):
            value = getattr(c, key)
            if (
                value
                or key == "day"
                and c.op in ("mine", "theirs")
                or key != "day"
                and c.op == "exchange"
            ):
                editor = QLineEdit(str(value or ""))
                editor.setAccessibleName(name)
                review_row(details, name, editor)
                self.editors[key] = editor
                if key == "day" and c.defaulted:
                    review_row(details, "", caption(tr("未指定日期，默认今天")))
        review_row(details, tr("来源"), caption(c.source))
        self.check.toggled.connect(update)
        for editor in self.editors.values():
            editor.textChanged.connect(update)

    def read(self, p):
        edits = {k: w.text().strip() for k, w in self.editors.items()}
        if "day" in edits:
            edits["day"] = date.fromisoformat(edits["day"]) if edits["day"] else None
        c = replace(self.change, **edits)
        c.validate(p)
        return c


class Card(QFrame):
    def __init__(self, page, m):
        super().__init__()
        self.setObjectName("Card")
        self.m = m
        self.items = []
        self.page = page
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 20)
        layout.setSpacing(12)
        self.inner = QWidget()
        header = line(layout)
        toggle = button(
            header,
            m.mention.replace("&", "&&"),
            lambda: self.inner.setVisible(toggle.isChecked()),
        )
        toggle.setObjectName("CaptureName")
        toggle.setCheckable(True)
        toggle.setChecked(True)
        header.addStretch()
        self.toggle = link(header, "", lambda: self.select(not self.all_checked()))
        self.toggle.hide()
        # One plain sentence on what confirming will do for this person.
        self.effect = caption("", "CaptureEffect")
        layout.addWidget(self.effect)
        self.loading = False
        layout.addWidget(self.inner)
        content = QVBoxLayout(self.inner)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(10)
        self.combo = QComboBox()
        self.combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo.addItem(tr("选择联系人"), None)
        self.combo.addItem(tr("新增人物"), "new")
        self.combo.addItem(tr("忽略此人"), "skip")
        for k in [*m.ids, *(k for k in page.people if k not in m.ids)]:
            self.combo.addItem(target_text(page.people[k]), k)
        self.combo.setCurrentIndex(max(0, self.combo.findData(m.target)))
        self.combo.setAccessibleName(tr("归入"))
        review_row(detail_rows(content), tr("归入"), self.combo)
        self.create = QCheckBox(tr("新增人物"))
        self.create.setObjectName("CaptureSection")
        self.create.toggled.connect(self.creation_changed)
        content.addWidget(self.create)
        self.name = QLineEdit(m.mention)
        self.name.setAccessibleName(tr("姓名"))
        self.name.textChanged.connect(page.summary)
        self.name_label = review_row(detail_rows(content), tr("姓名"), self.name)
        self.container = content
        self.body = None
        self.render()
        self.combo.activated.connect(self.choose)

    def creation_changed(self, checked):
        if self.body:
            self.body.setEnabled(checked or self.m.target != "new")
        self.page.summary()

    def choose(self, index):
        target = self.combo.itemData(index)
        if target == self.m.target:
            return
        self.m.failed = False
        self.m.target = target
        self.m.changes = []
        self.m.rejected = []
        self.loading = bool(target and target != "skip")
        self.render(ready=False)
        self.page.summary()
        if self.loading:
            self.page.run(self)

    def render(self, ready=True):
        self.name_label.setVisible(self.m.target == "new")
        self.name.setVisible(self.m.target == "new")
        if self.body:
            self.body.hide()
            self.body.deleteLater()
        self.body = QWidget()
        self.container.addWidget(self.body)
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.items = []
        if ready:
            self.loading = False
        new = self.m.target == "new" and ready and not self.m.failed
        self.create.setVisible(new)
        self.create.setChecked(new)
        if self.m.failed:
            layout.addWidget(caption(tr("模型这次的回答无法读取，没有可归档的内容。")))
            link(layout, tr("重新整理此人"), self.retry)
        elif self.m.changes:
            p = self.page.people.get(self.m.target)
            for c in sorted(self.m.changes, key=lambda c: c.op):
                self.items.append(Item(layout, c, p, self.page.summary))
        elif ready and self.m.target and self.m.target not in ("skip", "new"):
            layout.addWidget(label(tr("没有可归档的建议")))
        if self.m.rejected and not self.m.failed:
            self.left_out(layout)

    def left_out(self, layout):
        """List what the model suggested that does not match the note."""
        divider = QFrame()
        divider.setObjectName("Hairline")
        divider.setFixedHeight(1)
        layout.addSpacing(6)
        layout.addWidget(divider)
        layout.addWidget(caption(trn(
            "另有 {n} 条建议和原文对不上，不会写入：",
            len(self.m.rejected),
        ), "FieldLabel"))
        details = detail_rows(layout)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(4)
        for op, value, reason in self.m.rejected:
            what = title(Change(op, "", "", False)) if op else tr("建议")
            details.addWidget(caption(" · ".join(filter(None, (what, value, reason_text(reason))))))
        if not self.loading:
            link(layout, tr("重新整理此人"), self.retry)

    def retry(self):
        self.loading = True
        self.m.failed = False
        self.render(ready=False)
        self.page.summary()
        self.page.run(self)

    def chosen(self):
        return [item for item in self.items if item.check.isChecked()]

    def describe(self):
        """What confirming does for this person, said once in plain words."""
        target = self.m.target
        n = len(self.chosen())
        if self.loading:
            return tr("正在整理…")
        if target is None:
            return tr("还不确定这是谁。请在「归入」中选择联系人，或新增人物。")
        if target == "skip":
            return tr("不会归档此人。")
        if self.m.failed:
            return tr("暂不归档此人。")
        if target == "new":
            if not self.create.isChecked():
                return tr("不会新增此人。")
            name = self.name.text().strip() or self.m.mention
            return (trn("将新增联系人「{name}」，并写入 {n} 项。", n, name=name)
                    if n else tr("将新增联系人「{name}」。", name=name))
        name = self.page.people[target].name
        return (trn("将在「{name}」的资料中写入 {n} 项。", n, name=name)
                if n else tr("不会修改「{name}」的资料。", name=name))

    def selectable(self):
        if self.m.target == "new" and not self.create.isHidden():
            yield self.create
        for item in self.items:
            if item.safe or item.check.isChecked():
                yield item.check

    def all_checked(self):
        return all(box.isChecked() for box in self.selectable())

    def select(self, on):
        for box in self.selectable():
            box.setChecked(on)


class CapturePage(QWidget):
    result = Signal(object, object, object)
    referenced = Signal(object, str)
    step = Signal(object, int, int)
    mic_ended = Signal(object, str)          # recording, error
    transcribed = Signal(object, str, str)   # stop event, text, error

    def __init__(self, win):
        super().__init__()
        self.setObjectName("CapturePage")
        self.win = win
        self.models = win.models
        self.stop = None
        self.waiting = False
        self.pending = None
        self.saving = False
        self.cards = []
        outer = QHBoxLayout(self)
        outer.setContentsMargins(32, 32, 32, 32)
        outer.setSpacing(40)
        self.composer = QWidget()
        self.review = QWidget()
        outer.addWidget(self.composer, 5)
        outer.addWidget(self.review, 6)
        left = QVBoxLayout(self.composer)
        right = QVBoxLayout(self.review)
        for column in (left, right):
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(16)
        self.top_space = QWidget()
        left.addWidget(self.top_space, 3)
        heading = line(left)
        # The same page-title style as the other destinations (HIG
        # Typography: the same level looks the same everywhere).
        heading.addWidget(caption(tr("速记"), "Display"))
        heading.addStretch()
        self.clear_button = link(heading, tr("清空"), self.clear_text)
        # Where the text goes, before anything is sent (HIG Privacy).
        left.addWidget(caption(tr("由本机模型整理，原文不会保存。确认前不会修改资料。"), "Subtitle"))
        self.input = QPlainTextEdit()
        self.input.setObjectName("CaptureInput")
        self.input.setAccessibleName(tr("速记"))
        self.input.setTabChangesFocus(True)        # Tab moves on; it never traps the keyboard
        self.input.setPlaceholderText(
            tr("今天发生了什么？记下你遇见的人、聊过的事，或者任何值得记住的细节。")
        )
        self.input.setMinimumHeight(116)
        left.addWidget(self.input, 6)
        meta = line(left)
        self.model = caption(self.model_text(self.models.status))
        meta.addWidget(self.model, 1)
        self.counter = caption("")
        meta.addWidget(self.counter)
        status_row = line(left)
        status_row.setSpacing(8)
        # A moving indicator while the model works (HIG Progress indicators).
        self.busy_bar = QProgressBar()
        self.busy_bar.setObjectName("ThinProgress")
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.busy_bar.setFixedWidth(64)
        self.busy_bar.setAccessibleName(tr("正在整理…"))
        self.busy_bar.hide()
        status_row.addWidget(self.busy_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status = caption("", "CaptureStatus")
        status_row.addWidget(self.status, 1)
        # While listening: a red dot, the time and the input level, so it is
        # always plain that the microphone is on.
        self.listening = QWidget()
        strip = QHBoxLayout(self.listening)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(8)
        self.dot = QLabel()
        self.dot.setObjectName("RecordingDot")
        self.dot.setFixedSize(8, 8)
        strip.addWidget(self.dot)
        self.elapsed = caption("", "CaptureStatus")
        strip.addWidget(self.elapsed)
        self.level = QProgressBar()
        self.level.setObjectName("ThinProgress")
        self.level.setTextVisible(False)
        self.level.setRange(0, 100)
        self.level.setFixedWidth(96)
        self.level.setAccessibleName(tr("输入音量"))
        strip.addWidget(self.level, 0, Qt.AlignmentFlag.AlignVCenter)
        strip.addStretch()
        self.listening.hide()
        left.addWidget(self.listening)
        # A disclosure above the list it opens (HIG Disclosure controls).
        row = line(left)
        self.ref_button = link(row, "", self.refs_toggle)
        self.ref_button.setCheckable(True)
        # Spoken without the triangle; the checked state says open or closed.
        self.ref_button.setAccessibleName(tr("用于匹配的资料"))
        row.addStretch()
        self.refs = QPlainTextEdit()
        self.refs.setObjectName("CaptureRefs")
        self.refs.setReadOnly(True)
        self.refs.setMaximumHeight(100)
        self.refs.setAccessibleName(tr("用于匹配的资料"))
        self.refs.hide()
        left.addWidget(self.refs)
        row = line(left)
        row.setSpacing(4)
        link(row, tr("模型管理"), win.show_model)
        row.addStretch()
        self.dictate = button(row, tr("听写"), self.listen)
        self.dictate.setObjectName("DictateButton")
        self.dictate.setIcon(QIcon(MicIcon()))
        self.dictate.setIconSize(QSize(15, 15))
        self.dictate.setToolTip(tr("用麦克风说，本机模型把话转成文字放进速记。录音只在内存里，转完就清掉。"))
        self.analyze = button(row, tr("智能整理"), self.start)
        self.analyze.setProperty("primary", True)
        self.cancel = button(row, tr("取消"), self.cancel_run)
        # Esc stops a run, like Cancel, or dictation, like its 取消 (HIG
        # Keyboards); only while one of them runs.
        self.esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.escape_pressed,
                             context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.esc.setEnabled(False)
        # Shown instead of 听写 and 智能整理 while dictating.  As in a macOS
        # dialog, 取消 comes before the default button.
        self.dictate_cancel = button(row, tr("取消"), self.stop_listening)
        self.dictate_cancel.setObjectName("DictateCancel")
        self.dictate_done = button(row, tr("完成"), self.finish_listening)
        self.dictate_done.setProperty("primary", True)
        self.dictate_cancel.hide()
        self.dictate_done.hide()
        self.recording = None        # mic.Recording while listening or transcribing
        self.voice_stop = None       # threading.Event of the running transcription
        self.voice_waiting = False   # waiting for the model to start
        self.voice_at = 0            # where the text goes
        self.tick = QTimer(self)
        self.tick.setInterval(100)
        self.tick.timeout.connect(self.listen_tick)
        left.addStretch(4)
        row = line(right)
        row.addWidget(caption(tr("归档建议"), "CaptureHeading"))
        row.addStretch()
        self.toggle = link(row, "", lambda: self.select(not self.all_checked()))
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        right.addWidget(caption(tr("确认前不会修改任何资料。")))
        right.addWidget(self.scroll, 1)
        footer = line(right)
        self.count = caption("")
        footer.addWidget(self.count, 1)
        self.save = button(footer, tr("确认归档"), self.commit)
        self.save.setProperty("primary", True)
        self.input.textChanged.connect(self.input_changed)
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(key), self.input, activated=self.start)
        self.models.status_changed.connect(self.model_changed)
        self.result.connect(self.finished)
        self.referenced.connect(self.reference)
        self.step.connect(self.show_step)
        self.mic_ended.connect(self.listen_ended)
        self.transcribed.connect(self.place)
        self.invalidate()

    def set_status(self, text, error=None):
        if error is None:
            error = text in {tr(e) for e in ERRORS}
        self.status.setText(text)
        self.status.setVisible(bool(text))
        tone(self.status, error)

    def model_text(self, status):
        return tr("模型：{status}", status=status.text)

    def refs_toggle(self):
        self.refs.setVisible(self.ref_button.isChecked())
        self.ref_label()

    def ref_label(self):
        arrow = "▾" if self.ref_button.isChecked() else "▸"
        self.ref_button.setText(arrow + " " + tr("用于匹配的资料"))

    def count_text(self):
        n = len(self.input.toPlainText())
        self.counter.setText(f"{n} / {LIMIT}")
        tone(self.counter, n > LIMIT)
        return n

    def input_changed(self):
        text = self.input.toPlainText()
        if self.stop or self.waiting:
            # Not typed (the box is read-only while busy): a reset or a
            # programmatic change cancels the run.
            self.invalidate()
        elif self.cards:
            # Keep the review and its edits; say when it no longer matches
            # (HIG Feedback: no unexpected data loss).
            self.count_text()
            self.busy(False)
            self.stale_notice()
        else:
            self.invalidate()
        if len(text) > LIMIT:
            # Keep the text so it can be shortened (HIG Entering data).
            self.set_status(tr("超过 2000 字，请缩短后再整理。"))

    def stale_notice(self):
        changed = self.input.toPlainText() != self.analyzed_text
        self.set_status(tr("原文已修改。重新整理后建议才会更新。") if changed else "")

    def reset(self):
        """Privacy wipe (lock, another library, after saving): no undo."""
        self.stop_listening()
        self.input.clear()
        self.input.document().clearUndoRedoStacks()
        self.invalidate()

    def clear_text(self):
        """The Clear button: one undo step brings the text back (HIG Undo
        and redo).  Review edits can't come back, so ask first then."""
        if self.cards and not confirm(
            self,
            tr("清空速记？"),
            tr("原文和归档建议都会清掉，建议里的修改无法恢复。"),
            tr("清空"),
            destructive=True,
        ):
            return
        had = bool(self.input.toPlainText())
        cursor = QTextCursor(self.input.document())
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.removeSelectedText()
        self.invalidate()
        self.input.setFocus()
        if had:
            self.set_status(tr("已清空。按 Ctrl+Z 可恢复原文。"))

    def cancel_run(self):
        """Cancel, Esc or a stopped model: end the run.  A per-person retry
        keeps the review and its edits (HIG Feedback: no unexpected data
        loss); a first analysis has nothing to keep."""
        if not self.cards:
            self.invalidate()
            return
        if self.stop:
            self.stop.set()
        self.stop = None
        self.waiting = False
        self.pending = None
        self.busy(False)
        self.stale_notice()

    def show_step(self, stop, done, total):
        if stop is self.stop and total > 1:
            self.set_status(tr("正在核对 {done} / {total} 人", done=done, total=total))

    def invalidate(self):
        if self.stop:
            self.stop.set()
        self.stop = None
        self.waiting = False
        self.pending = None
        self.analyzed_text = ""
        self.library = None
        self.people = {}
        self.cards = []
        self.referenced_keys = set()
        self.refs.clear()
        self.refs.hide()
        self.ref_button.setChecked(False)
        self.ref_button.hide()
        if self.scroll.widget() is not None:
            self.scroll.takeWidget().deleteLater()
        self.review.hide()
        self.top_space.show()
        self.composer.setMaximumWidth(610)
        self.input.setMaximumHeight(268)
        self.count_text()
        if not self.dictating():
            self.set_status("")
        self.ref_label()
        self.busy(False)

    def busy(self, value):
        dictating = self.dictating()
        self.cancel.setVisible(value)
        self.analyze.setVisible(not value and not dictating)
        self.dictate.setVisible(not dictating)
        self.dictate.setEnabled(not value)
        self.scroll.setEnabled(not value)
        # Typing can't cancel a run by accident; Cancel and Esc stop it.
        self.input.setReadOnly(value or dictating)
        self.busy_bar.setVisible(value)
        self.busy_bar.setAccessibleName(tr("正在整理…"))
        self.esc.setEnabled(value or dictating)
        text = self.input.toPlainText()
        self.analyze.setEnabled(not value and bool(text.strip()) and len(text) <= LIMIT)
        self.clear_button.setEnabled(not value and not dictating and (bool(text) or bool(self.cards)))
        if value:
            self.set_status(tr("正在整理…"))
        self.summary()

    # ----------------------------------------------------------- dictation
    def dictating(self):
        return self.recording is not None

    def listen(self):
        """听写: record until 完成, then let the local model write it out."""
        if self.dictating() or self.stop or self.waiting or not self.dictate.isEnabled():
            return
        state = self.models.voice_state()
        if state == "unsupported":
            self.set_status(tr("当前模型不能听写。请在模型管理里换成 Gemma 4 12B 或 E4B。"))
            return
        if state == "missing":
            self.set_status(tr("听写要用模型的语音组件。请先在模型管理里下载。"))
            return
        if len(self.input.toPlainText()) >= LIMIT:
            self.set_status(tr("速记已经有 2000 字，放不下更多了。"))
            return
        try:
            rec = mic.Recording(on_end=lambda error: self.mic_ended.emit(rec, error))
            rec.start()
        except mic.MicError as e:
            self.set_status(str(e))
            return
        self.recording = rec
        self.voice_at = self.input.textCursor().position()
        self.input.setReadOnly(True)
        self.dictate_done.setEnabled(True)
        self.set_status("")
        self.listen_tick()
        self.listening.show()
        self.tick.start()
        self.dictating_buttons(True)

    def escape_pressed(self):
        if self.dictating():
            self.stop_listening()
        else:
            self.cancel.click()

    def dictating_buttons(self, on):
        self.dictate_cancel.setVisible(on)
        self.dictate_done.setVisible(on)
        self.busy(False)
        if on:
            self.dictate_done.setFocus()

    def listen_tick(self):
        rec = self.recording
        if rec is None:
            return
        left = mic.MAX_SECONDS - rec.seconds
        text = tr("正在听写 {time}", time=clock(rec.seconds))
        if left <= 10:
            text += " · " + tr("还能说 {n} 秒", n=int(left))
        self.elapsed.setText(text)
        self.level.setValue(int(rec.level * 100))

    def listen_ended(self, rec, error):
        """The recording thread stopped by itself: the time ran out or the
        microphone went away."""
        if rec is not self.recording or self.listening.isHidden():
            return
        if error:
            self.stop_listening()
            self.set_status(error)
        elif rec.full:
            self.finish_listening()

    def finish_listening(self):
        rec = self.recording
        if rec is None or self.listening.isHidden():
            return
        rec.stop()
        self.tick.stop()
        self.listening.hide()
        self.dictate_done.setEnabled(False)
        if rec.seconds < SHORTEST:
            self.stop_listening()
            self.set_status(tr("没有录到声音。"))
            return
        self.set_status(tr("正在转写…"))
        # The same spinning bar as 整理, so it is plain that work goes on.
        self.busy_bar.setAccessibleName(tr("正在转写…"))
        self.busy_bar.show()
        self.transcribe()

    def transcribe(self):
        """Send the recording to the model, starting it (with its voice part)
        first if it is not running yet."""
        state = self.models.voice_state()
        if state not in ("ok", "restart"):
            self.stop_listening()
            self.set_status(tr("听写要用模型的语音组件。请先在模型管理里下载。"))
            return
        if self.models.status.phase != "ready" or state == "restart":
            m = self.models.current_model()
            if not m.present or m.expected is None or self.models.status.phase == "stopping":
                self.stop_listening()
                self.set_status(tr("请在模型管理中检查模型。"))
                return
            self.set_status(tr("正在加载模型和语音组件…"))
            if state == "restart":
                self.models.reload_with_voice()
            elif not self.models.busy():
                self.models.start()
            if self.models.status.phase in ("failed", "idle", "exited"):
                self.stop_listening()
                self.set_status(tr("模型没有启动，录音已清除。"))
                return
            self.voice_waiting = True
            return
        rec = self.recording
        stop = self.voice_stop = threading.Event()
        server = self.models.server
        transcriber = LlamaTranscriber(server.socket_path, server.key)
        sock, key = server.socket_path, server.key

        def work():
            text, error = "", ""
            audio = rec.audio()
            try:
                if not client.audio_input(sock, key):
                    error = tr("模型没有加载能听音频的语音组件。请在模型管理里重新下载语音组件。")
                else:
                    text = transcriber.transcribe(audio, stop.is_set)
            except client.ClientError:
                error = tr("模型连接异常，请检查模型状态后重试。")
            except Exception:
                error = tr("转写失败")
            finally:
                audio.release()
                rec.wipe()
            if not stop.is_set():
                self.transcribed.emit(stop, text, error)

        threading.Thread(target=work, daemon=True).start()

    def place(self, stop, text, error):
        """Put what the model heard at the cursor, for review before 整理."""
        if stop is not self.voice_stop:
            return
        self.voice_stop = None
        self.recording = None
        self.input.setReadOnly(False)
        self.dictating_buttons(False)
        if error:
            self.set_status(error)
            return
        if not text:
            self.set_status(tr("没有听出文字。"))
            return
        current = self.input.toPlainText()
        at = min(self.voice_at, len(current))
        if at and not current[at - 1].isspace():
            text = join([current[at - 1], text])[1:]   # a space between words only
        cursor = self.input.textCursor()
        cursor.setPosition(at)
        cursor.insertText(text)   # one undo step, like typing
        self.input.setTextCursor(cursor)
        self.input.setFocus()
        # Over the limit, all of it stays so it can be shortened (HIG
        # Entering data), as with typed text.
        self.set_status(tr("超过 2000 字，请缩短后再整理。") if len(current) + len(text) > LIMIT
                        else tr("听写的内容已放进速记。检查一下再整理。"))

    def stop_listening(self):
        """取消, Esc, 清空, lock, library switch, close: the microphone goes
        off and the recording is wiped."""
        rec, self.recording = self.recording, None
        if self.voice_stop:
            self.voice_stop.set()
        self.voice_stop = None
        self.voice_waiting = False
        self.tick.stop()
        self.listening.hide()
        if rec is not None:
            rec.cancel()
            self.input.setReadOnly(False)
            self.set_status("")
            self.dictating_buttons(False)

    def hideEvent(self, event):
        # Leaving the page turns the microphone off, so it is never on
        # where it cannot be seen.
        self.stop_listening()
        super().hideEvent(event)

    def start(self):
        if not self.analyze.isEnabled() or not self.win.library:
            return
        self.invalidate()
        if self.win.scan_errors:
            self.set_status(tr("有资料无法读取，请检查资料库。"))
            return
        self.library = self.win.library
        # The text this review is about: retrying one person uses it too,
        # even after the box was edited.
        self.analyzed_text = self.input.toPlainText()
        self.ref_button.show()
        self.refs.setPlainText(trn("用于匹配的资料共 {n} 份", len(self.win.people)))
        self.today = self.win.today()
        self.people = {
            f"p{i}": deepcopy(p) for i, p in enumerate(self.win.people.values())
        }
        self.run(None)

    def run(self, card):
        if self.dictating():
            return
        self.busy(True)
        if self.models.status.phase != "ready":
            m = self.models.current_model()
            if (
                not m.present
                or m.expected is None
                or self.models.status.phase == "stopping"
            ):
                self.set_status(tr("请在模型管理中检查模型。"))
                self.busy(False)
                return
            self.waiting = True
            self.pending = card
            if not self.models.busy():
                self.models.start()
            return
        stop = self.stop = threading.Event()
        server = self.models.server
        session = Session(
            server.socket_path,
            server.key,
            self.models.running_ctx,
            stop,
            self.analyzed_text,
            self.today,
            self.people,
            lambda k: self.referenced.emit(stop, k),
        )
        match = card.m if card else None

        def work():
            try:
                if match:
                    data = session.detail(match)
                else:
                    data = session.discover()
                    total = sum(1 for m in data if m.target)
                    done = 0
                    for m in data:
                        if m.target:
                            done += 1
                            self.step.emit(stop, done, total)
                            try:
                                m.changes, m.rejected = session.detail(m)
                            except InvalidResponse:
                                # Keep reviewing other people. The card says
                                # this person is not filed and offers a retry.
                                m.failed = True
                error = ""
            except InvalidResponse:
                data, error = None, tr("模型返回的内容无法核对，请重试或简化原文。")
            except client.ClientError:
                data, error = None, tr("模型连接异常，请检查模型状态后重试。")
            except Capacity:
                data, error = None, tr("上下文不足，请缩短输入或调整模型。")
            except Exception:
                data, error = None, tr("整理失败，请重试。")
            if not stop.is_set():
                self.result.emit(stop, card, (data, error))

        threading.Thread(target=work, daemon=True).start()

    def model_changed(self, status):
        self.model.setText(self.model_text(status))
        if self.voice_waiting and status.phase in ("ready", "failed", "idle", "exited"):
            self.voice_waiting = False
            if status.phase == "ready":
                self.transcribe()
            else:
                self.stop_listening()
                self.set_status(tr("模型没有启动，录音已清除。"))
        if self.stop and status.phase != "ready":
            self.cancel_run()
            self.set_status(tr("模型已停止，整理未完成。请重新启动模型后再试。"))
        if self.waiting and status.phase in ("ready", "failed", "idle", "exited"):
            self.waiting = False
            if status.phase == "ready":
                self.run(self.pending)
            else:
                self.set_status(tr("模型已停止，整理未完成。请重新启动模型后再试。"))
                self.busy(False)

    def reference(self, stop, key):
        if stop is self.stop and key not in self.referenced_keys:
            self.referenced_keys.add(key)
            self.refs.appendPlainText(" · ".join(filter(None, identity(self.people[key]))))

    def finished(self, stop, card, outcome):
        if stop is not self.stop:
            return
        self.stop = None
        self.pending = None
        data, error = outcome
        self.set_status(error)
        if error and card:
            card.m.failed = True
            card.render()
        if not error:
            if card:
                card.m.failed = False
                card.m.changes, card.m.rejected = data
                card.render()
                self.stale_notice()
            else:
                if not data:
                    self.set_status(tr("没有可归档的建议"))
                    self.busy(False)
                    return
                self.composer.setMaximumWidth(500)
                self.top_space.hide()
                self.input.setMaximumHeight(340)
                self.review.show()
                widget = QWidget()
                layout = QVBoxLayout(widget)
                layout.setContentsMargins(0, 0, 4, 0)
                layout.setSpacing(20)
                self.cards = [Card(self, m) for m in data]
                for card in self.cards:
                    layout.addWidget(card)
                layout.addStretch()
                self.scroll.setWidget(widget)
        self.busy(False)

    def all_checked(self):
        return all(card.all_checked() for card in self.cards)

    def select(self, on):
        for card in self.cards:
            card.select(on)

    def groups(self):
        groups = []
        for card in self.cards:
            p = self.people.get(card.m.target)
            if not p and not card.create.isChecked():
                continue
            changes = [i.read(p) for i in card.items if i.check.isChecked()]
            if changes or card.create.isChecked():
                keys = [
                    c.key
                    for c in changes
                    if c.key and c.key not in ("phone", "email", "tags", "aliases")
                ]
                if len(set(keys)) != len(keys):
                    key = next(k for k in keys if keys.count(k) > 1)
                    raise Problem(tr("「{name}」的{field}只能选一条。",
                                     name=p.name if p else card.name.text().strip(),
                                     field=field_label(key)))
                if p and any(existing is p for existing, _, _ in groups):
                    raise Problem(tr("「{name}」出现在两张卡片中，请只在一张里归档。",
                                     name=p.name))
                groups.append((p, plain(card.name.text()) if not p else "", changes))
        return groups

    def summary(self):
        enabled = self.scroll.isEnabled()
        for card in self.cards:
            card.toggle.setVisible(len(self.cards) > 1 and len(card.items) > 1
                                   and any(card.selectable()))
            card.toggle.setText(tr("取消全选") if card.all_checked() else tr("全选"))
        self.toggle.setVisible(any(any(card.selectable()) for card in self.cards))
        self.toggle.setEnabled(enabled)
        self.toggle.setText(tr("取消全选") if self.all_checked() else tr("全选"))
        self.count.setVisible(bool(self.cards))
        self.save.setVisible(bool(self.cards))
        for card in self.cards:
            card.effect.setText(card.describe())
        try:
            n = sum(len(changes) + int(p is None) for p, _, changes in self.groups())
            text = tr("已选择 {n} 项", n=n)
            # Say who will not be filed, so a partial save is never a surprise.
            unfiled = sum(card.m.target is None or card.m.failed for card in self.cards)
            if unfiled:
                text += " · " + trn("{n} 人暂不归档", unfiled)
            self.count.setText(text)
        except Problem as e:
            n = 0
            self.count.setText(str(e))
        except ValueError:
            n = 0
            self.count.setText(tr("请检查所选内容和日期。"))
        self.save.setEnabled(bool(n) and enabled and not self.saving)

    def commit(self):
        if self.saving or not self.save.isEnabled():
            return
        self.saving = True
        self.save.setEnabled(False)
        lib = self.library
        try:
            groups = self.groups()
            for p, _, changes in groups:
                for c in changes:
                    if c.op == "remove" and not confirm(
                        self,
                        tr("删除资料"),
                        f"{p.name} · {field_label(c.key)} · {c.value}",
                        tr("删除"),
                        destructive=True,
                    ):
                        return
            if (
                lib is not self.library
                or lib is not self.win.library
                or self.win.current
            ):
                return
            batch.save(lib, groups)
            self.win._today_undo = None
            self.win.reminders_page.hide_undo()
            self.reset()
            self.win.rescan()
            self.set_status(
                tr("归档成功")
                + " · "
                + tr(
                    "已选择 {n} 项",
                    n=sum(len(g[2]) + int(g[0] is None) for g in groups),
                )
            )
        except Exception:
            if lib is self.library:
                self.invalidate()
                self.set_status(tr("归档失败，请检查资料库并重新整理。"))
        finally:
            self.saving = False
            self.summary()
