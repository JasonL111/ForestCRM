"""Shared Assistant widgets and the isolated, fictional demo transport."""
from collections import Counter

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from ..i18n import tr, tr_noop, trn
from ..llm import prompts
from .accessibility import announce
from .navigation import ResultView, describe_row, editor_card
from .assistant_session import AssistantSession


EMAIL = "email"
_LABELS = {
    EMAIL: tr_noop("写邮件"),
    prompts.CHAT: tr_noop("自由对话"), prompts.ASK: tr_noop("人物问答"),
    prompts.DRAFT: tr_noop("草拟消息"), prompts.TOPICS: tr_noop("会面准备"),
}
_MODE_HELP = {
    prompts.CHAT: tr_noop("试着提个普通问题。默认不引用联系人。"),
    prompts.ASK: tr_noop("请先选择一位示例联系人。"),
    prompts.DRAFT: tr_noop("说说你想草拟什么消息。"),
    prompts.TOPICS: tr_noop("说说你想为会面做哪些准备。"),
}
_PROMPT_TITLES = {
    EMAIL: tr_noop("邮件要点"),
    prompts.CHAT: tr_noop("你的问题"), prompts.ASK: tr_noop("关于联系人的问题"),
    prompts.DRAFT: tr_noop("消息要点"), prompts.TOPICS: tr_noop("会面详情"),
}
_RESULT_TITLES = {
    prompts.CHAT: tr_noop("示例回复"), prompts.ASK: tr_noop("示例回答"),
    prompts.DRAFT: tr_noop("示例消息"), prompts.TOPICS: tr_noop("示例谈话要点"),
}
_SAMPLE_REPLIES = {
    prompts.CHAT: tr_noop("先提出一个明确的问题，再确认下一步。"),
    prompts.ASK: tr_noop("这位示例联系人正在筹备工作坊。"),
    prompts.DRAFT: tr_noop("你好，下周有空聊聊吗？"),
    prompts.TOPICS: tr_noop("问问工作坊进展如何，再商量后续安排。"),
}
_SAMPLE_CONTACTS = ("Alex Rivera", "Mina Park", "Renée Dubois")


def _sample_transport(task):
    def sample(_messages, *, should_stop, **_options):
        if not should_stop():
            yield _SAMPLE_REPLIES[task]
    return sample


