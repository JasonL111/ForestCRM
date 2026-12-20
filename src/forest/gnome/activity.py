"""Contact activity in the reading pane. Writes use the profile revision guard."""
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from gi.repository import Adw, Gdk, Gtk

from ..i18n import tr
from ..vault.body import EXCHANGE_TYPES, list_exchanges
from .accessibility import announce
from .lifecycle import dialog_body
from .profile_editor import entry, wrap


@dataclass
class Change:
    path: Path
    revision: str
    apply: Callable


def commands():
    return (
        ("log-contact", tr("记一次联系"), "<Primary><Shift>j"),
        ("log-exchange", tr("记一次往来"), "<Primary><Shift>g"),
        ("undo-exchange", tr("撤销删除"), "<Primary><Shift>z"),
    )


def listed():
    return Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])


class Activity(Gtk.Box):
    def __init__(self, window, app):
        super().__init__(homogeneous=True, spacing=8, valign=Gtk.Align.CENTER)
        self.win = window
        self.dialog = self.restore = self.toast = None
        self.actions = [
            window._action(app, name, [key], callback)
            for (name, _, key), callback in zip(commands(), (self.contact, self.exchange, self.undo))
        ]
        self.history = Adw.PreferencesGroup(visible=False)
        self.rows = listed()
        self.history.add(self.rows)
        self.buttons = []
        for name, _, _ in commands()[:2]:
            label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
            button = Gtk.Button(child=label, action_name="win." + name)
            self.append(button)
            self.buttons.append(button)
        self.connect("map", self.update)
        self.connect("unmap", lambda *_: self.expire())

    def update(self, *_):
        active = self.get_mapped() and self.win.can_edit_contact and not self.win.editing and not self.win.pending
        for action in self.actions:
            action.set_enabled(active)
        self.actions[-1].set_enabled(bool(active and self.restore))

    def expire(self):
        toast, self.toast, self.restore = self.toast, None, None
        if toast:
            toast.dismiss()
        self.update()

    def render(self):
        self.expire()
        if self.dialog:
            dialog, self.dialog = self.dialog, None
            dialog.clear()
            dialog.force_close()
        while row := self.rows.get_first_child():
            row.set_title("")
            row.set_subtitle("")
            self.rows.remove(row)
        w = self.win
        self.set_visible(bool(w.key and not w.locked and not w.editing))
        self.history.set_visible(False)
        if not self.get_visible():
            return
        self.history.set_title(tr("往来记录"))
        labels = (tr("记录联系"), tr("记录往来"))
        for button, label, (_, title, shortcut) in zip(self.buttons, labels, commands()):
            button.get_child().set_text(label)
            hint = Gtk.accelerator_get_label(*Gtk.accelerator_parse(shortcut)[1:])
            button.set_tooltip_text(f"{title} ({hint})")
            button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                   [label, f"{title} ({hint})"])
        for index, item in enumerate(list_exchanges(w.saved)):
            kind = tr(item.kind) if item.kind in EXCHANGE_TYPES else item.kind
            details = [item.date, item.amount, item.occasion, item.note]
            row = Adw.ActionRow(title=f"{kind} · {item.item}", use_markup=False,
                                subtitle="\n".join(filter(None, details)), activatable=True)
            row.connect("activated", lambda _, i=index: self.exchange(i))
            menu = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER,
                                  tooltip_text=tr("更多操作"), css_classes=["flat"])
            menu.update_property([Gtk.AccessibleProperty.LABEL], [tr("更多操作")])
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            popover = Gtk.Popover(child=box)
            menu.set_popover(popover)
            for label, callback in [(tr("编辑"), self.exchange), (tr("删除"), self.delete)]:
                button = Gtk.Button(label=label, css_classes=["flat"])
                button.connect("clicked", self.menu_action, popover, callback, index)
                box.append(button)
            row.add_suffix(menu)
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", self.key_pressed, index)
            row.add_controller(keys)
            self.rows.append(row)
        self.history.set_visible(self.rows.get_first_child() is not None)
        self.update()

    def menu_action(self, button, popover, callback, index):
        popover.popdown()
        callback(index)

    def key_pressed(self, controller, key, code, state, index):
        if key == Gdk.KEY_Delete and not state & Gtk.accelerator_get_default_mod_mask():
            self.delete(index)
            return True
        return False

    def contact(self):
        self.open(False)

    def exchange(self, index=None):
        self.open(True, index)

    def open(self, exchange, index=None):
        if self.win.get_visible_dialog() or not self.get_mapped():
            return
        current = list_exchanges(self.win.saved)[index] if index is not None else None
        self.dialog = Form(self, exchange, current)
        self.dialog.present(self.win)

    def save(self, apply):
        w = self.win
        if w.locked or w.editing or not self.get_mapped() or w.pending:
            return False
        try:
            person = w.session._profile_person(w.key)
            if person.body != w.saved or person.read_only_reason:
                return False
            w.session.save_profile(w.key, Change(person.path, person.disk_hash, apply))
        except Exception:
            return False
        w.saved = w.session._profile_person(w.key).body
        w._show_reading()
        if w.contact_views.get_visible_child_name() == "profile":
            w.profile_editor.clear()
            w._contact_view_changed()
        w._refresh_today()
        return True

    def notify(self, message):
        self.win._toast(message)
        announce(self.win, message)

    def delete(self, index):
        if self.win.get_visible_dialog():
            return
        before = self.win.saved
        item = list_exchanges(before)[index]
        if not self.save(lambda p: p.delete_exchange(item)):
            self.notify(tr("无法保存动态，请检查文件是否已更改。"))
            return
        self.restore = before
        self.update()
        toast = Adw.Toast(title=tr("已删除往来"), button_label=tr("撤销"), timeout=8)
        self.toast = toast
        toast.connect("button-clicked", lambda *_: self.undo() if self.toast is toast else None)
        toast.connect("dismissed", lambda *_: self.expire() if self.toast is toast else None)
        self.win.overlay.add_toast(toast)
        announce(self.win, toast.get_title())

    def undo(self):
        if self.restore is None or self.win.get_visible_dialog():
            return
        before = self.restore
        if self.save(lambda p: p.set_body(before)):
            self.notify(tr("已撤销删除"))
        else:
            self.notify(tr("无法保存动态，请检查文件是否已更改。"))


