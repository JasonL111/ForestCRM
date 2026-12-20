"""Contact commands for the native preview, scoped to one unlocked window."""
from datetime import datetime

from gi.repository import Adw, Gtk

from ..i18n import tr, trn
from .accessibility import announce


def dialog_body(dialog, overlay=None):
    view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.set_title_widget(Gtk.Label(label=dialog.get_title(), wrap=True, css_classes=["heading"]))
    view.add_top_bar(header)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                   margin_start=12, margin_end=12, margin_top=12, margin_bottom=12)
    view.set_content(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        propagate_natural_height=True))
    if overlay:
        overlay.set_child(view)
    dialog.set_child(overlay or view)
    return body


def commands():
    return (
        ("new-contact", tr("新建联系人…"), "<Primary><Shift>n"),
        ("trash-contact", tr("移到回收站"), "<Primary>Delete"),
        ("trash", tr("回收站…"), "<Primary>t"),
    )


def trash_commands():
    return (
        (tr("恢复"), "<Primary>r"),
        (tr("永久删除…"), "<Shift>Delete"),
        (tr("清空回收站…"), "<Primary><Shift>Delete"),
    )


class ContactActions:
    def __init__(self, window, app):
        self.window = window
        self.session = window.session
        self.dialog = self.undo = self.entry = None
        # The vault exposes only file names for previously trashed notes.
        # Keep display names for this session without adding any metadata.
        self.names = {}
        self.actions = [
            window._action(app, name, [key], callback)
            for (name, _, key), callback in zip(commands(), (self.new, self.move, self.trash))
        ]
        self.actions.append(window._action(app, "contact-shortcuts", ["<Primary>k"], self.shortcuts))
        self.update()

    def update(self):
        w = self.window
        self.actions[1].set_enabled(bool(w.key and not w.locked and not w.editing
                                         and w.views.get_visible_child_name() == "contacts"
                                         and (not w.split.get_collapsed() or w.split.get_show_content())))

    def populate_menu(self, menu):
        for name, label, _ in commands():
            menu.append(label, "win." + name)
        menu.append(tr("联系人快捷键"), "win.contact-shortcuts")

    def shortcuts(self):
        dialog = Adw.Dialog(title=tr("联系人快捷键"), content_width=420)
        body = dialog_body(dialog)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        body.append(rows)
        for label, key in [(label, key) for _, label, key in commands()] + list(trash_commands()):
            row = Adw.ActionRow(title=label)
            row.add_suffix(Gtk.ShortcutLabel(accelerator=key))
            rows.append(row)
        dialog.present(self.window)

    def notify(self, message):
        self.window._toast(message)
        announce(self.window, message)

    def present(self, dialog):
        if self.dialog:
            self.dialog.clear()
        self.dialog = dialog
        dialog.connect("closed", self.closed)
        dialog.present(self.window)

    def closed(self, dialog):
        dialog.clear()
        if self.dialog is dialog:
            self.dialog = None

    def new(self):
        if self.window.pending:
            self.notify(tr("请先保存或放弃未保存的更改。"))
        elif not self.window.get_visible_dialog():
            self.present(NewContact(self))

    def refresh(self):
        self.window._reload_contacts()
        self.window._refresh_today()
        self.update()

    def move(self):
        w = self.window
        if w.locked or w.editing or not w.key or w.get_visible_dialog() or w.search.has_focus():
            return
        announce(w, tr("正在移到回收站…"))
        try:
            entry = self.session.trash_contact(w.key)
        except Exception:
            self.notify(tr("无法移到回收站。请重新打开联系人后重试。"))
            return
        self.names[entry] = w.identity_name.get_text()
        w._clear_contact()
        w.split.set_show_content(False)
        self.refresh()
        self.dismiss_undo()
        self.entry = entry
        message = tr("已移到回收站。")
        self.undo = Adw.Toast(title=message, button_label=tr("撤销"), timeout=8,
                              priority=Adw.ToastPriority.HIGH)
        self.undo.connect("button-clicked", self.undo_move)
        self.undo.connect("dismissed", self.dismissed)
        w.overlay.add_toast(self.undo)
        announce(w, message)

    def dismissed(self, toast):
        if self.undo is toast:
            self.undo = self.entry = None

    def dismiss_undo(self):
        if self.undo:
            toast = self.undo
            self.dismissed(toast)
            toast.dismiss()

    def undo_move(self, toast):
        if self.window.locked or self.undo is not toast:
            return
        try:
            self.session.remove_entry(self.entry, restore=True)
            self.names.pop(self.entry, None)
        except Exception:
            self.notify(tr("请打开「回收站…」恢复，或检查目录权限。"))
        else:
            self.refresh()
            self.notify(tr("已撤销"))
        self.dismiss_undo()

    def trash(self):
        if not self.window.get_visible_dialog():
            self.present(Trash(self))

    def lock(self):
        self.names.clear()
        for action in self.actions:
            action.set_enabled(False)
        self.dismiss_undo()
        if self.dialog:
            self.dialog.clear()
            self.dialog.force_close()
            self.dialog = None