class AssistantPreview(ResultView):
    ready_message = tr_noop("可以开始模拟")

    def __init__(self, *, sample=True):
        super().__init__()
        self.sample = sample
        toolbar = self.root_bar
        self.contacts = {name: name for name in _SAMPLE_CONTACTS} if sample else {}
        self.references = set()
        self.source_id = 0
        self._session = None
        self._reply_pieces = []
        self.locked = False
        clamp = Adw.Clamp(maximum_size=640, tightening_threshold=540)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20,
                               margin_top=24, margin_bottom=24, margin_start=18, margin_end=18)
        clamp.set_child(self.content)

        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.heading = Gtk.Label(xalign=0, wrap=True, css_classes=["title-1"],
                                 accessible_role=Gtk.AccessibleRole.HEADING)
        self.heading.update_property([Gtk.AccessibleProperty.LEVEL], [1])
        self.description = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        intro.append(self.heading)
        intro.append(self.description)
        self.content.append(intro)
        self.controls = controls = Adw.PreferencesGroup()
        self.mode = Adw.ComboRow(model=self._mode_labels(), selected=prompts.TASKS.index(prompts.CHAT))
        self.mode_handler = self.mode.connect("notify::selected", self._mode_changed)
        controls.add(self.mode)
        self.mode_help = Gtk.Label(xalign=0, wrap=True, margin_top=4)
        self.mode_help.add_css_class("dim-label")
        self.content.append(controls)
        controls.add(self.mode_help)

        self.references_group = Adw.PreferencesGroup()
        self.picker = Gtk.MenuButton(valign=Gtk.Align.CENTER)
        popover = Gtk.Popover()
        self.options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                               margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
        scroll_options = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                             propagate_natural_height=True, max_content_height=180,
                                             width_request=240, child=self.options)
        popover.set_child(scroll_options)
        self.picker.set_popover(popover)
        self.references_group.set_header_suffix(self.picker)
        self.reference_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.reference_list.add_css_class("boxed-list")
        self.references_group.add(self.reference_list)

        self.compose = Adw.PreferencesGroup()
        self.content.append(self.compose)
        self.content.append(self.references_group)
        self.question = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, height_request=88,
                                     accepts_tab=False,
                                     top_margin=10, bottom_margin=10,
                                     left_margin=12, right_margin=12)
        editor = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    min_content_height=88, max_content_height=200,
                                    propagate_natural_height=True)
        editor.set_child(self.question)
        self.compose.add(editor_card(editor))
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key_pressed)
        self.question.add_controller(keys)
        escape = Gtk.EventControllerKey()
        escape.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        escape.connect("key-pressed", self._escape_pressed)
        self.add_controller(escape)

        self.try_button = Gtk.Button(halign=Gtk.Align.END)
        self.try_button.add_css_class("suggested-action")
        self.try_button.connect("clicked", lambda *_: self.start())
        self.stop_button = Gtk.Button(halign=Gtk.Align.END, valign=Gtk.Align.CENTER, visible=False)
        self.stop_button.connect("clicked", lambda *_: self.stop())
        actions = Gtk.Box(spacing=8)
        actions.append(self.try_button)
        actions.append(self.stop_button)
        actions.set_margin_top(8)
        actions.set_margin_bottom(8)
        actions.set_margin_start(16)
        actions.set_margin_end(16)
        self.footer = Adw.Clamp(maximum_size=640, tightening_threshold=540)
        self.footer.set_child(actions)
        toolbar.add_bottom_bar(self.footer)

        self.status = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.status.add_css_class("dim-label")
        self.answer = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                selectable=True)
        self.spinner = Adw.Spinner(halign=Gtk.Align.START, width_request=20, height_request=20)
        # Keep progress next to Stop even when the question scrolls offscreen.
        self.progress = Gtk.Label(xalign=0, wrap=True, hexpand=True, css_classes=["dim-label"])
        self.spinner.set_valign(Gtk.Align.CENTER)
        actions.prepend(self.progress)
        actions.prepend(self.spinner)
        self.compose.add(self.status)
        reply_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        reply_clamp = Adw.Clamp(maximum_size=640, tightening_threshold=540)
        reply_scroll.set_child(reply_clamp)
        reply = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                        margin_top=24, margin_bottom=24, margin_start=16, margin_end=16)
        reply_clamp.set_child(reply)
        self.result_bar.set_content(reply_scroll)
        self.result = Adw.PreferencesGroup()
        reply_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        reply_card.add_css_class("card")
        self.answer.set_margin_top(12)
        self.answer.set_margin_bottom(12)
        self.answer.set_margin_start(12)
        self.answer.set_margin_end(12)
        reply_card.append(self.answer)
        self.result.add(reply_card)
        reply.append(self.result)
        self._translate_controls()
        self._mode_changed()

    tasks = prompts.TASKS

    def _mode_labels(self):
        return Gtk.StringList.new([tr(_LABELS[t]) for t in self.tasks])

    def _translate_controls(self):
        self.heading.set_text(tr("助手示例"))
        self.description.set_text(tr("仅展示固定示例，不使用模型或真实联系人。"))
        self.mode.set_title(tr("模式"))
        self.references_group.set_title(tr("示例引用"))
        self.picker.set_label(tr("添加…"))
        self.picker.set_tooltip_text(tr("只能添加虚构联系人。"))
        self.picker.update_property([Gtk.AccessibleProperty.LABEL], [tr("添加示例引用…")])
        self.compose.set_description(tr("草稿仅保留在本次预览中。"))
        self.question.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                                      [tr("按 Ctrl+Enter 运行模拟。")])
        self.try_button.set_label(tr("运行模拟"))
        self.stop_button.set_label(tr("停止"))
        self.result.set_description(tr("这是固定示例，并非模型生成的回复。"))
        self.root_page.set_title(tr("助手"))

    def retranslate(self):
        self._translate_controls()
        index = self.mode.get_selected()
        # Replacing the model normally clears references and cancels the session.
        with self.mode.handler_block(self.mode_handler):
            self.mode.set_model(self._mode_labels())
            self.mode.set_selected(index)
        task = self.tasks[index]
        self._translate_prompt(task)
        self._render_references()
        self.status.set_text(tr(self.status_message))
        if self.source_id:
            self.progress.set_text(tr(self.status_message))
        self._describe_controls()
        self._translate_result(task)

    def _describe_controls(self):
        self.stop_button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [tr("按 Esc 停止")])
        describe_row(self.mode, self.mode_help.get_text())
        self.try_button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [self.mode_help.get_text()])

    def _translate_result(self, task):
        if self.pages.get_visible_page_tag() == "result":
            self.result_page.set_title(tr(_RESULT_TITLES[task]))
            self.answer.set_text(tr(_SAMPLE_REPLIES[task]))

    def _key_pressed(self, _controller, key, _code, modifiers):
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and modifiers & Gdk.ModifierType.CONTROL_MASK:
            self.start()
            return True
        if (key == Gdk.KEY_at and modifiers & Gdk.ModifierType.CONTROL_MASK
                and self.picker.get_sensitive()):
            self.picker.popup()
            return True
        return False

    def _escape_pressed(self, _controller, key, _code, _modifiers):
        if key != Gdk.KEY_Escape:
            return False
        if self.source_id:
            self.stop()
            return True
        if self.pages.get_visible_page_tag() == "result":
            self.pages.pop()
            return True
        return False

    def return_to_draft(self):
        self._idle_status()
        if self.question.get_mapped():
            self.question.grab_focus()

    def _render_references(self):
        while child := self.reference_list.get_first_child():
            self.reference_list.remove(child)
        while child := self.options.get_first_child():
            self.options.remove(child)
        counts = Counter(self.contacts.values())
        for key, name in self.contacts.items():
            if counts[name] > 1:
                name = f"{name} · {key}"
            if key in self.references:
                row = Adw.ActionRow(use_markup=False)
                row.set_title(name)
                row.set_subtitle(self._reference_subtitle())
                describe_row(row, "")
                remove = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text=tr("移除 {name}", name=name))
                remove.add_css_class("flat")
                remove.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                       [tr("移除 {name}", name=name), tr("从本次提问中移除引用")])
                remove.connect("clicked", lambda _, n=key: self.change_reference(n, False))
                row.add_suffix(remove)
                self.reference_list.append(row)
            else:
                label = Gtk.Label(label=name, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                  max_width_chars=20)
                option = Gtk.Button(child=label, css_classes=["flat"])
                option.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                       [name, tr("添加到本次提问的引用")])
                option.connect("clicked", lambda _, n=key: self.change_reference(n, True))
                self.options.append(option)
        count = len(self.references)
        title = self._reference_count(count)
        self.references_group.set_description(title if count else tr("尚未添加"))
        self.picker.update_property([Gtk.AccessibleProperty.DESCRIPTION], [self.picker.get_tooltip_text()])
        self.reference_list.set_visible(bool(self.references))
        self.picker.set_sensitive(not self.locked and len(self.references) < len(self.contacts))

    def _reference_subtitle(self):
        return tr("虚构联系人")

    def _reference_count(self, count):
        return trn("{n} 条示例引用", count)

    def change_reference(self, name, enabled):
        if self.locked or name not in self.contacts:
            return
        self.picker.popdown()
        if enabled:
            self.references.add(name)
        else:
            self.references.discard(name)
        self._render_references()
        self._idle_status()
        self.question.grab_focus()

    def _mode_changed(self, *_args):
        self.references.clear()
        task = self.tasks[self.mode.get_selected()]
        self._translate_prompt(task)
        # Most modes foreground the prompt. People Q&A puts its required
        # reference first, before the prompt can leave the narrow viewport.
        if task == prompts.ASK:
            self.content.reorder_child_after(self.compose, self.references_group)
        else:
            self.content.reorder_child_after(self.references_group, self.compose)
        self._render_references()
        self._idle_status()

    def _translate_prompt(self, task):
        self.mode_help.set_text(tr(_MODE_HELP[task]))
        self.compose.set_title(tr(_PROMPT_TITLES[task]))
        self.question.update_property([Gtk.AccessibleProperty.LABEL], [tr(_PROMPT_TITLES[task])])

    def _idle_status(self, message=None):
        if self.source_id:
            GLib.source_remove(self.source_id)
            self.source_id = 0
        if self._session is not None:
            self._session.lock()
            self._session = None
        self._reply_pieces.clear()
        self.spinner.set_visible(False)
        self.progress.set_text("")
        self.stop_button.set_visible(False)
        self.try_button.set_visible(True)
        task = self.tasks[self.mode.get_selected()]
        required = task == prompts.ASK if self.sample else task != prompts.CHAT
        missing = required and not self.references
        self.try_button.set_sensitive(not self.locked and not missing)
        self._describe_controls()
        self.status.set_visible(bool(message) or (not self.sample and not missing))
        self.status_message = message or self.ready_message
        self.status.set_text(tr(self.status_message))
        if message and not self.locked:
            self._announce(tr(message))
        self.answer.set_text("")
        if self.pages.get_visible_page() == self.result_page:
            self.pages.pop()
        self.footer.set_visible(True)

    def _announce(self, text):
        announce(self, text)

    def start(self):
        if self.locked or self.source_id:
            return
        task = self.tasks[self.mode.get_selected()]
        if task == prompts.ASK and not self.references:
            return
        self._begin(tr_noop("正在模拟对话…"))
        # This preview never sends the typed draft or opens contact files.
        # The selected names are from a fixed fictional list.
        notes = [prompts.Note(f"sample-{i}.md", f"Fictional example contact: {name}.")
                 for i, name in enumerate(_SAMPLE_CONTACTS) if name in self.references]
        self._session = AssistantSession(_sample_transport(task))
        self._session.start(task, "Run the fixed example.", selected_notes=notes)
        self.source_id = GLib.timeout_add(650, self._poll_session, task)

    def _begin(self, message):
        self._idle_status(message)
        self.status.set_visible(False)
        self.progress.set_text(tr(message))
        self.spinner.set_visible(True)
        self.stop_button.set_visible(True)
        self.try_button.set_visible(False)
        if self.stop_button.get_mapped():
            self.stop_button.grab_focus()

    def _poll_session(self, task):
        for event in self._session.drain():
            if event.kind == "piece":
                self._reply_pieces.append(event.text)
            elif event.kind == "done":
                return self._finish(task, "".join(self._reply_pieces))
            else:
                self.source_id = 0
                self._idle_status(tr_noop("模拟已停止") if event.kind == "stopped"
                                  else tr_noop("示例不可用，请重试。"))
                return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _finish(self, task, answer):
        self.source_id = 0
        self._idle_status(tr_noop("模拟已完成"))
        self.result_page.set_title(tr(_RESULT_TITLES[task]))
        self.answer.set_text(tr(answer))
        self.pages.push(self.result_page)
        self.footer.set_visible(False)
        self.answer.grab_focus()
        self.answer.select_region(0, 0)
        return GLib.SOURCE_REMOVE

    def stop(self):
        if self.source_id:
            self._idle_status(tr_noop("模拟已停止"))
            if self.question.get_mapped():
                self.question.grab_focus()

    def lock(self):
        self.locked = True
        self.picker.popdown()
        self.contacts.clear()
        self.references.clear()
        old_buffer = self.question.get_buffer()
        old_buffer.set_enable_undo(False)
        old_buffer.set_text("")
        self.question.set_buffer(Gtk.TextBuffer())
        self.mode.set_selected(prompts.TASKS.index(prompts.CHAT))
        self._idle_status(tr_noop("资料库已锁定，预览已清空。"))
        self._render_references()
        self.content.set_sensitive(False)