class Form(Adw.Dialog):
    def __init__(self, owner, exchange, current):
        title = tr("编辑往来") if current else tr("记一次往来") if exchange else tr("记一次联系")
        super().__init__(title=title, content_width=440, content_height=510)
        self.owner = owner
        self.current = current
        self.fields = {}
        self.kinds = list(EXCHANGE_TYPES)
        body = dialog_body(self)
        rows = listed()
        body.append(rows)

        def field(key, label, value=""):
            widget = entry(label, getattr(current, key, value))
            widget.set_activates_default(True)
            rows.append(widget)
            self.fields[key] = widget

        field("date", tr("日期"), owner.win.clock().isoformat())
        self.kind = None
        if exchange:
            labels = [tr(kind) for kind in self.kinds]
            if current and current.kind not in self.kinds:
                self.kinds.append(current.kind)
                labels.append(current.kind)
            self.kind = Adw.ComboRow(title=tr("类型"), model=Gtk.StringList.new(labels),
                                     use_subtitle=True, use_markup=False)
            if current:
                self.kind.set_selected(self.kinds.index(current.kind))
            rows.append(self.kind)
            field("item", tr("内容"))
            field("occasion", tr("场合"))
            field("amount", tr("金额"))
        else:
            field("occasion", tr("互动方式"))
        field("note", tr("备注"))
        self.error = wrap("")
        self.error.add_css_class("error")
        self.error.set_visible(False)
        body.append(self.error)
        cancel = Gtk.Button(label=tr("取消"))
        cancel.connect("clicked", lambda *_: self.close())
        body.append(cancel)
        save = Gtk.Button(label=tr("保存"), css_classes=["suggested-action"])
        save.connect("clicked", self.submit)
        body.append(save)
        self.set_default_widget(save)
        self.set_focus(self.fields["date"])
        self.connect("closed", self.closed)

    def closed(self, *_):
        self.clear()
        if self.owner.dialog is self:
            self.owner.dialog = None

    def clear(self):
        self.current = None
        self.kinds.clear()
        if self.kind:
            self.kind.set_model(None)
        for field in self.fields.values():
            field.set_text("")

    def fail(self, message):
        self.error.set_text(message)
        self.error.set_visible(True)
        announce(self, message)

    def submit(self, *_):
        if self.owner.dialog is not self:
            return
        values = {k: field.get_text().strip() for k, field in self.fields.items()}
        try:
            day = date.fromisoformat(values["date"])
            if day.isoformat() != values["date"]:
                raise ValueError
        except ValueError:
            return self.fail(tr("日期要写成 YYYY-MM-DD"))
        if self.kind:
            if not values["item"]:
                return self.fail(tr("请填写内容"))
            kind = self.kinds[self.kind.get_selected()]
            args = day, kind, values["item"], values["occasion"], values["note"], values["amount"]

        def apply(person):
            if self.current:
                person.edit_exchange(self.current, *args)
            elif self.kind:
                person.record_exchange(*args)
            else:
                person.record_contact(day, values["occasion"], values["note"])

        if self.owner.save(apply):
            self.owner.notify(tr("已保存"))
        else:
            self.fail(tr("无法保存动态，请检查文件是否已更改。"))
