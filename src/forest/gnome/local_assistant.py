"""Library-backed Assistant. Only explicit, saved references enter a turn."""
from gi.repository import Adw, GLib, Gtk, Pango

from .. import mail, settings
from ..i18n import tr, tr_noop, trn
from ..llm import prompts
from .assistant_preview import AssistantPreview, EMAIL, _LABELS, _PROMPT_TITLES
from .followup_forms import MailForm
from .assistant_session import AssistantSession
from .local_model import LocalTurn, unload


class LocalAssistant(AssistantPreview):
    tasks = (*prompts.TASKS, EMAIL)
    ready_message = tr_noop("在设置的模型页选择模型，按 Ctrl+Enter 生成。")

    def __init__(self, library):
        self.announcement_id = 0
        self.library = library
        self.turn = None
        self.mail_dialog = None
        self.model_owner = object()
        self.manual = Gtk.Button(action_name="win.compose-mail", halign=Gtk.Align.END)
        self.send = Gtk.Button(action_name="win.compose-mail", css_classes=["suggested-action"],
                               halign=Gtk.Align.END, margin_end=16, margin_top=8, margin_bottom=8)
        super().__init__(sample=False)
        self.content.append(self.manual)
        self.result_bar.add_bottom_bar(self.send)
        self.partial = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                 selectable=True, visible=False)
        self.compose.add(self.partial)

    def refresh_contacts(self, contacts):
        if self.locked:
            return
        names = {c.key: c.name for c in contacts}
        if any(names.get(k) != self.contacts.get(k) for k in self.references):
            self.references.clear()
            self._idle_status()
        self.contacts = names
        self._render_references()

    def _reference_subtitle(self):
        return tr("引用已保存的笔记和资料")

    def _reference_count(self, count):
        return trn("已选 {n} 篇笔记", count)

    def _translate_controls(self):
        self.manual.set_label(tr("手动撰写…"))
        self.send.set_label(tr("发送…"))
        for button in (self.manual, self.send):
            button.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                                   [tr("检查并编辑草稿，然后在邮件程序中发送。")])
        self.heading.set_text(tr("本地模型"))
        self.description.set_text(tr("仅使用所选联系人的已保存资料和笔记。建议不会自动发送或写入。"))
        self.mode.set_title(tr("模式"))
        self.references_group.set_title(tr("关于谁"))
        self.picker.set_label(tr("添加…"))
        self.picker.set_tooltip_text(tr("选择引用"))
        self.picker.update_property([Gtk.AccessibleProperty.LABEL], [tr("选择引用")])
        self.question.update_property([Gtk.AccessibleProperty.DESCRIPTION], [tr(self.ready_message)])
        self.stop_button.set_label(tr("停止"))
        self.result.set_description(tr("请核实模型生成的建议。不会自动发送或写入。"))
        self.root_page.set_title(tr("助手"))

    def _translate_prompt(self, task):
        self.manual.set_visible(task == EMAIL and not self.source_id)
        self.try_button.set_label(tr("起草邮件") if task == EMAIL else tr("生成建议"))
        if task == EMAIL:
            self.mode_help.set_text(tr("默认用邮件要点的语言撰写。也可以在要点里指定语言，例如“用法语写”。"))
        elif task == prompts.CHAT:
            self.mode_help.set_text(tr("试着提个普通问题。默认不引用联系人。"))
        else:
            self.mode_help.set_text(tr("请先在「关于谁」中选择要引用的联系人。"))
        self.compose.set_title(tr(_PROMPT_TITLES[task]))
        self.question.update_property([Gtk.AccessibleProperty.LABEL], [tr(_PROMPT_TITLES[task])])

    def _translate_result(self, task):
        self.result_page.set_title(GLib.markup_escape_text(tr(_LABELS[task])))
        self.result.set_description(tr("检查并编辑草稿，然后在邮件程序中发送。") if task == EMAIL
                                    else tr("请核实模型生成的建议。不会自动发送或写入。"))

    def _announce(self, text):
        # Orca coalesces rapid announcements. A fast failure (such as no
        # installed model) must supersede the loading message, not be lost.
        def speak():
            self.announcement_id = 0
            if not self.locked and self.get_mapped():
                super(LocalAssistant, self)._announce(text)
            return GLib.SOURCE_REMOVE

        self.announcement_id = GLib.timeout_add(180, speak)

    def _idle_status(self, message=None):
        if self.announcement_id:
            GLib.source_remove(self.announcement_id)
            self.announcement_id = 0
        super()._idle_status(message)
        self.send.set_visible(False)
        self.manual.set_visible(self.tasks[self.mode.get_selected()] == EMAIL)
        self.turn = None
        if hasattr(self, "partial"):
            self.partial.set_text("")
            self.partial.set_visible(False)

    def _person(self, key):
        person = self.library._active().load(self.library._paths[key])
        if person.stem != key or person.name != self.contacts[key]:
            raise ValueError
        return person

    def compose_mail(self):
        window = self.get_root()
        if (self.locked or not self.get_mapped() or window.get_visible_dialog()
                or self.source_id or self.mail_dialog):
            return
        result = self.pages.get_visible_page() == self.result_page
        if result and self.tasks[self.mode.get_selected()] != EMAIL:
            return
        addresses = []
        if len(self.references) == 1:
            try:
                addresses = mail.addresses_of(self._person(next(iter(self.references))))
            except Exception:
                window._toast(tr("无法读取所选笔记。请重新选择联系人。"))
                return
        draft = mail.split_draft(self.answer.get_text() if result else "")
        dialog = self.mail_dialog = MailForm(addresses, window._toast, draft)
        dialog.connect("closed", self._mail_closed)
        dialog.show_for(window)

    def _mail_closed(self, dialog):
        if self.mail_dialog is dialog:
            self.mail_dialog = None

    def start(self):
        if self.locked or self.source_id:
            return
        task = self.tasks[self.mode.get_selected()]
        buffer = self.question.get_buffer()
        question = buffer.get_text(*buffer.get_bounds(), True)
        if task != prompts.CHAT and not self.references:
            self._idle_status(tr_noop("请先在「关于谁」中选择要引用的联系人。"))
            return
        if task in (prompts.CHAT, prompts.ASK) and not question.strip():
            self._idle_status(tr_noop("先写下问题"))
            return
        if task == EMAIL and not question.strip():
            self._idle_status(tr_noop("请先填写邮件要点。"))
            self.question.grab_focus()
            return
        saved = settings.load()
        notes = []
        try:
            # LibraryAdapter.load changes the editor's active revision. Use the
            # unlocked backend and its existing key map without selecting a row.
            for key in sorted(self.references):
                person = self._person(key)
                notes.append(prompts.Note(f"{person.stem}.md", person.text()))
        except Exception:
            self._idle_status(tr_noop("无法读取所选笔记。请重新选择联系人。"))
            return
        self._begin(tr_noop("正在准备请求…"))
        self.manual.set_visible(False)
        self.turn = LocalTurn(saved, self.model_owner)
        self._session = AssistantSession(self.turn)
        self._session.start(prompts.DRAFT if task == EMAIL else task, question,
                            selected_notes=notes, language=saved.draft_language,
                            channel="email" if task == EMAIL else "wechat")
        self.source_id = GLib.timeout_add(50, self._poll_session, task)

    def _poll_session(self, task):
        phase = self.turn.phase
        if phase == "checking":
            status = tr_noop("正在检查沙箱…")
        elif phase == "loading":
            status = tr_noop("正在加载模型…")
        elif phase == "preparing":
            status = tr_noop("正在准备请求…")
        else:
            status = tr_noop("正在起草邮件…") if task == EMAIL else tr_noop("正在生成建议…")
        if self.status_message != status:
            self.status_message = status
            self.progress.set_text(tr(status))
        events = self._session.drain()
        for event in events:
            if event.kind == "piece":
                self._reply_pieces.append(event.text)
                continue
            self.source_id = 0
            reply = "".join(self._reply_pieces)
            if event.kind != "done" or not reply.strip():
                self._idle_status(self.turn.error)
                return GLib.SOURCE_REMOVE
            self._idle_status(tr_noop("建议已生成。"))
            self._translate_result(task)
            self.answer.set_text(reply)
            self.send.set_visible(task == EMAIL)
            self.pages.push(self.result_page)
            self.footer.set_visible(False)
            self.answer.select_region(0, 0)
            return GLib.SOURCE_REMOVE
        if events:
            self.partial.set_text("".join(self._reply_pieces))
            self.partial.set_visible(True)
        return GLib.SOURCE_CONTINUE

    def stop(self):
        if self.source_id:
            self._idle_status(tr_noop("已停止生成。"))

    def lock(self):
        if not self.locked:
            if self.mail_dialog:
                dialog = self.mail_dialog
                dialog.clear()
                dialog.force_close()
            super().lock()
            unload()
            self.library = None
