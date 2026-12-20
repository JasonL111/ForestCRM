"""Follow-up actions shared by the contact reader and Today."""
from datetime import timedelta
from functools import partial

from gi.repository import Adw, Gdk, Gtk

from .. import today
from ..i18n import tr
from ..vault import body
from .accessibility import announce
from .activity import Change, listed
from .followup_forms import Form
from .profile_editor import wrap


def commands():
    return (
        ("add-task", tr("记一条待办"), "<Primary><Shift>a"),
        ("postpone-contact", tr("推迟提醒"), "<Primary><Shift>r"),
        ("undo-task", tr("撤销删除"), "<Primary><Alt>z"),
    )


def target(person):
    return person.stem, person.disk_hash


class FollowUps(Gtk.Box):
    def __init__(self, window, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, margin_bottom=18)
        self.win = window
        self.dialog = self.toast = self.restore = None
        self.actions = [
            window._action(app, name, [key], callback)
            for (name, _, key), callback in zip(commands(), (self.add, self.remind, self.undo))
        ]
        self.rows = listed()
        self.section = Adw.PreferencesGroup()
        self.section.add(self.rows)
        self.append(self.section)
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

    def notify(self, text):
        self.win._toast(text)
        announce(self.win, text)

    def selected(self):
        return self.win.session._profile_person(self.win.key)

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
        if not self.get_visible():
            return
        self.section.set_title(tr("待办与提醒"))
        add = Gtk.Button(icon_name="list-add-symbolic", action_name="win.add-task",
                         css_classes=["flat"], tooltip_text=tr("记一条待办"))
        add.update_property([Gtk.AccessibleProperty.LABEL], [tr("记一条待办")])
        self.section.set_header_suffix(add)
        for task in body.list_tasks(w.saved):
            direction = tr("我答应对方的") if task.direction == body.MINE else tr("对方答应我的")
            info = [direction]
            if task.due:
                info.append(tr("截止 {date}", date=task.due.isoformat()))
            if task.cancelled:
                info.append(tr("已取消"))
            row = Adw.ActionRow(title=task.title, subtitle="\n".join(info), use_markup=False)
            check = Gtk.CheckButton(active=task.done, sensitive=not task.cancelled,
                                    valign=Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL], [task.title])
            check.connect("toggled", self.toggle, task)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            choices = [(tr("删除"), Gdk.KEY_Delete, partial(self.delete, task))]
            if task.is_open:
                choices.insert(0, (tr("延期"), Gdk.KEY_p, partial(self.postpone, target(self.selected()), task)))
            self.menu(row, choices)
            self.rows.append(row)
        self.rows.append(Adw.ActionRow(title=tr("推迟提醒"), action_name="win.postpone-contact",
                                       activatable=True))
        self.update()

    def shortcuts(self):
        form = Form(tr("跟进快捷键"), tr("关闭"), lambda _: True)
        for label, key in ([(label, key) for _, label, key in commands()] + [
                (tr("标记完成"), "space"), (tr("删除"), "Delete"), (tr("延期"), "<Alt>p"),
                (tr("今日完成"), "<Alt>c"), (tr("打开联系人"), "Return")]):
            form.body.append(wrap(label))
            form.body.append(Gtk.ShortcutLabel(accelerator=key, halign=Gtk.Align.START))
        self.show(form)

    def show(self, form):
        if self.win.locked or self.win.get_visible_dialog():
            return
        self.dialog = form
        form.connect("closed", self.closed)
        form.show_for(self.win)

    def closed(self, form):
        if self.dialog is form:
            self.dialog = None

    def menu(self, row, choices):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        popup = Gtk.Popover(child=box)
        menu = Gtk.MenuButton(icon_name="view-more-symbolic", popover=popup,
                              valign=Gtk.Align.CENTER, css_classes=["flat"], tooltip_text=tr("更多操作"))
        menu.update_property([Gtk.AccessibleProperty.LABEL], [tr("更多操作")])

        def invoke(callback):
            popup.popdown()
            if row.get_mapped() and not self.win.get_visible_dialog():
                callback()

        def pressed(controller, key, code, state):
            for _, shortcut, callback in choices:
                mods = Gdk.ModifierType.ALT_MASK if shortcut in (Gdk.KEY_p, Gdk.KEY_c) else 0
                if key == shortcut and state & Gtk.accelerator_get_default_mod_mask() == mods:
                    invoke(callback)
                    return True
            return False

        for title, _, callback in choices:
            action = Gtk.Button(label=title, css_classes=["flat"])
            action.connect("clicked", lambda _, cb=callback: invoke(cb))
            box.append(action)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", pressed)
        row.add_controller(keys)
        row.add_suffix(menu)

    def save(self, ref, change, *, message=True):
        w = self.win
        key, revision = ref
        if w.locked:
            return False
        if w.pending or w.editing:
            return self.error(tr("请先保存或放弃未保存的更改。"))
        try:
            if key == w.key:
                person = self.selected()
                if person.body != w.saved or person.read_only_reason:
                    raise ValueError
                w.session.save_profile(key, Change(person.path, revision, change))
            else:
                # Today can act on a different contact. Never replace the open selection.
                library = w.session._active()
                person = library.load(w.session._paths[key])
                if target(person) != ref or person.read_only_reason:
                    raise ValueError
                change(person)
                library.save(person)
        except Exception:
            return self.error(tr("无法保存跟进，请检查文件是否已更改。"))
        if self.dialog:
            dialog, self.dialog = self.dialog, None
            dialog.clear()
            dialog.force_close()
        if key == w.key:
            w.saved = self.selected().body
            w._show_reading()
            if w.contact_views.get_visible_child_name() == "profile":
                w.profile_editor.clear()
                w._contact_view_changed()
        w._refresh_today()
        if message:
            self.notify(tr("已保存"))
        return True

    def error(self, text):
        if self.dialog:
            self.dialog.status(text)
        else:
            self.notify(text)
        return False

    def add(self):
        ref = target(self.selected())

        def submit(data):
            if not data["title"]:
                return self.error(tr("请填写内容"))
            direction = body.THEIRS if theirs.get_active() else body.MINE
            self.save(ref, lambda p: p.add_task(data["title"], data["date"] or None, direction))

        form = Form(tr("记一条待办"), tr("添加"), submit)
        form.field("title", tr("要跟进的事"))
        form.calendar(tr("截止日期"))
        theirs = Gtk.CheckButton(label=tr("对方答应我的"))
        form.body.append(theirs)
        self.show(form)

    def toggle(self, check, task):
        if not check.get_mapped() or self.win.locked:
            return
        if not self.save(target(self.selected()), lambda p: p.set_task(task, check.get_active())):
            self.render()

    def delete(self, task):
        before = self.win.saved
        if not self.save(target(self.selected()), lambda p: p.delete_task(task), message=False):
            return
        self.restore = target(self.selected()), before
        self.update()
        toast = Adw.Toast(title=tr("已删除待办"), button_label=tr("撤销"), timeout=8)
        self.toast = toast
        toast.connect("button-clicked", lambda *_: self.undo() if self.toast is toast else None)
        toast.connect("dismissed", lambda *_: self.expire() if self.toast is toast else None)
        self.win.overlay.add_toast(toast)
        announce(self.win, toast.get_title())

    def undo(self):
        if self.restore and not self.win.get_visible_dialog():
            ref, before = self.restore
            self.save(ref, lambda p: p.set_body(before))

    def remind(self):
        person = self.selected()
        self.postpone(target(person), previous=today._safe_date(person, "next_contact", []))

    def postpone(self, ref, task=None, previous=None):
        start = max(self.win.clock(), (task.due if task else previous) or self.win.clock())
        try:
            earliest = start + timedelta(days=1)
        except OverflowError:
            return self.error(tr("无法再推迟。"))

        def submit(data):
            day = data["date"]
            if not day or day < earliest:
                return self.error(tr("要选 {date} 或更晚的日子", date=earliest.isoformat()))
            if task:
                self.save(ref, lambda p: p.postpone_task(task, day))
            else:
                self.save(ref, lambda p: today.postpone_contact(p, day))

        form = Form(tr("推迟提醒"), tr("延期"), submit)
        form.calendar(tr("延期到"), earliest)
        self.show(form)

    def decorate(self, row, person, item):
        ref = target(person)
        options = []
        if not person.read_only_reason:
            if isinstance(item, body.Task):
                complete = partial(self.save, ref, lambda p: p.set_task(item, True))
                postpone = partial(self.postpone, ref, item)
            elif isinstance(item, today.Upcoming) and item.kind != today.PLANNED:
                complete = partial(self.complete_date, ref, item.mark)
                postpone = None
            else:
                complete = partial(self.complete_contact, ref, item.kind == today.PLANNED)
                postpone = partial(self.postpone, ref, previous=item.date)
            options.append((tr("标记完成"), Gdk.KEY_c, complete))
            if postpone:
                options.append((tr("推迟提醒"), Gdk.KEY_p, postpone))
        options.append((tr("打开联系人"), None, partial(self.win._open_today_contact, person.stem)))
        self.menu(row, options)

    def complete_date(self, ref, mark):
        def mark_only(person):
            # Keep past occurrences too. This action must not prune unrelated marks.
            values = today.marks(person, today.DATES_DONE)
            if mark not in values:
                person.set(today.DATES_DONE, values + [mark])

        self.save(ref, mark_only)

    def complete_contact(self, ref, planned):
        day = self.win.clock()

        def apply(person):
            person.set("last_contact", day.isoformat())
            if planned:
                today.drop_plan(person)

        form = Form(tr("标记完成"), tr("标记完成"), lambda _: self.save(ref, apply))
        form.body.append(wrap(tr("将上次联系改为 {date}。", date=day.isoformat())))
        if planned:
            form.body.append(wrap(tr("同时清除这次联系计划的日期和理由。")))
        self.show(form)
