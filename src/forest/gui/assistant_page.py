"""The 助手 page: ask about the notes, draft a message, or list topics for
the next meeting.

Before anything is sent, the page lists the notes that would go with the
question and lets you switch any of them off.  The answer streams into the
page and stays there; nothing is written back to a note unless you press
「记入往来记录…」, which opens the usual contact dialog on that person.
An email draft can go to the system's mail program with 「在邮件程序中打开…」
(see mailer.py); Forest itself never sends anything.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Callable

from PySide6.QtCore import QEvent, QMimeData, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCompleter, QFrame, QHBoxLayout, QLayout, QLineEdit,
    QPlainTextEdit, QProgressBar, QScrollArea, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

from ..i18n import tr, tr_noop, trn
from .. import mail
from ..llm import prompts
from ..search import filter as tagfilter
from ..search import retrieve as rt
from ..vault.person import Person
from .answer_view import KLIPPER_HINT, AnswerView
from .assistant import AssistantController
from .editor import COLUMN_WIDTH, _Card, _centered, _hairline, _label, _Segmented, label_width
from .llm_control import ModelController, Status
from .mailer import Mailer
from .model_page import _button, _clear_layout, _indent, _left, _section
from .widgets import ChevronCombo, ChipLayout, Switch

# Room for the note wrappers and the chat template around the notes.
WRAP_OVERHEAD = 300
NO_TAG = tr_noop("不限")
LAYER_LABELS = {rt.MANUAL: tr_noop("你选的"), rt.TAG: tr_noop("带这个标签"), rt.MENTION: tr_noop("问题里提到了"),
                rt.KEYWORD: tr_noop("关键词相关")}
PLACEHOLDERS = {
    prompts.CHAT: tr_noop("聊聊你的问题。输入 @ 可搜索并添加联系人参考资料。"),
    prompts.ASK: tr_noop("问点什么，比如：Lena 在哪家公司？我答应过王晓什么？"),
    prompts.DRAFT: tr_noop("想说什么，比如：谢谢他上次的建议，问问暑期实习的时间。可以不写。"),
    prompts.TOPICS: tr_noop("有什么想补充的，比如：这次是去 office hour。可以不写。"),
}

# What a screen reader calls the request box for each task.
QUESTION_NAMES = {prompts.CHAT: tr_noop("问题"), prompts.ASK: tr_noop("问题"),
                  prompts.DRAFT: tr_noop("补充说明"), prompts.TOPICS: tr_noop("补充说明")}
# A cited note inside brackets, e.g. [alex-morgan.md] or [a.md, b.md].
CITATION = re.compile(r"\[([^\[\]\n]+?\.md(?:\s*[,\uff0c\u3001;\uff1b]\s*[^\[\]\n]+?\.md)*)\]")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]{}()#+\-.!|<>~])")


def _escape_markdown(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text)


class PeopleEdit(QWidget):
    """Chips for the people picked by hand, plus a box that completes names."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._people: dict[str, Person] = {}
        self._choices: dict[str, str] = {}
        self._stems: list[str] = []
        self._layout = ChipLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.input = QLineEdit(self)
        self.input.setPlaceholderText(tr("输入姓名添加"))
        self.input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._model = QStringListModel(self)
        self.completer = QCompleter(self._model, self)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.input.setCompleter(self.completer)
        self.completer.activated.connect(self._add_text)
        self.input.returnPressed.connect(lambda: self._add_text(self.input.text()))
        self._layout.addWidget(self.input)

    def set_people(self, people: dict[str, Person]) -> None:
        self._people = people
        choices = {}
        for stem, p in people.items():
            for name in {stem, p.name, *p.aliases}:
                if name.strip():
                    choices.setdefault(name, set()).add(stem)
        self._choices = {name if len(stems) == 1 else f"{name} [{stem}]": stem
                         for name, stems in choices.items() for stem in stems}
        self._model.setStringList(sorted(self._choices, key=str.casefold))
        kept = [s for s in self._stems if s in people]
        if kept != self._stems:
            self._stems = kept
            self._rebuild()
            self.changed.emit()

    def stems(self) -> list[str]:
        return list(self._stems)

    def set_stems(self, stems: list[str]) -> None:
        self._stems = [s for s in stems if s in self._people]
        self._rebuild()
        self.changed.emit()

    def find(self, text: str) -> str | None:
        t = text.strip().casefold()
        if not t:
            return None
        matches = {stem for label, stem in self._choices.items() if label.casefold() == t}
        return next(iter(matches)) if len(matches) == 1 else None

    def _add_text(self, text: str) -> None:
        stem = self.find(text)
        QTimer.singleShot(0, self.input.clear)     # after the completer has written its text
        if stem and stem not in self._stems:
            self._stems.append(stem)
            self._rebuild()
            self.changed.emit()

    def remove(self, stem: str) -> None:
        if stem in self._stems:
            self._stems.remove(stem)
            self._rebuild()
            self.changed.emit()

    def chips(self) -> list[QToolButton]:
        return [w for w in self.findChildren(QToolButton) if w.property("chip") is not None]

    def _rebuild(self) -> None:
        old = self.chips()
        had_focus = any(c.hasFocus() for c in old)
        for c in old:
            self._layout.removeWidget(c)
            c.hide()
            c.setProperty("chip", None)        # gone from chips() before it is deleted
            c.deleteLater()
        chips = []
        for i, stem in enumerate(self._stems):
            b = QToolButton(self)
            b.setText(f"{self._people[stem].name or stem}  ×")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("chip", stem)
            b.setToolTip(tr("点击去掉"))
            # Read as an action, not as "name ×" (HIG Accessibility).
            b.setAccessibleName(tr("去掉 {name}", name=self._people[stem].name or stem))
            b.clicked.connect(lambda _=False, s=stem: self.remove(s))
            self._layout.insertWidget(i, b)
            chips.append(b)
        # Tab reaches the chips in the order they are shown, before the
        # name box (HIG Keyboards: focus follows the visual order).
        # setTabOrder ignores a widget that takes no focus, so start from
        # the last focusable widget before this one.
        prev = self.input.previousInFocusChain()
        while prev is not self.input and (
                prev in old or not prev.focusPolicy() & Qt.FocusPolicy.TabFocus):
            prev = prev.previousInFocusChain()
        for a, b in zip([prev, *chips], [*chips, self.input]):
            if a is not self.input:
                QWidget.setTabOrder(a, b)
        if had_focus:
            self.input.setFocus()      # a removed chip hands the keyboard on