class NewContact(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title=tr("新建联系人"), content_width=420)
        self.owner = owner
        body = dialog_body(self)
        fields = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        body.append(fields)
        self.name = Adw.EntryRow(title=tr("姓名"))
        self.stem = Adw.EntryRow(title=tr("文件名（可选）"))
        for row in (self.name, self.stem):
            row.set_enable_undo(False)
            row.set_activates_default(True)
            fields.append(row)
        self.error = Gtk.Label(wrap=True, visible=False, css_classes=["error"])
        body.append(self.error)
        self.create = Gtk.Button(label=tr("创建"), sensitive=False, halign=Gtk.Align.CENTER,
                                 css_classes=["suggested-action", "pill"])
        self.create.connect("clicked", self.submit)
        self.name.connect("changed", lambda row: self.create.set_sensitive(bool(row.get_text().strip())))
        body.append(self.create)
        self.set_default_widget(self.create)
        self.set_focus(self.name)

    def clear(self):
        self.name.set_text("")
        self.stem.set_text("")

    def submit(self, _button):
        from ..vault.naming import is_valid_stem

        owner = self.owner
        w = owner.window
        name, stem = self.name.get_text().strip(), self.stem.get_text().strip()
        if not name or w.locked or owner.dialog is not self:
            return
        if stem and not is_valid_stem(stem):
            message = tr("文件名只能用小写字母、数字和连字符，比如 xiao-wang")
        else:
            announce(self, tr("正在创建联系人…"))
            try:
                key = owner.session.create_contact(name, stem)
            except FileExistsError:
                message = tr("这个文件名已经有人用了")
            except Exception:
                message = tr("无法创建联系人。")
            else:
                self.clear()
                self.close()
                w.search.set_text("")
                owner.refresh()
                w._open_today_contact(key)
                if w.key == key:
                    if not w.split.get_collapsed():
                        w.list.get_selected_row().grab_focus()
                    owner.notify(tr("已创建联系人。"))
                return
        self.error.set_label(message)
        self.error.set_visible(True)
        announce(self, message)


