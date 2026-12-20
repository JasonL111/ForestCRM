"""Capture draft, local dictation and explicit filing review."""
from threading import Event, Thread

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .. import mic
from ..gui.labels import field_label
from ..i18n import tr, trn, tr_noop
from ..llm.dictation import join
from .accessibility import announce
from .navigation import ResultView, describe_row, editor_card
from .capture_voice import Voice
from .capture_suggestions import mentioned_contacts, suggest


_SAMPLE = tr_noop("问问 Alex 种子交换的事。把工作坊日期发给 Mina。")
_SUGGESTIONS = (
    ("Alex Rivera", tr_noop("跟进种子交换"), tr_noop("问问 Alex 种子交换的事。")),
    ("Mina Park", tr_noop("发送工作坊日期"), tr_noop("把工作坊日期发给 Mina。")),
)


class CapturePreview(ResultView):
    def __init__(self, *, filing=None, transcriber=None, model_turn=None,
                 prepare_voice=None, can_file=lambda: True, filed=lambda: None,
                 recording_factory=mic.Recording):
        super().__init__()
        self.locked = False
        self.filing, self.transcriber = filing, transcriber
        self.can_file, self.filed = can_file, filed
        self.model_turn = model_turn
        self.suggest_stop = None
        self.proposals = ()
        self.reviewed_draft = None
        self.voice_state = ""
        self.prepare_voice = prepare_voice
        self.session_stop = self.prepared = None
        self.timer = self.ready_timeout = None
        self.voice = Voice(GLib.idle_add, self._voice_changed, self._insert_dictation,
                           factory=recording_factory)
        self.connect("unmap", lambda *_: self._cancel_background())
        self.connect("map", lambda *_: self._restore_draft())
        self.was_hidden = False
        self.connect("unmap", lambda *_: setattr(self, "was_hidden", True))
        self.selected = []
        self.rows = []
        self.draft = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, height_request=160,
                                  accepts_tab=False,
                                  top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        self.page_labels = {}
        compose = self._page("compose")
        self.editor_group = editor_group = Adw.PreferencesGroup()
        compose.append(editor_group)
        editor = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    min_content_height=160, max_content_height=260,
                                    propagate_natural_height=True)
        editor.set_child(self.draft)
        self.fill = fill = Gtk.Button(halign=Gtk.Align.START, margin_bottom=8)
        fill.add_css_class("flat")
        fill.connect("clicked", lambda *_: self.load_sample())
        self.draft.get_buffer().connect("changed", lambda buffer:
                                        fill.set_visible(filing is None and not buffer.get_char_count()))
        editor_group.add(fill)
        editor_group.add(editor_card(editor))
        self.review_button = Gtk.Button()
        self.review_button.add_css_class("suggested-action")
        self.review_button.connect("clicked", lambda *_: self.review())
        self.stop_button = Gtk.Button(halign=Gtk.Align.END, visible=False)
        self.stop_button.connect("clicked", lambda *_: self._stop_suggesting())
        self.fill.set_visible(filing is None)
        self.listen_button = Gtk.Button()
        self.listen_button.connect("clicked", lambda *_: self._start_voice())
        self.finish_button = Gtk.Button(halign=Gtk.Align.START)
        self.finish_button.add_css_class("suggested-action")
        self.finish_button.connect("clicked", lambda *_: self.voice.finish())
        self.cancel_button = Gtk.Button(halign=Gtk.Align.START)
        self.cancel_button.connect("clicked", lambda *_: self._cancel_voice())
        actions = Adw.WrapBox(child_spacing=8, line_spacing=8, align=1, margin_top=12)
        for button in (self.listen_button, self.finish_button, self.cancel_button,
                       self.review_button, self.stop_button):
            actions.append(button)
        editor_group.add(actions)
        self.elapsed = Gtk.Label(xalign=0, wrap=True, css_classes=["error"])
        self.recording_bar.add_top_bar(self.elapsed)
        self.hint = hint = Gtk.Label(xalign=0, wrap=True)
        hint.add_css_class("dim-label")
        compose.append(hint)

        self.review_content = self._page("review")
        self.suggestions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.review_content.append(self.suggestions)
        self.selection_summary = Gtk.Label(xalign=0, wrap=True)
        self.selection_summary.add_css_class("dim-label")
        self.review_content.append(self.selection_summary)
        self.commit_button = Gtk.Button(halign=Gtk.Align.END)
        self.commit_button.add_css_class("suggested-action")
        self.commit_button.connect("clicked", lambda *_: self.confirm())
        self.review_content.append(self.commit_button)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.dictation_key_down = False
        keys.connect("key-pressed", self._key_pressed)
        keys.connect("key-released", self._key_released)
        self.add_controller(keys)
        self.retranslate()

    def _page(self, name):
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=640, tightening_threshold=540)
        scroll.set_child(clamp)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                      margin_start=18, margin_end=18, margin_top=24, margin_bottom=24)
        clamp.set_child(box)
        # Larger system text must wrap the heading instead of widening the view.
        heading = Gtk.Label(xalign=0, wrap=True,
                            wrap_mode=Pango.WrapMode.WORD_CHAR)
        heading.add_css_class("title-1")
        heading.set_accessible_role(Gtk.AccessibleRole.HEADING)
        heading.update_property([Gtk.AccessibleProperty.LEVEL], [1])
        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(intro)
        intro.append(heading)
        heading.set_visible(name == "compose")
        description = Gtk.Label(xalign=0, wrap=True)
        description.add_css_class("dim-label")
        intro.append(description)
        self.page_labels[name] = (heading, description)
        if name == "compose":
            self.recording_bar = shell = Adw.ToolbarView()
            self.voice_status = Adw.Banner()
            shell.add_top_bar(self.voice_status)
            shell.set_content(scroll)
            self.root_bar.set_content(shell)
        else:
            self.result_bar.set_content(scroll)
        return box

    def retranslate(self):
        self.draft.update_property(
            [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
            [tr("速记草稿"), tr("按 Ctrl+Enter 查看示例建议。") if self.filing is None
             else tr("草稿仅在本次解锁期间保留。")],
        )
        title, description = self.page_labels["compose"]
        title.set_text(tr("写速记"))
        description.set_text(tr("设计示例。不使用麦克风或模型，不写入资料库。"))
        title, description = self.page_labels["review"]
        title.set_text(tr("查看建议"))
        description.set_text(tr("仅展示固定的虚构示例，无法保存。"))
        self.editor_group.set_title(tr("草稿"))
        self.editor_group.set_description("")
        self.fill.set_label(tr("载入示例草稿"))
        self.review_button.set_label(tr("查看示例"))
        self.hint.set_text(tr("建议均为固定示例，与草稿内容无关。"))
        self.root_page.set_title(tr("速记"))
        self.result_page.set_title(tr("查看建议"))
        self.fill.update_property([Gtk.AccessibleProperty.DESCRIPTION], [tr("输入速记或载入虚构示例。")])
        self.commit_button.set_visible(bool(self.proposals))
        self.commit_button.set_label(tr("确认写入"))
        self.listen_button.set_label(tr("听写"))
        self.finish_button.set_label(tr("完成"))
        self.cancel_button.set_label(tr("取消"))
        self.stop_button.set_label(tr("停止"))
        for button, description in ((self.listen_button, tr("准备、开始或完成听写")),
                                    (self.finish_button, tr("结束听写并保留文字")),
                                    (self.cancel_button, tr("取消本次听写")),
                                    (self.stop_button, tr("按 Esc 停止"))):
            button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
        if self.filing is not None:
            self.page_labels["compose"][1].set_text(tr("草稿仅在本次解锁期间保留。"))
            self.review_button.set_label(tr("整理建议"))
            self.hint.set_text(tr("模型只接收速记和提到的联系人姓名或别名，不发送笔记。")
                               if self.model_turn else tr("整理建议所需的本机模型尚未连接。"))
        if self.proposals:
            self.page_labels["review"][1].set_text(self._review_hint())
        self.review_button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [self.hint.get_text()])
        self.commit_button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [tr("只会写入你选中的项目。")])
        self._translate_suggestions()
        self._voice_changed(self.voice_state, speak=False)

    def _review_hint(self):
        if getattr(self.filing, "needs_review", False):
            return tr("部分引文不明确，请核对原文后重新整理。")
        return tr("只会写入你选中的项目。") if self.proposals else tr("没有可供确认的建议。")

    def _translate_suggestions(self):
        items = (
            (proposal.name, tr("{field}：{value}",
                              field=field_label(proposal.change.key) if proposal.change.key
                              else self._change_title(proposal.change.op),
                              value=proposal.change.value), proposal.change.source)
            for proposal in self.proposals
        )
        for i, (row, check, (name, suggestion, source)) in enumerate(zip(
                self.rows, self.selected, items if self.proposals else _SUGGESTIONS)):
            details = []
            if not self.proposals:
                suggestion, source = tr(suggestion), tr(source)
            else:
                details = self._details(self.proposals[i])
            row.set_title(suggestion)
            details.append(tr("来源：{source}", source=source))
            row.set_subtitle("\n".join(details))
            describe_row(row, "")
            # The activatable row supplies relations to its own labels.
            # The checkbox also needs the person's name and source sentence.
            check.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
            check.reset_relation(Gtk.AccessibleRelation.DESCRIBED_BY)
            check.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                  [tr("选择{suggestion}", suggestion=f"{name} · {suggestion}"), row.get_subtitle()])
        if self.selected:
            self._update_count()

    @staticmethod
    def _details(proposal):
        c = proposal.change
        details = []
        if c.uncertain:
            details.append(tr("说法不确定，按原句记录。勾选前请核对。"))
        repeat = {"once": tr("一次"), "weekly": tr("每周"),
                  "monthly": tr("每月"), "yearly": tr("每年")}
        for label, value in ((tr("原有内容"), c.old(proposal.person)),
                             (tr("日期"), c.day), (tr("类型"), tr(c.kind) if c.kind else ""),
                             (tr("重复频率"), repeat.get(c.repeat)),
                             (tr("场合"), c.occasion), (tr("金额"), c.amount), (tr("备注"), c.note)):
            if value:
                details.append(tr("{field}：{value}", field=label, value=value))
        return details

    @staticmethod
    def _change_title(op):
        return {
            "impression": tr("人物印象"), "interests": tr("近期关注"),
            "help": tr("我能提供的帮助"), "expertise": tr("专长与资源"),
            "introduction": tr("引荐"), "interaction": tr("记一次互动"),
            "exchange": tr("礼尚往来"), "mine": tr("我答应对方的"), "theirs": tr("对方答应我的"),
            "complete": tr("标记为完成"), "important": tr("重要日期"),
        }.get(op, tr("资料"))

    def load_sample(self):
        if not self.locked and not self.draft.get_buffer().get_char_count():
            self.draft.get_buffer().set_text(tr(_SAMPLE))
            self.draft.grab_focus()

    def _clear_suggestions(self):
        for row, check in zip(self.rows, self.selected):
            row.set_title("")
            row.set_subtitle("")
            row.reset_property(Gtk.AccessibleProperty.DESCRIPTION)
            check.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], ["", ""])
            row.person_heading.set_text("")
        self.rows.clear()
        self.proposals = ()
        self.reviewed_draft = None
        self.commit_button.set_visible(False)
        if self.filing:
            self.filing.clear()
        self.selected.clear()
        while child := self.suggestions.get_first_child():
            self.suggestions.remove(child)
        self.selection_summary.set_text("")

    def review(self):
        if self.locked or self.pages.get_visible_page_tag() != "compose":
            return
        if self.filing is not None:
            self._start_suggesting()
            return
        self._clear_suggestions()
        self._show_review(_SUGGESTIONS)

    def _start_suggesting(self):
        if self.voice.busy or self.session_stop or self.suggest_stop is not None:
            return
        if self.model_turn is None:
            self._report(tr("整理建议所需的本机模型尚未连接。"))
            return
        draft = self._text()
        if not draft.strip():
            self._report(tr("请先输入速记。"))
            return
        if len(draft) > 2000:
            self._report(tr("超过 2000 字，请缩短后再整理。"))
            return
        try:
            matches = list(mentioned_contacts(draft, self.filing.snapshots()))
            if not matches:
                self._report(tr("原文未找到已存在的联系人。"))
                return
            turn = self.model_turn()
        except Exception:
            self._report(tr("有资料无法读取，请检查资料库。"))
            return
        revisions = {stem: revision for stem, revision, _ in matches}
        token = self.suggest_stop = Event()
        self.stop_button.set_visible(True)
        if self.review_button.is_focus():
            self.stop_button.grab_focus()
        self.review_button.set_sensitive(False)
        self.listen_button.set_sensitive(False)
        self.draft.set_editable(False)
        self.hint.set_text(tr("正在检查沙箱、加载模型并生成建议…"))
        announce(self.get_root() or self, self.hint.get_text())

        def work():
            items, error = suggest(turn, draft, matches, token.is_set)
            if not token.is_set():
                GLib.idle_add(self._suggested, token, draft, revisions, items, error)

        Thread(target=work, daemon=True).start()

    def _suggested(self, token, draft, revisions, items, error):
        if token is not self.suggest_stop or self.locked:
            return
        self._stop_suggesting(speak=False)
        if draft != self._text():
            self._report(tr("草稿已更改，请重新整理。"))
        elif error:
            self._report(tr(error))
        else:
            try:
                self.offer(draft, items, revisions)
            except Exception:
                self._report(tr("有资料无法读取，请检查资料库。"))

    def _stop_suggesting(self, *, speak=True):
        if self.suggest_stop is None:
            return
        self.suggest_stop.set()
        self.suggest_stop = None
        restore_review = self.stop_button.is_focus()
        self.stop_button.set_visible(False)
        self._voice_changed(self.voice_state, speak=False)
        if restore_review and not self.locked:
            self.review_button.grab_focus()
        if speak and not self.locked:
            self._report(tr("已停止生成。"))

    def _cancel_background(self):
        if self.suggest_stop:
            self._stop_suggesting(speak=False)
            self.hint.set_text(tr("已停止生成。"))
        self._cancel_voice(speak=False)

    def offer(self, draft, raw_items, revisions=None):
        """Receive trusted transport output only while the same draft is open."""
        if (not self.filing or self.locked or self.voice.busy or self.session_stop
                or not draft.strip() or draft != self._text()):
            return
        self._clear_suggestions()
        self.proposals = (self.filing.prepare(draft, raw_items) if revisions is None
                          else self.filing.prepare(draft, raw_items, revisions))
        if not self.proposals:
            self.hint.set_text(self._review_hint())
            announce(self.get_root() or self, self.hint.get_text())
            return
        self.reviewed_draft = draft
        self.page_labels["review"][1].set_text(self._review_hint())
        self.commit_button.set_visible(True)
        self._show_review((proposal.name, "", "") for proposal in self.proposals)

    def _show_review(self, items):
        for person, _, _ in items:
            group = Adw.PreferencesGroup()
            heading = Gtk.Label(label=person, xalign=0, wrap=True,
                                wrap_mode=Pango.WrapMode.WORD_CHAR)
            heading.add_css_class("heading")
            section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            section.append(heading)
            section.append(group)
            row = Adw.ActionRow(use_markup=False)
            row.person_heading = heading
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            check.connect("toggled", lambda *_: self._update_count())
            self.rows.append(row)
            self.selected.append(check)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            group.add(row)
            self.suggestions.append(section)
        self._translate_suggestions()
        self.pages.push(self.result_page)
        self.selected[0].grab_focus()
        announce(self.get_root() or self, self.selection_summary.get_text())

    def _update_count(self):
        count = sum(check.get_active() for check in self.selected)
        self.selection_summary.set_text(
            trn("已选 {n} 项", count) if self.proposals
            else tr("已选 {count} 项 · 仅供预览", count=count))
        self.commit_button.set_sensitive(bool(count and self.proposals))

    def confirm(self):
        if (self.locked or self.pages.get_visible_page_tag() != "result" or not self.proposals
                or self.reviewed_draft != self._text()):
            return
        chosen = tuple(row for row, check in zip(self.proposals, self.selected) if check.get_active())
        if not chosen:
            return
        if not self.can_file():
            self._report(tr("请先保存或放弃未保存的更改。"))
            return
        try:
            self.filing.commit(chosen)
        except Exception:
            self.back()
            self._report(tr("归档失败，请检查资料库并重新整理。"))
            return
        all_filed = len(chosen) == len(self.proposals)
        self.back()
        if all_filed:
            self.draft.get_buffer().set_text("")
        self.filed()
        self._report(tr("归档成功"))

    def _report(self, text):
        self.hint.set_text(text)
        root = self.get_root()
        if root is not None and hasattr(root, "_toast"):
            root._toast(text)
        announce(self.get_root() or self, text)

    def _text(self):
        buf = self.draft.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)

    def _restore_draft(self):
        if (self.was_hidden and not self.locked and self.filing and self._text()
                and self.pages.get_visible_page_tag() == "compose"):
            self.hint.set_text(tr("已恢复本次解锁期间未完成的速记。"))
            announce(self.get_root() or self, self.hint.get_text())

    def _start_voice(self):
        if (self.locked or self.suggest_stop or self.voice.busy or self.voice.running
                or self.pages.get_visible_page_tag() != "compose"):
            return
        if self.prepared and not self.session_stop.is_set():
            # Loading can take minutes. Require a fresh gesture before recording.
            provider, self.prepared = self.prepared, None
            GLib.source_remove(self.ready_timeout)
            self.ready_timeout = None
            self.voice.start(provider)
        elif self.session_stop:
            return
        elif self.prepare_voice:
            token = self.session_stop = Event()
            self._voice_changed("loading")

            def work():
                try:
                    self.prepare_voice(token, lambda provider:
                                       GLib.idle_add(self._ready, token, provider))
                except Exception:
                    pass  # Never display a model path or server log.
                finally:
                    if not token.is_set():
                        token.set()
                        GLib.idle_add(self._unavailable, token)

            Thread(target=work, daemon=True).start()
        else:
            provider = self.transcriber() if self.transcriber else None
            if provider is None:
                self._voice_changed("no_model")
            else:
                self.voice.start(provider)

    def _ready(self, token, provider):
        if token is self.session_stop and not token.is_set() and not self.locked:
            self.prepared = provider
            self.ready_timeout = GLib.timeout_add_seconds(60, self._expire, token)
            self._voice_changed("ready")

    def _expire(self, token):
        if token is self.session_stop:
            self.ready_timeout = None
            self._cancel_voice()
        return GLib.SOURCE_REMOVE

    def _unavailable(self, token):
        if token is self.session_stop:
            self._cancel_voice(speak=False)
            self._voice_changed("no_model")

    def _release_session(self):
        if self.session_stop:
            self.session_stop.set()
            self.session_stop = self.prepared = None
        if self.ready_timeout:
            GLib.source_remove(self.ready_timeout)
            self.ready_timeout = None

    def _cancel_voice(self, *, speak=True):
        if self.voice.busy or self.session_stop:
            self._release_session()
            self.voice.cancel()
            self._voice_changed("cancelled", speak=speak)

    def _tick(self):
        seconds = int(self.voice.recording.seconds)
        self.elapsed.set_text(tr("● 正在听写 {time}", time=f"{seconds // 60}:{seconds % 60:02d}"))
        return GLib.SOURCE_CONTINUE

    def _insert_dictation(self, text):
        if not self.locked:
            buf = self.draft.get_buffer()
            at = buf.get_iter_at_mark(buf.get_insert()).get_offset()
            previous = self._text()[at - 1 : at]
            if previous and not previous.isspace():
                text = join([previous, text])[1:]
            buf.begin_user_action()
            buf.insert_at_cursor(text)
            buf.end_user_action()

    def _voice_changed(self, state, *, speak=True):
        if self.locked:
            state = ""
        elif self.voice.draining:
            state = "ending"
        # Only replace focus if its own button is going away. In particular,
        # never move focus from Cancel to Dictate when loading finishes.
        focused = next((b for b in (self.listen_button, self.finish_button, self.cancel_button)
                        if b.is_focus()), None)
        self.voice_state = state
        if state not in ("loading", "ready") and not self.voice.busy:
            self._release_session()
        busy = self.voice.busy or self.session_stop is not None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        self.elapsed.set_visible(state == "listening")
        if state == "listening":
            self._tick()
            self.timer = GLib.timeout_add(500, self._tick)
        else:
            self.elapsed.set_text("")
        self.draft.set_editable(not busy and not self.locked and self.suggest_stop is None)
        self.review_button.set_sensitive(not busy and not self.locked and self.suggest_stop is None
                                         and (self.filing is None or self.model_turn is not None))
        available = self.transcriber is not None or self.prepare_voice is not None
        self.listen_button.set_visible(self.filing is not None and (not busy or state == "ready"))
        self.listen_button.set_label(tr("准备听写") if self.prepare_voice and state != "ready" else tr("听写"))
        self.listen_button.set_sensitive(available and not self.locked and not self.voice.draining
                                         and self.suggest_stop is None)
        if not available and self.filing is not None and not state and not self.locked:
            state = "no_model"
        self.finish_button.set_visible(state == "listening")
        self.cancel_button.set_visible(busy)
        if focused and not focused.get_visible() and not self.locked and self.get_mapped():
            if state == "listening":
                self.finish_button.grab_focus()
            elif busy:
                self.cancel_button.grab_focus()
            else:
                self.listen_button.grab_focus()
        message = {
            "loading": tr("正在加载模型和语音组件…"),
            "ready": tr("模型已就绪。按“听写”开启麦克风。"),
            "listening": tr("正在录音。麦克风已开启。"),
            "ending": tr("正在关闭麦克风…"),
            "transcribing": tr("正在转写…"),
            "no_model": (tr("本机模型或语音组件不可用，麦克风未开启。") if self.prepare_voice
                         else tr("听写所需的本机模型尚未连接。未打开麦克风。")),
            "mic_error": tr("麦克风不可用。请检查系统的声音设置。"),
            "no_audio": tr("没有录到声音。"),
            "failed": tr("转写失败"),
            "no_text": tr("没有听出文字。"),
            "inserted": tr("听写的内容已放进速记。检查一下再整理。"),
            "cancelled": tr("已取消听写。"),
        }.get(state, "")
        # A cancelled session has no ongoing status. Keep the audio
        # announcement without leaving a banner or displacing the draft.
        if state == "cancelled":
            self.voice_state = ""
            self.voice_status.set_revealed(False)
            self.voice_status.set_title("")
        else:
            self.voice_status.set_title(message)
            self.voice_status.set_revealed(bool(message))
        if speak and message and not self.locked:
            announce(self.get_root() or self, message)

    def _key_released(self, _controller, key, _code, _modifiers):
        if key in (Gdk.KEY_d, Gdk.KEY_D):
            self.dictation_key_down = False

    def _key_pressed(self, _controller, key, _code, _modifiers):
        page = self.pages.get_visible_page_tag()
        if key == Gdk.KEY_Escape and self.suggest_stop is not None:
            self._stop_suggesting()
            return True
        if key == Gdk.KEY_Escape and (self.voice.busy or self.session_stop):
            self._cancel_voice()
            return True
        if key == Gdk.KEY_Escape and page == "result":
            self.back()
            return True
        mods = _modifiers & Gtk.accelerator_get_default_mod_mask()
        if self.locked or mods != Gdk.ModifierType.CONTROL_MASK:
            return False
        if page == "compose" and key in (Gdk.KEY_d, Gdk.KEY_D) and self.filing:
            # An auto-repeating key must never turn preparation into consent.
            if self.dictation_key_down:
                return True
            self.dictation_key_down = True
            if self.voice.busy:
                self.voice.finish()
            else:
                self._start_voice()
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if page == "compose":
                self.review()
            elif page == "result":
                self.confirm()
            return True
        return False

    def back(self):
        if not self.locked:
            self.pages.pop()

    def return_to_draft(self):
        self._clear_suggestions()
        self.review_button.grab_focus()

    def lock(self):
        self.locked = True
        self._cancel_background()
        self.voice_state = ""
        self.hint.set_text("")
        self.voice_status.set_title("")
        self.voice_status.set_revealed(False)
        old_buffer = self.draft.get_buffer()
        old_buffer.set_enable_undo(False)
        old_buffer.set_text("")
        self.draft.set_buffer(Gtk.TextBuffer())
        self._clear_suggestions()
        self.pages.set_visible(False)