def _plain_labels(seg: _Segmented, labels: list[str]) -> None:
    """Show '&' literally (People Q&A), with no mnemonic underline."""
    for b, text in zip(seg.buttons, labels):
        b.setText(text.replace("&", "&&"))


class _NoteRow(QWidget):
    def __init__(self, c: rt.Candidate, on: bool, skipped: bool, toggled: Callable[[str, bool], None]):
        super().__init__()
        self.stem = c.person.stem
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 3, 0, 3)
        h.setSpacing(12)
        v = QVBoxLayout()
        v.setSpacing(1)
        self.title = _label(c.person.name or c.person.stem, "ReminderTitle")
        why = tr(LAYER_LABELS.get(c.layer, ""))
        self.detail = _label(f"{self.stem}.md · {why}", "ReminderDetail")
        v.addWidget(self.title)
        v.addWidget(self.detail)
        h.addLayout(v, 1)
        if c.truncated:
            pill = _label(tr("只放了前面几节"), "Pill")
            pill.setProperty("tone", "soon")
            pill.setToolTip(tr("笔记太长，只放了资料、人物印象、近期关注和最近 10 条往来记录"))
            h.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.size = _label(tr("约 {tokens} token", tokens=c.tokens) if not skipped else tr("放不下"), "ReminderDetail")
        h.addWidget(self.size, 0, Qt.AlignmentFlag.AlignVCenter)
        self.switch = Switch()
        self.switch.setAccessibleName(f"{self.title.text()} · {self.stem}.md")
        self.switch.setChecked(on and not skipped)
        self.switch.setEnabled(not skipped)
        self.switch.setToolTip(tr("关掉就不发给模型"))
        self.switch.toggled.connect(lambda v: toggled(self.stem, v))
        h.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        if skipped:
            self.title.setEnabled(False)