class Trash(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title=tr("回收站"), content_width=460, content_height=500)
        self.owner = owner
        self.confirmation = None
        self.entries = []
        self.pending = []
        self.overlay = Adw.ToastOverlay()
        body = dialog_body(self, self.overlay)
        self.status = Adw.StatusPage(icon_name="user-trash-symbolic", css_classes=["compact"])
        body.append(self.status)
        self.rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["boxed-list"])
        body.append(self.rows)
        controller = Gtk.ShortcutController()
        self.add_controller(controller)
        self.buttons = []
        for (label, key), callback in zip(trash_commands(), (self.restore, self.delete, self.empty)):
            button = Gtk.Button(child=Gtk.Label(label=label, wrap=True))
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect("clicked", callback)
            controller.add_shortcut(Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string(key),
                Gtk.CallbackAction.new(lambda *_, b=button: b.get_sensitive() and b.activate())))
            body.append(button)
            self.buttons.append(button)
        self.rows.update_property([Gtk.AccessibleProperty.LABEL], [tr("回收站里的笔记")])
        self.rows.connect("row-selected", self.selection)
        self.reload()

    def selection(self, _list, row):
        for button in self.buttons[:2]:
            button.set_sensitive(row is not None)

    def clear(self):
        self.pending.clear()
        if self.confirmation:
            dialog, self.confirmation = self.confirmation, None
            dialog.set_body("")
            dialog.force_close()
        self.entries.clear()
        self.rows.unselect_all()
        while row := self.rows.get_first_child():
            row.set_title("")
            row.set_subtitle("")
            self.rows.remove(row)

    def reload(self):
        self.clear()
        try:
            self.entries = self.owner.session.trash_entries()
        except Exception:
            title = tr("无法打开回收站")
        else:
            title = tr("回收站是空的。")
        self.status.set_title(title)
        self.status.set_visible(not self.entries)
        self.rows.set_visible(bool(self.entries))
        for button in self.buttons:
            button.set_visible(bool(self.entries))
            button.set_sensitive(bool(self.entries))
        for entry in self.entries:
            stamp = datetime.fromtimestamp(entry.deleted).strftime("%Y-%m-%d %H:%M:%S")
            name = self.owner.names.get(entry)
            subtitle = f"{entry.name} · {stamp}" if name else stamp
            self.rows.append(Adw.ActionRow(title=name or entry.name, subtitle=subtitle, use_markup=False))
        if self.entries:
            self.rows.select_row(self.rows.get_first_child())
        elif self.get_mapped():
            announce(self, title)

    def selected(self):
        row = self.rows.get_selected_row()
        return self.entries[row.get_index()] if row else None

    def restore(self, _button):
        if entry := self.selected():
            self.apply([entry], restore=True)

    def delete(self, _button):
        if entry := self.selected():
            self.confirm([entry], tr("永久删除这条笔记？"),
                         tr("「{name}」会被永久删除，无法恢复。", name=entry.name))

    def empty(self, _button):
        if self.entries:
            self.confirm(self.entries.copy(), tr("清空回收站？"),
                         trn("将永久删除 {n} 位联系人的笔记，无法恢复。", len(self.entries)))

    def confirm(self, entries, heading, body):
        dialog = Adw.AlertDialog(heading=heading, body=body, body_use_markup=False)
        dialog.add_response("cancel", tr("取消"))
        dialog.add_response("delete", tr("删除"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        self.confirmation = dialog
        self.pending = entries

        def response(_, choice):
            if self.confirmation is dialog:
                self.confirmation = None
                confirmed, self.pending = self.pending, []
                if choice == "delete":
                    self.apply(confirmed, restore=False)
            dialog.set_body("")

        dialog.connect("response", response)
        dialog.present(self)

    def apply(self, entries, *, restore):
        owner = self.owner
        if owner.window.locked or owner.dialog is not self:
            return
        announce(self, tr("正在恢复…") if restore else tr("正在永久删除…"))
        try:
            for entry in entries:
                owner.session.remove_entry(entry, restore=restore)
                owner.names.pop(entry, None)
                if owner.entry == entry:
                    owner.dismiss_undo()
        except FileExistsError:
            message = tr("已有同名笔记。请先处理冲突，回收站中的版本仍保留。")
        except Exception:
            message = tr("未恢复") if restore else tr("回收站清理未完成，请检查权限或重新打开库。")
        else:
            message = tr("已恢复联系人。") if restore else tr("已永久删除。")
            if restore:
                owner.refresh()
        self.reload()
        self.overlay.add_toast(Adw.Toast(title=message))
        announce(self, message)
