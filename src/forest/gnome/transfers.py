"""File transfers for the opt-in library flow. Only the main loop owns widgets."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from threading import Lock, Thread

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .. import contacts_import as ci, vaultcrypt as vc
from ..i18n import tr, trn
from ..vault import batch
from .accessibility import announce
from .file_dialog import choose_file


def commands(private):
    yield "contacts-import", tr("导入通讯录…"), "i"
    yield "copy-export", tr("导出加密副本…"), "e"
    yield "copy-import", tr("导入加密副本…"), "<Shift>i"
    if private:
        yield "plain-export", tr("导出明文 Markdown…"), "<Shift>e"


def preview(lib, path, token):
    result = ci.parse(ci.read_source(path), path.name)
    if token.is_cancelled():
        return
    people = {p.stem: p for p in lib.scan().people}
    entries = ci.plan(result.contacts, people.values(),
                      lambda stem: lib.exists(lib.people_dir / (stem + ".md")))
    return result, entries, people


class ContactChange:
    """A reviewed change for vault.batch.save, applied to a fresh note."""
    key = None

    def __init__(self, entry, progress):
        self.entry = entry
        self.progress = progress

    def apply(self, person):
        contact = self.entry.contact
        if self.entry.action == ci.MERGE:
            result = ci.merge(person, contact)
        else:
            for key, value in ci.new_fields(contact):
                person.set(key, value)
            result = None
        self.progress(result)


def capacity_warning(keys):
    from ..gui.labels import field_label

    return tr("以下字段已达 {limit} 项上限，超出的值不会导入：{fields}。",
              limit=ci.MAX_LIST, fields=", ".join(field_label(key) for key in sorted(keys)))


def write_contacts(lib, entries, people, token, progress):
    # Multiple matches for one note must share its snapshot and commit once.
    groups = []
    merges = {}
    created = merged = done = kept = 0
    overflow = set()
    unchanged = 0

    def applied(result):
        nonlocal done, kept, unchanged
        if token.is_cancelled():
            raise InterruptedError
        if result is not None:
            kept += len(result.kept) + len(result.locked)
            overflow.update(result.overflow)
            unchanged += not result.changed
        done += 1
        progress(done, created + merged)

    for entry in entries:
        change = ContactChange(entry, applied)
        if entry.action == ci.CREATE:
            groups.append((None, entry.contact.name, [change]))
            created += 1
            overflow.update(entry.contact.overflow)
        elif entry.action == ci.MERGE:
            merges.setdefault(entry.match, []).append(change)
            merged += 1
    groups.extend((people[key], None, changes) for key, changes in merges.items())
    if groups:
        batch.save(lib, groups)
    merged -= unchanged
    message = tr("新建 {created} 人，合并 {merged} 人，跳过 {skipped} 人。",
                 created=created, merged=merged, skipped=len(entries) - created - merged)
    if kept:
        message += trn("\n合并时有 {n} 项和库里不一样，保留了库里的。", kept)
    if overflow:
        message += "\n" + capacity_warning(overflow)
    return message


def copy_library(lib, mode, path, destination, password, token):
    if mode == "copy-export":
        export = vc.export_private if lib.encrypted else vc.export_library
        result = export(lib if lib.encrypted else lib.root, path, password)
        message = tr("已加密并读回核对。联系人 {people}，文件 {files}。", people=result.people, files=result.files)
        if result.skipped:
            message += trn("有 {n} 个隐藏文件或链接没有导出。", len(result.skipped))
        return message
    vc.check_destination(destination)
    # Publish only complete plaintext, and only to the selected empty directory.
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / "library"
        if mode == "plain-export":
            lib.export_plain(staged)
            message = tr("已导出明文资料，请妥善保管。")
        else:
            result = vc.import_library(path, staged, password)
            message = tr("已恢复到明文库。联系人 {people}，文件 {files}。", people=result.people, files=result.files)
        if token.is_cancelled():
            raise InterruptedError
        os.rename(staged, destination)
        return message


class Transfer:
    def __init__(self, flow, mode):
        self.flow = flow
        self.window = flow.window
        self.mode = mode
        self.token = Gio.Cancellable()
        self.dialog = None
        self.footer = None
        self.rows = []
        self.labels = []
        self.data = self.path = self.destination = None
        self.gate = Lock()
        self.committing = False
        self.dropdowns = []
        self.fraction = 0

    def active(self):
        return (self.flow.transfer is self and self.flow.window is self.window
                and not self.token.is_cancelled()
                and not self.flow.app.get_property("screensaver-active"))

    def choose(self, method):
        title = next(label for name, label, _ in commands(True) if name == self.mode)
        if method == "select_folder":
            title = tr("选择独立的空目录")

        def selected(file, error):
            if not self.active():
                return
            if error:
                self.finish(tr("无法访问所选文件夹。"))
                return
            if file is None:
                self.cancel()
                return
            try:
                if not file.is_native() or not file.get_path():
                    raise ValueError
                self.selected(method, Path(file.get_path()))
            except (ValueError, OSError, RuntimeError, GLib.Error, vc.VaultError):
                self.finish(tr("请选择本地文件或独立的空目录。"))

        if method != "open" and os.path.lexists("/.flatpak-info"):
            from . import app_storage
            app_storage.choose(self.window, method, self.token, lambda path, error:
                               selected(Gio.File.new_for_path(str(path)) if path else None, error))
            return
        choose_file(self.window, method, title=title, cancellable=self.token, done=selected,
                    initial_name="Forest.forest" if method == "save" else None)

    def selected(self, method, path):
        from .library import native_folder

        if not self.active():
            return
        if method == "select_folder":
            native_folder(path)
            vc.check_destination(path)
            if self.flow.session.root and path.is_relative_to(self.flow.session.root):
                raise ValueError
            self.destination = path
        else:
            if method == "save":
                native_folder(path.parent, backup=True)
                if path != vc.export_path(path) or os.path.lexists(path):
                    self.finish(tr("请选择尚不存在的 .forest 文件。"))
                    return
            elif not path.is_file() or path.is_symlink():
                raise ValueError
            self.path = path
            if self.mode == "copy-import":
                self.choose("select_folder")
                return

        from .library import dialog_body
        title = next(label for name, label, _ in commands(True) if name == self.mode)
        height = 520
        if self.mode != "contacts-import":
            height = round(Adw.length_unit_to_px(Adw.LengthUnit.SP, 400, self.window.get_settings()))
        self.dialog = Adw.Dialog(title=title, content_width=480, content_height=height)
        self.body = dialog_body(self.dialog)
        self.scroll = self.dialog.get_child().get_content()
        self.dialog.set_can_close(False)
        self.dialog.connect("close-attempt", self.stop)
        self.dialog.present(self.window)
        if self.mode == "contacts-import":
            lib = self.flow.session._active()
            self.run(lambda: preview(lib, path, self.token), self.review, cancellable=True)
        else:
            self.confirm()

    def clear(self):
        for row in self.rows:
            row.set_text("")
        self.rows.clear()
        for label in self.labels:
            label.set_label("")
        self.labels.clear()
        for dropdown, signal in self.dropdowns:
            dropdown.disconnect(signal)
            dropdown.reset_property(Gtk.AccessibleProperty.LABEL)
        self.dropdowns.clear()
        if self.dialog:
            self.dialog.set_default_widget(None)
            if self.footer:
                self.dialog.get_child().remove(self.footer)
                self.footer = None
            while child := self.body.get_first_child():
                self.body.remove(child)

    def stop(self, *_):
        # Do not promise cancellation once batch.save can publish its journal
        # or private index. A lock always invalidates the UI independently.
        with self.gate:
            if not self.committing:
                self.cancel()

    def cancel(self):
        self.token.cancel()
        self.clear()
        self.data = self.path = self.destination = None
        if self.dialog:
            dialog, self.dialog = self.dialog, None
            dialog.force_close()
        if self.flow.transfer is self:
            self.flow.transfer = None

    def finish(self, text):
        if self.active():
            self.cancel()
            self.flow.report(text)

    def label(self, text):
        item = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0)
        self.body.append(item)
        self.labels.append(item)
        return item

    def actions(self, text, callback, *, risk=False):
        from .library import button
        accept = button(text, callback, primary=not risk)
        if risk:
            accept.add_css_class("destructive-action")
        # Keep both choices reachable when the fields or file path scroll.
        self.footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                              margin_start=16, margin_end=16, margin_top=12, margin_bottom=16)
        self.footer.append(accept)
        cancel = button(tr("取消"), self.cancel)
        self.footer.append(cancel)
        self.dialog.get_child().add_bottom_bar(self.footer)
        self.dialog.set_default_widget(cancel if risk else accept)
        if risk and not self.rows:
            self.dialog.set_focus(cancel)
        return accept

    def confirm(self):
        exporting = self.mode == "copy-export"
        plain = self.mode == "plain-export"
        if not exporting:
            self.label(tr("笔记、模板和附件会以明文写进这个文件夹，回收站不导出。") if plain else
                       tr("解到一个新的空文件夹，成为一个新的明文库。不会覆盖或合并任何已有的库。"))
            self.label(str(self.destination))
        else:
            self.label(tr("忘记密码将无法恢复资料。请单独保存密码。"))
            self.label(str(self.path))
        if not plain:
            fields = Adw.PreferencesGroup()
            self.body.append(fields)
            for title in ([tr("新密码"), tr("再次输入密码")] if exporting else [tr("密码")]):
                row = Adw.PasswordEntryRow(title=title, activates_default=exporting)
                fields.add(row)
                self.rows.append(row)
            self.dialog.set_focus(self.rows[0])
        error = self.label("")
        error.set_visible(False)
        error.add_css_class("error")

        def submit():
            if not self.active():
                return
            password = self.rows[0].get_text() if self.rows else ""
            if not plain and (len(password) < vc.MIN_PASSPHRASE or not password.strip()):
                error.set_label(tr("密码至少 {min} 个字符，不能全是空格", min=vc.MIN_PASSPHRASE))
            elif exporting and password != self.rows[-1].get_text():
                error.set_label(tr("两次输入的密码不一样"))
            else:
                lib = self.flow.session._active() if self.flow.session.is_open else None
                args = lib, self.mode, self.path, self.destination, password, self.token
                self.run(lambda: copy_library(*args), self.finish)
                return
            error.set_visible(True)
            announce(self.dialog, error.get_label())

        self.actions(tr("导出明文") if plain else tr("导出") if exporting else tr("导入"),
                     submit, risk=not exporting)

    def review(self, data, start=0):
        from .library import button
        result, entries, people = self.data = data
        if not entries:
            self.finish(tr("文件里没有可导入的联系人。"))
            return
        self.clear()
        self.scroll.get_vadjustment().set_value(0)
        end = min(start + 12, len(entries))
        summary = tr("第 {first}–{last} 项，共 {count} 项。未识别 {missing} 项。不导入照片。",
                     first=start + 1, last=end, count=len(entries), missing=result.without_name)
        self.label(summary)
        if result.truncated:
            self.label(tr("已达到人数上限。仅导入预览中的联系人。"))
        group = Adw.PreferencesGroup()
        self.body.append(group)
        choices = {ci.SKIP: tr("跳过"), ci.CREATE: tr("新建"), ci.MERGE: tr("合并")}
        for entry in entries[start:end]:
            c = entry.contact
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                          margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
            group.add(box)
            detail = [c.name, *c.phones, *c.emails]
            options = [ci.SKIP, ci.CREATE]
            if entry.match:
                options.append(ci.MERGE)
                detail.append(tr("可能重复：{name}（{stem}）。合并时保留已有值。",
                                 name=people[entry.match].name, stem=entry.match))
                result = ci.merge(people[entry.match], c, preview=True)
                if result.overflow:
                    detail.append(capacity_warning(result.overflow))
            else:
                if entry.earlier >= 0:
                    detail.append(tr("可能与第 {index} 项重复。", index=entry.earlier + 1))
                if c.overflow:
                    detail.append(capacity_warning(c.overflow))
            label = Gtk.Label(label="\n".join(detail), xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            self.labels.append(label)
            box.append(label)
            dropdown = Gtk.DropDown.new_from_strings([choices[key] for key in options])
            dropdown.update_property([Gtk.AccessibleProperty.LABEL],
                                     [tr("{name} 的导入方式", name=c.name)])
            dropdown.set_selected(options.index(entry.action))
            signal = dropdown.connect("notify::selected", lambda widget, _, e=entry, keys=options:
                                      setattr(e, "action", keys[widget.get_selected()]))
            self.dropdowns.append((dropdown, signal))
            box.append(dropdown)
        if start:
            self.body.append(button(tr("上一页"), lambda: self.review(self.data, start - 12)))
        if end < len(entries):
            self.body.append(button(tr("下一页"), lambda: self.review(self.data, end)))

        def save():
            if not self.active() or not self.data:
                return
            if self.window.pending or self.window.editing:
                self.finish(tr("请先保存或放弃未保存的更改。"))
                return
            _, entries, people = self.data
            lib = self.flow.session._active()
            self.data = None
            self.run(lambda: write_contacts(lib, entries, people, self.token, self.progress), self.saved)

        self.actions(tr("导入"), save)
        announce(self.dialog, summary)

    def saved(self, message):
        self.window.reload_contacts()
        self.finish(message)

    def progress(self, done, total):
        with self.gate:
            if self.token.is_cancelled():
                raise InterruptedError
            self.fraction = done / total
            self.committing = done == total

    def run(self, work, completed, *, cancellable=False):
        from .library import button
        self.clear()
        self.scroll.get_vadjustment().set_value(0)
        preparing = self.mode == "contacts-import" and not cancellable
        self.committing = not (cancellable or preparing)
        if preparing:
            self.flow.writing = True
            lib = self.flow.session._active()
        title = tr("正在导入联系人") if self.mode == "contacts-import" and not cancellable else tr("正在处理…")
        self.label(title)
        bar = Gtk.ProgressBar()
        bar.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.body.append(bar)
        stop = button(tr("取消"), self.stop)
        if not self.committing:
            self.body.append(stop)
        announce(self.dialog, title)

        def tick():
            if not self.active():
                return False
            stop.set_sensitive(not self.committing)
            if 0 < self.fraction < 1:
                bar.set_fraction(self.fraction)
            else:
                bar.pulse()
            return True

        timer = GLib.timeout_add(80, tick)
        self.flow.app.hold()

        def deliver(value, error):
            try:
                if preparing:
                    self.flow.writing = False
                    if self.flow.session.is_locked and self.flow.session.is_private:
                        # A commit already past its final check may have
                        # refreshed the index while the window was locking.
                        lib.lock()
                if not self.active():
                    return
                GLib.source_remove(timer)
                if error:
                    self.finish(error)
                else:
                    completed(value)
            finally:
                self.flow.app.release()

        def worker():
            value = error = None
            try:
                if not self.token.is_cancelled():
                    value = work()
            except vc.WrongPassphraseOrDamaged:
                error = tr("密码不对，或者文件被改动过、损坏了。没有写任何文件。")
            except ci.ContactsError:
                error = tr("无法读取通讯录。请选择有效的 vCard 或 CSV 文件。")
            except Exception:
                error = tr("操作失败。请检查文件夹和读写权限。")
            GLib.idle_add(deliver, None if self.token.is_cancelled() else value, error)

        Thread(target=worker, name="forest-transfer").start()