class AssistantPage(QWidget):
    record_contact = Signal(str, str)        # stem, occasion
    open_model_page = Signal()

    def __init__(self, ctl: AssistantController, models: ModelController, parent=None,
                 prompter=None, mailer: Mailer | None = None):
        super().__init__(parent)
        self.ctl = ctl
        self.models = models
        self.prompter = prompter
        self.mailer = mailer or Mailer(self)
        self.mailer.finished.connect(self._mail_opened)
        self._mail_note = ""
        self.people: dict[str, Person] = {}
        self.retrieval: rt.Retrieval | None = None
        self._off: set[str] = set()              # notes switched off by hand
        self._used: list[rt.Candidate] = []      # notes sent with the last question
        self._last_task = prompts.CHAT
        self._active_task = prompts.CHAT
        self._history: list[tuple[str, str]] = []
        self._sent_question = ""
        self._accept_turn = False
        self._last_channel = "wechat"
        self._answer = ""
        self._failed = False                     # the last turn ended in an error

        self.title = _label(tr("助手"), "Display")
        self.subtitle = _label(tr("在本地讨论问题或使用人物笔记。问题和回答不写日志，也不会写回笔记。"),
                               "Subtitle")
        self.subtitle.setWordWrap(True)
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(4, 32, 4, 20)
        hl.setSpacing(5)
        hl.addWidget(self.title)
        hl.addWidget(self.subtitle)

        # ---- model not ready
        self.model_state = _label("", "ReminderTitle")
        self.model_state.setWordWrap(True)      # large text in a narrow window
        self.model_hint = _label("", "ReminderDetail")
        self.model_hint.setWordWrap(True)
        self.btn_model = _button(tr("模型管理"), flat=True)
        self.btn_model.clicked.connect(self.open_model_page.emit)
        self.btn_start = _button(tr("启动模型"), primary=True)
        self.btn_start.clicked.connect(lambda: self.models.start())
        mw = QWidget()
        mh = QHBoxLayout(mw)
        mh.setContentsMargins(0, 6, 0, 6)
        mh.setSpacing(12)
        mv = QVBoxLayout()
        mv.setSpacing(2)
        mv.addWidget(self.model_state)
        mv.addWidget(self.model_hint)
        mh.addLayout(mv, 1)
        mh.addWidget(self.btn_model, 0, Qt.AlignmentFlag.AlignVCenter)
        mh.addWidget(self.btn_start, 0, Qt.AlignmentFlag.AlignVCenter)
        self.model_card = _Card()
        self.model_card.add_row(None, mw)

        # ---- question
        task_labels = [tr(prompts.TASK_LABELS[t]) for t in prompts.TASKS]
        self.task = _Segmented(task_labels)
        _plain_labels(self.task, task_labels)
        self.task.group.idClicked.connect(lambda _i: self._task_changed())
        self.who = PeopleEdit()
        self.who.changed.connect(self._references_changed)
        self.tag = ChevronCombo()
        self.tag.addItem(tr(NO_TAG))
        self.tag.setMinimumWidth(160)
        self.tag.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.tag.currentIndexChanged.connect(self._schedule)
        # Any language the user types; default English.  Only a cleaned
        # language name ever reaches the prompt (prompts.clean_language).
        self.language = QLineEdit()
        self.language.setObjectName("LanguageEdit")
        self.language.setPlaceholderText(prompts.DEFAULT_LANGUAGE)
        self.language.setMaxLength(prompts.MAX_LANGUAGE_LEN)
        self.language.setMaximumWidth(180)
        # Room for "English" and its padding, so the field never clips.
        self.language.setMinimumWidth(self.language.fontMetrics().horizontalAdvance("English") + 36)
        self.language.setAccessibleName(tr("语言"))
        self.language.setToolTip(tr("想用什么语言写都可以，比如 English、中文、日本語、Deutsch"))
        self.language.setText(prompts.clean_language(models.settings.draft_language)
                              or prompts.DEFAULT_LANGUAGE)
        self.language.textChanged.connect(self._language_edited)
        self.language.editingFinished.connect(self._save_language)
        channel_labels = [tr(prompts.CHANNEL_LABELS[k]) for k in prompts.CHANNELS]
        self.channel = _Segmented(channel_labels)
        _plain_labels(self.channel, channel_labels)
        self.channel.setMinimumWidth(160)
        self.channel.setAccessibleName(tr("消息类型"))
        # The pop-up stand-in for narrow windows and large text.
        self.compact_channel = ChevronCombo()
        self.compact_channel.setAccessibleName(tr("消息类型"))
        self.compact_channel.addItems(channel_labels)
        self.compact_channel.setCurrentIndex(self.channel.group.checkedId())
        self.compact_channel.activated.connect(lambda i: self.channel.buttons[i].click())
        self.channel.group.idClicked.connect(self.compact_channel.setCurrentIndex)
        self.compact_channel.hide()
        self.question = QPlainTextEdit()
        self.question.installEventFilter(self)
        self.question.setObjectName("QuestionEdit")
        self.question.setTabChangesFocus(True)
        self.question.setFixedHeight(max(86, self.question.fontMetrics().lineSpacing() * 3 + 24))
        self.question.textChanged.connect(self._schedule)
        self.send_hint = _label(tr("Ctrl+Enter 发送"), "Hint")
        self.btn_stop = _button(tr("停止"))
        self.btn_stop.clicked.connect(self.ctl.stop)
        # Esc stops an answer (HIG Keyboards: Esc cancels the current
        # process).  Enabled only while answering, so Esc means nothing
        # else on this page otherwise.
        self.esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.ctl.stop,
                             context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.esc.setEnabled(False)
        self.btn_send = _button(tr("发送"), primary=True)
        self.btn_send.clicked.connect(self.send)
        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(keys), self.question, activated=self.send)
        bw = QWidget()
        bh = QHBoxLayout(bw)
        bh.setContentsMargins(0, 2, 0, 4)
        bh.setSpacing(10)
        self.send_hint.setWordWrap(True)
        bh.addWidget(self.send_hint, 1)
        bh.addWidget(self.btn_stop)
        bh.addWidget(self.btn_send)
        qw = QWidget()
        qv = QVBoxLayout(qw)
        qv.setContentsMargins(0, 6, 0, 2)
        qv.setSpacing(8)
        qv.addWidget(self.question)
        qv.addWidget(bw)
        self.lang_row = QWidget()
        lr = QHBoxLayout(self.lang_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(8)
        self._lang_lead = _label(tr("用"), "ReminderDetail")
        self._lang_mid = _label(tr("写成"), "ReminderDetail")
        lr.addWidget(self._lang_lead)
        lr.addWidget(self.language)
        lr.addWidget(self._lang_mid)
        lr.addWidget(self.channel)
        lr.addWidget(self.compact_channel)
        lr.addStretch(1)
        tw = QWidget()
        tv = QVBoxLayout(tw)
        tv.setContentsMargins(0, 2, 0, 2)
        tv.setSpacing(8)
        self.task_row = _left(self.task)
        self.compact_task = ChevronCombo()
        self.compact_task.setAccessibleName(tr("任务"))
        self.compact_task.addItems(task_labels)
        self.compact_task.activated.connect(lambda i: self.task.buttons[i].click())
        self.compact_task.hide()
        tv.addWidget(self.task_row)
        tv.addWidget(self.compact_task)
        tv.addWidget(self.lang_row)
        self.ask_card = _Card()
        self.ask_card.add_row(tr("任务"), tw)
        self.ask_card.add_row(tr("关于谁"), self.who)
        # The tag row hides in Free Chat, so it carries its own label (in
        # the same right-aligned column as the rows above) and its own
        # hairline, which hides with it (HIG Layout: align elements).
        self.tag_row = QWidget()
        th = QHBoxLayout(self.tag_row)
        th.setContentsMargins(0, 0, 0, 0)
        th.setSpacing(12)
        tag_label = _label(tr("标签"), "FieldLabel")
        tag_label.setFixedWidth(label_width())
        tag_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        tag_label.setBuddy(self.tag)
        self.tag.setAccessibleName(tr("标签"))
        th.addWidget(tag_label)
        th.addWidget(self.tag)
        th.addStretch()
        first = self.ask_card.lay.count()
        self.ask_card.add_row(None, self.tag_row, inset=18 + label_width() + 12)
        self.tag_line = self.ask_card.lay.itemAt(first).layout().itemAt(0).widget()
        self.ask_card.add_row(None, qw)

        # ---- notes that would be sent
        self.notes_title = _section(tr("会一起发给模型的笔记"))
        self.notes_card = _Card()
        self.notes_box = QVBoxLayout()
        self.notes_box.setContentsMargins(0, 0, 0, 0)
        self.notes_box.setSpacing(0)
        nw = QWidget()
        nw.setLayout(self.notes_box)
        self.notes_card.add_row(None, nw)
        self.notes_hint = _label("", "Hint")
        self.notes_hint.setWordWrap(True)

        # ---- answer
        self.used_label = _label("", "ReminderDetail")
        self.used_label.setWordWrap(True)
        self.not_found = _label(tr("笔记里没有"), "Pill")
        self.not_found.setProperty("tone", "overdue")
        self.not_found.setToolTip(tr("模型说笔记里找不到问到的信息"))
        self.answer = AnswerView(confirm=self._confirm_link)
        self.answer.rewrite = self._cite_names
        # One moving indicator while the model works (HIG Progress
        # indicators: keep them moving), beside the one status line.
        self.busy_bar = QProgressBar()
        self.busy_bar.setObjectName("ThinProgress")
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.busy_bar.setFixedWidth(64)
        self.busy_bar.setAccessibleName(tr("正在回答…"))
        self.busy_bar.hide()
        self.answer_state = _label("", "Hint")
        self.answer_state.setWordWrap(True)
        self.btn_retry = _button(tr("重试"), flat=True)
        self.btn_retry.clicked.connect(self.retry)
        self.btn_copy = _button(tr("复制"), flat=True)
        self.btn_copy.setToolTip(tr("只复制模型写的这段文字。已请求 Klipper 忽略，其他工具可能保留副本。"))
        self.btn_copy.clicked.connect(self.copy_answer)
        self.btn_log = _button(tr("记入往来记录…"), flat=True)
        self.btn_log.setToolTip(tr("打开「记一次互动」，记下你发了这条消息。草稿本身不会写进笔记。"))
        self.btn_log.clicked.connect(self._log_clicked)
        self.btn_mail = _button(tr("在邮件程序中打开…"), primary=True)
        self.btn_mail.setToolTip(tr("用系统的邮件程序打开这封邮件，收件人、主题和正文都填好。"
                                 "Forest 不会自己发出去。"))
        self.btn_mail.clicked.connect(self.prepare_mail)
        aw = QWidget()
        av = QVBoxLayout(aw)
        av.setContentsMargins(0, 8, 0, 6)
        av.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.used_label, 1)
        top.addWidget(self.not_found, 0, Qt.AlignmentFlag.AlignTop)
        av.addLayout(top)
        av.addWidget(self.answer)
        # In a narrow window the status line takes its own row above the
        # buttons, so a long status never pushes them out of view (HIG
        # Layout: adapt gracefully).
        self._state_row = QHBoxLayout()
        self._state_row.setSpacing(8)
        av.addLayout(self._state_row)
        self._foot = foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(0)                       # right-aligns the buttons on their own
        foot.addWidget(self.busy_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        foot.addWidget(self.answer_state, 1)
        foot.addWidget(self.btn_retry)
        foot.addWidget(self.btn_log)
        foot.addWidget(self.btn_copy)
        foot.addWidget(self.btn_mail)
        av.addLayout(foot)
        self.answer_title = _section(tr("回答"))
        self.answer_card = _Card()
        self.answer_card.add_row(None, aw)

        col = QWidget()
        cl = QVBoxLayout(col)
        cl.setContentsMargins(0, 0, 0, 28)
        cl.setSpacing(12)
        cl.addWidget(self.model_card)
        cl.addWidget(self.ask_card)
        # What goes to the model stays right under the question, above the
        # answer, so a follow-up is never sent with the list out of view
        # (HIG Privacy: be transparent about how data is used).
        cl.addSpacing(6)
        cl.addWidget(self.notes_title)
        cl.addWidget(self.notes_card)
        cl.addWidget(_indent(self.notes_hint))
        cl.addSpacing(6)
        cl.addWidget(self.answer_title)
        cl.addWidget(self.answer_card)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(0)
        hv.addWidget(_centered(head))
        hv.addWidget(_centered(col))
        hv.addStretch(1)
        self.scroll = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(holder)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh_notes)
        ctl.piece.connect(self._on_piece)
        ctl.finished.connect(self._on_finished)
        models.status_changed.connect(self.show_model_status)
        self.answer_title.hide()
        self.answer_card.hide()
        self._task_changed()
        self.show_model_status(models.status)

    # ------------------------------------------------------------- inputs
    def current_task(self) -> str:
        return prompts.TASKS[self.task.group.checkedId()]

    def current_language(self) -> str:
        """The cleaned language name; English when the field holds something else."""
        return prompts.clean_language(self.language.text()) or prompts.DEFAULT_LANGUAGE

    def language_ok(self) -> bool:
        return prompts.clean_language(self.language.text()) is not None

    def _language_edited(self) -> None:
        bad = bool(self.language.text().strip()) and not self.language_ok()
        if bool(self.language.property("invalid")) != bad:
            self.language.setProperty("invalid", bad)
            self.language.style().unpolish(self.language)
            self.language.style().polish(self.language)
        self._update_buttons()
        self._schedule()

    def _save_language(self) -> None:
        lang = prompts.clean_language(self.language.text())
        st = self.models.settings
        if lang and lang != st.draft_language:
            st.draft_language = lang
            self.models.save_settings()

    def current_channel(self) -> str:
        return prompts.CHANNELS[self.channel.group.checkedId()]

    def selected_tag(self) -> str | None:
        t = self.tag.currentText()
        return None if self.tag.currentIndex() <= 0 or not t else t

    def set_people(self, people: dict[str, Person]) -> None:
        self.people = people
        self.who.set_people(people)
        current = self.tag.currentText()
        self.tag.blockSignals(True)
        self.tag.clear()
        self.tag.addItem(tr(NO_TAG))
        self.tag.addItems(tagfilter.all_tags(list(people.values())))
        i = self.tag.findText(current)
        self.tag.setCurrentIndex(max(i, 0))
        self.tag.blockSignals(False)
        self._off &= set(people)
        self.refresh_notes()

    def reset(self) -> None:
        """Forget the question and the answer (another library was opened)."""
        self._forget_turn()
        self.task.buttons[prompts.TASKS.index(prompts.CHAT)].setChecked(True)
        self._task_changed()
        self.question.clear()
        self.who.set_stems([])
        self._off.clear()
        self._used = []
        self._answer = ""
        self.answer.clear()
        self.answer_title.hide()
        self.answer_card.hide()

    def _forget_turn(self) -> None:
        self._accept_turn = False
        self.ctl.stop()
        self._history.clear()
        self._sent_question = ""
        self._used = []
        self._answer = ""
        self.answer.clear()
        self.used_label.clear()
        self._set_state("")
        self._failed = False
        self.answer_title.hide()
        self.answer_card.hide()
        self._update_buttons()

    def _references_changed(self) -> None:
        if self.current_task() == prompts.CHAT:
            self._forget_turn()
            self._off.intersection_update(self.who.stems())
        self._schedule()

    def eventFilter(self, watched, event):
        if (watched is self.question and event.type() == QEvent.Type.KeyPress
                and event.text() == "@" and self.current_task() == prompts.CHAT):
            cursor = self.question.textCursor()
            before = self.question.toPlainText()[:cursor.position()]
            if not before or before[-1].isspace():
                self.who.input.setFocus()
                self.who.completer.complete()
                return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Allow for the centered column, card insets, field label and scrollbar.
        widest = max(self.task.sizeHint().width(), self._lang_row_width())
        compact = min(self.width() - 56, COLUMN_WIDTH) < widest + label_width() + 76
        if compact != (self._state_row.indexOf(self.answer_state) >= 0):
            self._place_state(compact)
        if compact != self.compact_channel.isVisibleTo(self.lang_row):
            focused = self.compact_channel.hasFocus() or any(b.hasFocus() for b in self.channel.buttons)
            self.channel.setVisible(not compact)
            self.compact_channel.setVisible(compact)
            if focused:
                (self.compact_channel if compact else self.channel.group.checkedButton()).setFocus()
        if compact != self.task_row.isHidden():
            focused = self.compact_task.hasFocus() or any(b.hasFocus() for b in self.task.buttons)
            self.task_row.setVisible(not compact)
            self.compact_task.setVisible(compact)
            if focused:
                (self.compact_task if compact else self.task.group.checkedButton()).setFocus()

    def _place_state(self, own_row: bool) -> None:
        """Put the answer's status line (and its busy bar) on its own row
        above the buttons, or back beside them."""
        layout, at = (self._state_row, 0) if own_row else (self._foot, 1)
        for lay in (self._state_row, self._foot):
            lay.removeWidget(self.busy_bar)
            lay.removeWidget(self.answer_state)
        layout.insertWidget(at, self.busy_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.insertWidget(at + 1, self.answer_state, 1)

    def _lang_row_width(self) -> int:
        """The language row's width with the segmented channel picker."""
        parts = (self._lang_lead.sizeHint().width(), self.language.minimumWidth(),
                 self._lang_mid.sizeHint().width(), self.channel.sizeHint().width())
        return sum(parts) + 8 * (len(parts) - 1)

    def _task_changed(self) -> None:
        self.compact_task.setCurrentIndex(self.task.group.checkedId())
        task = self.current_task()
        if task != self._active_task:
            # Only the conversation ends.  What the user typed and picked
            # stays, so switching the task never throws work away (HIG
            # Feedback: warn before unexpected data loss).
            self._forget_turn()
            self._active_task = task
        self.tag_row.setVisible(task != prompts.CHAT)
        self.tag_line.setVisible(task != prompts.CHAT)
        self.question.setAccessibleName(tr(QUESTION_NAMES[task]))
        self.who.input.setPlaceholderText(tr("@ 搜索或添加联系人") if task == prompts.CHAT
                                          else tr("输入姓名添加"))
        self.lang_row.setVisible(task == prompts.DRAFT)
        self.question.setPlaceholderText(tr(PLACEHOLDERS[task]))
        self._schedule()

    def _schedule(self) -> None:
        self._timer.start()

    # -------------------------------------------------------------- notes
    def context_length(self) -> int:
        if self.models.status.phase == "ready" and self.models.running_ctx:
            return self.models.running_ctx
        return self.models.ctx_for(self.models.current_model())

    def budget(self) -> int:
        task = self.current_task()
        system = prompts.system_prompt(task, self.current_language(), self.current_channel())
        instr = prompts.instruction(task, self.question.toPlainText(), self._people_names(self.who.stems()),
                                    self.current_language(), self.current_channel())
        if task == prompts.CHAT:
            instr += "\n" + "\n".join(text for pair in self._history for text in pair)
        return max(0, rt.token_budget(self.context_length(), system, instr,
                                      reserve=prompts.MAX_ANSWER_TOKENS[task]) - WRAP_OVERHEAD)

    def refresh_notes(self) -> None:
        self._timer.stop()
        tag = self.selected_tag()
        q = self.question.toPlainText()
        manual = self.who.stems()
        # A draft or a topic list is about the people you picked (and the
        # tag, if any); the request text does not pull in other people.
        search = q if self.current_task() == prompts.ASK else ""
        if self.current_task() == prompts.CHAT:
            chosen = [self.people[s] for s in manual if s in self.people]
            self.retrieval = rt.retrieve(chosen, "", self.budget(), manual=manual) if chosen else None
        elif not self.people or not (search.strip() or manual or tag):
            self.retrieval = None
        else:
            self.retrieval = rt.retrieve(list(self.people.values()), search, self.budget(),
                                         manual=manual, tags=[tag] if tag else [])
        self._show_notes()
        self._update_buttons()

    def _show_notes(self) -> None:
        _clear_layout(self.notes_box)
        r = self.retrieval
        rows = []
        if r is not None:
            rows = [(c, False) for c in r.selected] + [(c, True) for c in r.skipped]
        for i, (c, skipped) in enumerate(rows):
            if i:
                self.notes_box.addWidget(_hairline())
            self.notes_box.addWidget(_NoteRow(c, c.person.stem not in self._off, skipped, self._toggle))
        if not rows:
            first = (tr("还没有要发的笔记。输入问题，或者在「关于谁」里选人，或选一个标签。")
                     if self.current_task() == prompts.ASK else tr("在「关于谁」里选要写给谁、要见谁。"))
            if self.current_task() == prompts.CHAT:
                first = tr("自由对话默认不读取人物笔记。可以用 @ 或手动选择联系人。")
            empty = _label(first if r is None else tr("没找到相关的笔记。可以在「关于谁」里直接选人。"), "ReminderDetail")
            empty.setWordWrap(True)
            self.notes_box.addWidget(empty)
        self._update_notes_hint()

    def _toggle(self, stem: str, on: bool) -> None:
        if self.current_task() == prompts.CHAT:
            self._forget_turn()
        if on:
            self._off.discard(stem)
        else:
            self._off.add(stem)
        self._update_notes_hint()
        self._update_buttons()

    def notes_to_send(self) -> list[rt.Candidate]:
        if self.retrieval is None:
            return []
        return [c for c in self.retrieval.selected if c.person.stem not in self._off]

    def _update_notes_hint(self) -> None:
        r = self.retrieval
        if r is None:
            self.notes_hint.setText("")
            return
        send = self.notes_to_send()
        used = sum(c.tokens for c in send)
        text = trn("{n} 篇，约 {used} token，这次最多能放约 {budget} token。", len(send),
                   used=used, budget=r.budget)
        if r.skipped:
            text += tr(" 放不下的笔记没有发；想换着发，可以关掉上面几篇，或者在「关于谁」里只选要问的人。")
        self.notes_hint.setText(text)

    # ------------------------------------------------------------- model
    def show_model_status(self, st: Status) -> None:
        ready = st.phase == "ready"
        self.model_card.setVisible(not ready)
        busy = st.phase in ("checking", "verifying", "loading", "stopping")
        if st.phase in ("idle",):
            self.model_state.setText(tr("模型还没启动"))
            self.model_hint.setText(tr("启动后才能提问。第一次启动要核对模型文件，大模型要等十几秒。"))
        elif busy:
            self.model_state.setText(st.text)
            self.model_hint.setText(tr("就绪后就可以发送。"))
        else:
            self.model_state.setText(st.text)
            self.model_hint.setText(st.hint or tr("可以点「模型管理」查看。"))
        self.btn_start.setText(tr("重新启动模型") if st.phase == "exited" else tr("启动模型"))
        self.btn_start.setVisible(not busy)
        self.btn_start.setEnabled(not busy)
        self._update_buttons()

    # -------------------------------------------------------------- send
    def _people_names(self, stems: list[str]) -> list[str]:
        return [self.people[s].name or s for s in stems if s in self.people]

    def why_not_send(self) -> str:
        if self.ctl.busy():
            return tr("正在回答")
        if not self.ctl.ready():
            return tr("模型就绪后才能发送")
        task = self.current_task()
        if task in (prompts.ASK, prompts.CHAT) and not self.question.toPlainText().strip():
            return tr("先写下问题")
        if task in (prompts.DRAFT, prompts.TOPICS) and not self.who.stems():
            return tr("先在「关于谁」里选一个人")
        if task == prompts.DRAFT and not self.language.text().strip():
            return tr("写上用什么语言，比如 English")
        if task == prompts.DRAFT and not self.language_ok():
            return tr("语言只写名字就好，比如 English、日本語，最多 {max} 个字", max=prompts.MAX_LANGUAGE_LEN)
        if not self.notes_to_send() and task in (prompts.DRAFT, prompts.TOPICS):
            return tr("所选人物的笔记都已关掉，至少打开一篇。")
        return ""

    def _update_buttons(self) -> None:
        why = self.why_not_send()
        self.btn_send.setEnabled(not why)
        self.btn_send.setToolTip(why)
        busy = self.ctl.busy()
        self.btn_stop.setVisible(busy)
        self.esc.setEnabled(busy)
        # The busy state shows once, in the answer card; this line says how
        # to stop, why Send is off, or how to send.
        self.send_hint.setText(tr("按 Esc 停止") if busy else (why or tr("Ctrl+Enter 发送")))
        self.busy_bar.setVisible(busy and self._accept_turn)
        # The answer's actions appear once there is an answer to act on,
        # instead of sitting there disabled while it streams.
        done = not busy and bool(self._answer)
        self.btn_copy.setVisible(done)
        self.btn_copy.setEnabled(done)
        self.btn_log.setVisible(done and self._last_task == prompts.DRAFT and len(self._used) == 1)
        self.btn_log.setEnabled(done)
        self.btn_mail.setVisible(done and self._last_task == prompts.DRAFT and self._last_channel == "email")
        self.btn_mail.setEnabled(done)
        self.btn_retry.setVisible(not busy and self._failed)
        self.btn_retry.setEnabled(not why or why == tr("先写下问题"))
        self.btn_retry.setToolTip("" if self.btn_retry.isEnabled() else why)

    def send(self) -> None:
        if self._timer.isActive():
            self.refresh_notes()
        if self.why_not_send():
            return
        task = self.current_task()
        if task == prompts.DRAFT:
            self._save_language()
        send = self.notes_to_send()
        manual = self.who.stems()
        names = self._people_names(manual)
        if not names and task != prompts.ASK and len(send) == 1:
            names = [send[0].person.name or send[0].person.stem]
        notes = [prompts.Note(f"{c.person.stem}.md", c.text) for c in send]
        question = self.question.toPlainText()
        opts = {"history": tuple(self._history)} if task == prompts.CHAT else {}
        err = self.ctl.send(task, question, notes, names,
                            self.current_language(), self.current_channel(), **opts)
        self._accept_turn = not err
        self._sent_question = question
        if task == prompts.CHAT and not err:
            self.question.clear()
        self._used = send
        self._last_task = task
        self._last_channel = self.current_channel()
        self._answer = ""
        self._failed = bool(err)
        self.answer.clear()
        self.answer.hide()                       # shown with the first words, no empty gap
        self.not_found.hide()
        self.answer_title.show()
        self.answer_card.show()
        used = tr("、").join(c.person.name or c.person.stem for c in send) or tr("没有")
        self.used_label.setText(tr("本次用到的笔记：{used}", used=used))
        self._set_state(err or tr("正在回答…"), error=bool(err))
        self._update_buttons()
        QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(self.answer_card, 0, 24))

    def retry(self) -> None:
        """Send the last question again after an error."""
        if self.ctl.busy():
            return
        if not self.question.toPlainText().strip() and self._sent_question.strip():
            self.question.setPlainText(self._sent_question)
        self.send()

    def _set_state(self, text: str, error: bool = False) -> None:
        """The answer card's status line; errors in the error tone (HIG
        Feedback: show when a command can't be carried out)."""
        self.answer_state.setText(text)
        if bool(self.answer_state.property("tone")) != error:
            self.answer_state.setProperty("tone", "error" if error else None)
            self.answer_state.style().unpolish(self.answer_state)
            self.answer_state.style().polish(self.answer_state)

    def _cite_names(self, text: str) -> str:
        """Show [alex-morgan.md] as [Alex Morgan] for the notes sent this
        turn, when the name is unambiguous; anything else stays as written."""
        names = {c.person.stem: c.person.name or c.person.stem for c in self._used}
        counts = Counter(names.values())

        def one(part: str) -> str | None:
            stem = part.strip()[:-3]
            name = names.get(stem)
            return name if name is not None and counts[name] == 1 else None

        def sub(m: re.Match) -> str:
            parts = re.split(r"\s*[,\uff0c\u3001;\uff1b]\s*", m.group(1))
            shown = [one(p) for p in parts]
            if not all(shown):
                return m.group(0)
            return "\\[" + _escape_markdown(tr("、").join(shown)) + "\\]"
        return CITATION.sub(sub, text) if names else text

    def _on_piece(self, text: str) -> None:
        if not self._accept_turn:
            return
        self._answer += text
        self.answer.append(text)
        if self._answer.strip() and self.answer.isHidden():
            self.answer.show()

    def _on_finished(self, err: str, stopped: bool) -> None:
        if not self._accept_turn:
            self._update_buttons()
            return
        self._accept_turn = False
        self.answer.finish()
        self._failed = bool(err) or (not stopped and not self._answer.strip())
        self.answer.setVisible(bool(self._answer.strip()))
        if (err or stopped or not self._answer.strip()) and self._last_task == prompts.CHAT \
                and not self.question.toPlainText().strip():
            # A chat question leaves the box when it is sent; give it back
            # when no answer came, so nothing the user wrote is lost.
            self.question.setPlainText(self._sent_question)
        if err:
            self._set_state(err, error=True)
        elif stopped:
            self._set_state(tr("已停止，回答不完整。"))
        elif not self._answer.strip():
            self._set_state(tr("模型没有给出回答。"), error=True)
        elif self._last_task == prompts.CHAT:
            self._history = (self._history + [(self._sent_question[:1200], self._answer[:1600])])[-2:]
            self._set_state(tr("自由对话可使用模型自身知识。请核实重要信息。"))
        else:
            self._set_state(tr("回答只根据上面列出的笔记。请自己再核对一遍。"))
        self.not_found.setVisible(self._last_task != prompts.CHAT and prompts.says_not_in_notes(self._answer))
        self._update_buttons()

    # ------------------------------------------------------------ actions
    def copy_answer(self) -> None:
        if not self._answer or self.ctl.busy():
            return
        self._copy_secret(self._answer)
        self._set_state(tr("已复制。剪贴板管理器可能保留副本。"))

    def prepare_mail(self) -> None:
        """Open the draft in the mail program: one stored address goes
        straight there; none or several ask first."""
        if not self._answer.strip() or self.ctl.busy():
            return
        draft = mail.split_draft(self._answer)
        person = self._used[0].person if len(self._used) == 1 else None
        stored = mail.addresses_of(person) if person is not None else []
        to, subject = stored, draft.subject
        if len(stored) != 1:
            if self.prompter is None:
                return
            got = self.prompter.prepare_mail(self.window(), stored, draft.subject,
                                             person.name if person is not None else "")
            if got is None:
                return
            to, subject = got
        body = draft.body
        notes = []
        if not mail.fits(to, subject, body):
            self._copy_secret(body)
            body = ""
            notes.append(tr("正文太长，没有放进邮件，已复制到剪贴板，在邮件程序里粘贴。"))
        if not to:
            notes.append(tr("在邮件程序里填上收件人。"))
        if not subject:
            notes.append(tr("草稿没有主题，在邮件程序里补上。"))
        blanks = mail.placeholders(draft.subject + "\n" + draft.body)
        if blanks:
            notes.append(tr("草稿里还有 {blanks} 要换掉。", blanks=tr("、").join(blanks[:3])))
        self._mail_note = " ".join(notes)
        self._set_state(tr("正在打开邮件程序…"))
        self.mailer.compose(to, subject, body, self._window_id())

    def _window_id(self) -> str:
        if QGuiApplication.platformName() == "xcb":
            return f"x11:{int(self.window().winId()):x}"
        return ""

    def _mail_opened(self, ok: bool, how: str) -> None:
        if ok:
            text = tr("已在邮件程序里打开，检查后在那边发送。")
        else:
            text = tr("没能打开邮件程序：{how}。可以用「复制」手动粘贴。", how=how)
        self._set_state(" ".join(t for t in (text, self._mail_note) if t), error=not ok)

    def _confirm_link(self, url: str) -> bool:
        return self.prompter is not None and self.prompter.confirm_link(self.window(), url)

    def _copy_secret(self, text: str) -> None:
        data = QMimeData()
        data.setText(text)
        data.setData(KLIPPER_HINT, b"secret")
        QGuiApplication.clipboard().setMimeData(data)

    def _log_clicked(self) -> None:
        if len(self._used) == 1 and self._answer and not self.ctl.busy():
            self.record_contact.emit(self._used[0].person.stem,
                                     tr(prompts.CHANNEL_LABELS.get(self._last_channel, "")))
