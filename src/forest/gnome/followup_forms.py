"""Short, scrollable follow-up forms. Keep portal errors beside the draft."""
import os
from datetime import date

from gi.repository import Adw, Gio, GLib, Gtk

from .. import mail
from ..i18n import tr
from .accessibility import announce
from .email_portal import Compose
from .file_dialog import requires_portal
from .lifecycle import dialog_body
from .navigation import editor_card
from .profile_editor import entry, wrap


class Form(Adw.Dialog):
    def __init__(self, title, action, submit):
        super().__init__(title=title, content_width=440, content_height=460)
        self.submit = submit
        self.request = None
        self.fields = {}
        self.body = dialog_body(self)
        self.rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.body.append(self.rows)
        self.message = wrap("")
        self.message.set_visible(False)
        self.button = Gtk.Button(label=action, css_classes=["suggested-action"])
        self.button.connect("clicked", self.accept)
        self.connect("closed", lambda *_: self.clear())

    def field(self, key, label, value=""):
        widget = entry(label, value)
        widget.set_activates_default(True)
        self.fields[key] = widget
        self.rows.append(widget)
        return widget

    def calendar(self, title, initial=None):
        field = self.field("date", title, initial.isoformat() if initial else "")
        calendar = Gtk.Calendar()
        if initial:
            calendar.select_day(GLib.DateTime.new_local(initial.year, initial.month, initial.day, 12, 0, 0))
        calendar.update_property([Gtk.AccessibleProperty.LABEL], [title])
        popover = Gtk.Popover(child=calendar)
        picker = Gtk.MenuButton(icon_name="x-office-calendar-symbolic", popover=popover,
                                tooltip_text=tr("选日期…"), valign=Gtk.Align.CENTER)
        picker.update_property([Gtk.AccessibleProperty.LABEL], [tr("选日期…")])
        field.add_suffix(picker)

        def select(*_):
            field.set_text(calendar.get_date().format("%Y-%m-%d"))
            popover.popdown()

        calendar.connect("day-selected", select)

    def show_for(self, window):
        self.body.append(self.message)
        cancel = Gtk.Button(label=tr("取消"))
        cancel.connect("clicked", lambda *_: self.close())
        self.add_actions(cancel)
        self.set_default_widget(self.button)
        if self.fields:
            self.set_focus(next(iter(self.fields.values())))
        else:
            self.rows.set_visible(False)
        self.present(window)

    def add_actions(self, cancel):
        self.body.append(cancel)
        self.body.append(self.button)

    def clear(self):
        self.submit = None
        if self.request:
            self.request.close()
            self.request = None
        for field in self.fields.values():
            field.set_text("")
        self.message.set_text("")

    def status(self, text):
        self.message.set_text(text)
        self.message.set_visible(True)
        announce(self, text)

    def accept(self, *_):
        if not self.submit or self.request:
            return
        data = {k: field.get_text().strip() for k, field in self.fields.items()}
        if data.get("date"):
            try:
                day = date.fromisoformat(data["date"])
                if day.isoformat() != data["date"]:
                    raise ValueError
            except ValueError:
                return self.status(tr("日期要写成 YYYY-MM-DD"))
            data["date"] = day
        if self.submit(data) and self.submit:
            self.close()


class MailForm(Form):
    def __init__(self, addresses, notify, draft):
        super().__init__(tr("准备发送"), tr("继续发送…"), self.compose)
        desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
        kde = bool({"KDE", "PLASMA"}.intersection(desktops)) or os.environ.get("KDE_FULL_SESSION") == "true"
        self.use_link = kde and not requires_portal()
        if self.use_link:
            self.button.set_label(tr("用邮件链接…"))
        self.notify = notify
        self.field("to", tr("收件人"), addresses[0] if addresses else "")
        self.field("subject", tr("主题"), draft.subject)
        self.body.append(wrap(tr("邮件正文")))
        self.editor = Gtk.TextView(accepts_tab=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                   top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        self.editor.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                    [tr("邮件正文"), tr("检查并编辑草稿，然后在邮件程序中发送。")])
        self.editor.get_buffer().set_text(draft.body)
        scroll = Gtk.ScrolledWindow(child=self.editor, min_content_height=120,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.body.append(editor_card(scroll))
        if mail.placeholders(draft.subject + "\n" + draft.body):
            self.body.append(wrap(tr("请检查并替换草稿中方括号里的内容。")))
        self.body.append(wrap(tr("在默认邮件应用中核对并发送。Forest 不会自动发送。")))

    def add_actions(self, cancel):
        # Keep both actions outside the scrolled message, including in a bottom sheet.
        bar = Gtk.Box(spacing=8, margin_start=12, margin_end=12, margin_top=8, margin_bottom=12)
        self.button.set_hexpand(True)
        bar.append(cancel)
        bar.append(self.button)
        self.get_child().add_bottom_bar(bar)

    def clear(self):
        old = self.editor.get_buffer()
        old.set_enable_undo(False)
        old.set_text("")
        self.editor.set_buffer(Gtk.TextBuffer())
        super().clear()

    def status(self, text):
        super().status(text)
        if self.button.get_sensitive():
            self.message.set_focusable(True)
            self.message.grab_focus()

    def compose(self, data):
        buffer = self.editor.get_buffer()
        body = buffer.get_text(*buffer.get_bounds(), True)
        addresses, bad = mail.parse_addresses(data["to"])
        if bad:
            return self.status(tr("请检查收件人地址。"))
        subject = " ".join(data["subject"].splitlines())
        if len(subject) > mail.MAX_SUBJECT:
            return self.status(tr("请缩短邮件主题。"))
        if self.use_link and not requires_portal():
            # Explicit native handoff only. Never retry a cancelled portal
            # request automatically or pass an unvalidated URI to the desktop.
            if not mail.fits(addresses, subject, body):
                return self.status(tr("邮件过长，请缩短内容或手动复制到邮件程序。"))
            try:
                app = Gio.AppInfo.get_default_for_uri_scheme("mailto")
                uri = mail.mailto_url(addresses, subject, body)
                self.finished(bool(app and app.launch_uris([uri], None)))
            except GLib.Error:
                self.finished(False)
            return
        self.button.set_sensitive(False)
        self.status(tr("正在打开邮件程序…"))
        self.request = Compose(self.finished)
        self.request.start(addresses, subject, body)

    def finished(self, ok):
        if not self.submit:
            return
        self.request = None
        self.button.set_sensitive(True)
        if ok:
            self.close()
            self.notify(tr("已在邮件程序里打开，检查后在那边发送。"))
        elif not requires_portal() and not self.use_link:
            self.use_link = True
            self.button.set_label(tr("改用邮件链接…"))
            self.status(tr("未能打开邮件程序。可用邮件链接交给默认应用，或手动复制内容。"))
        else:
            self.status(tr("未能打开邮件程序。请手动打开邮件应用，复制上面的收件人、主题和正文。"))
