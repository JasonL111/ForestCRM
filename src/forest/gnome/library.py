"""Native library window for Linux."""
from __future__ import annotations

import os
from pathlib import Path

from .. import vaultcrypt
from ..i18n import tr
from . import app_storage
from .folder_picker import select_folder
from .library_adapter import LibraryAdapter, PasswordRequired
from .window import ForestWindow
from .accessibility import announce
from .transfers import Transfer, commands
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango


def button(label, callback, *, primary=False):
    item = Gtk.Button(label=label)
    if primary:
        item.add_css_class("suggested-action")
    item.connect("clicked", lambda _: callback())
    return item


def dialog_body(dialog):
    layout = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.set_title_widget(Gtk.Label(label=dialog.get_title(), wrap=True,
                                      justify=Gtk.Justification.CENTER, css_classes=["heading"]))
    layout.add_top_bar(header)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                   margin_start=16, margin_end=16, margin_top=12, margin_bottom=16)
    layout.set_content(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                          propagate_natural_height=True))
    dialog.set_child(layout)
    return body


class PasswordDialog(Adw.Dialog):
    def __init__(self, title, submit, attempt, *, new=False, current=False):
        super().__init__(title=title, content_width=400)
        body = dialog_body(self)
        if new:
            body.append(Gtk.Label(wrap=True, label=tr("以前做的备份仍然用原来的密码。") if current
                                  else tr("忘记密码将无法恢复资料。请单独保存密码。")))
        fields = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        fields.add_css_class("boxed-list")
        body.append(fields)
        titles = [tr("新密码"), tr("再次输入密码")] if new else [tr("密码")]
        if current:
            titles.insert(0, tr("当前密码"))
        self.rows = []
        for label in titles:
            row = Adw.PasswordEntryRow(title=label, activates_default=True)
            fields.append(row)
            self.rows.append(row)
        self.error = Gtk.Label(wrap=True, visible=False)
        self.error.add_css_class("error")
        body.append(self.error)
        accept = button(submit, self._submit, primary=True)
        body.append(accept)
        body.append(button(tr("取消"), self.close))
        self.set_default_widget(accept)
        self.set_focus(self.rows[0])
        self.new = new
        self.current = current
        self.attempt = attempt
        self.connect("closed", lambda *_: self.clear())

    def clear(self):
        for row in self.rows:
            row.set_text("")

    def _fail(self, index, text):
        self.rows[index].add_css_class("error")
        self.error.set_label(text)
        self.error.set_visible(bool(text))
        announce(self, text)

    def _submit(self):
        for row in self.rows:
            row.remove_css_class("error")
        values = [row.get_text() for row in self.rows]
        if self.new:
            if len(values[-2]) < vaultcrypt.MIN_PASSPHRASE or not values[-2].strip():
                return self._fail(-2, tr("密码至少 {min} 个字符，不能全是空格",
                                         min=vaultcrypt.MIN_PASSPHRASE))
            confirmation = values.pop()
            if values[-1] != confirmation:
                return self._fail(-1, tr("两次输入的密码不一样"))
        if not values[0]:
            return self._fail(0, tr("请输入密码"))
        try:
            announce(self, tr("正在处理…"))
            self.attempt(*values)
        except (OSError, ValueError, vaultcrypt.VaultError, ImportError, GLib.Error, RuntimeError) as error:
            if (isinstance(error, vaultcrypt.PassphraseTooShort)
                    or isinstance(error, OSError) and error.args == ("authentication failed",)):
                self.rows[0].set_text("")
                return self._fail(0, tr("当前密码不对，请重试。") if self.current else tr("密码不对，请重试。"))
            return self._fail(0, tr("操作失败。请检查文件夹和读写权限。"))
        self.clear()
        if self.get_parent():
            self.close()


def native_folder(path, *, backup=False):
    # The current backend resolves root again on construction. A Documents
    # pathname, even one checked twice, cannot bind later reads and replacements
    # to a grant. Never promote that receipt to a storage capability.
    if os.path.lexists("/.flatpak-info"):
        directory = app_storage.root()
        if backup:
            if path != directory:
                raise PermissionError("Invalid backup location")
        elif path.parent != directory or app_storage.child(directory, path.name) != path:
            raise PermissionError("Unsupported portal handoff")
    if path.resolve(strict=True) != path or not path.is_dir():
        raise PermissionError()
    folder = Gio.File.new_for_path(str(path))
    info = folder.query_filesystem_info("filesystem::type", None)
    kind = info.get_attribute_string("filesystem::type")
    documents = Path(GLib.get_user_runtime_dir()) / "doc"
    if not kind or kind.startswith("fuse") or path.is_relative_to(documents):
        raise OSError("Unsupported portal handoff")
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        raise PermissionError()


class LibraryFlow:
    def __init__(self, app, *, preview=True):
        self.app = app
        self.preview = preview
        app.connect("window-removed", self.removed)
        self.session = LibraryAdapter()
        self.transfer = None
        self.writing = False
        self.window = None
        self.recent: dict[Path, bool] = {}
        self.request = None
        self.timer = None
        app.connect("notify::screensaver-active", self.screen_changed)
        app.connect("shutdown", lambda *_: self.session.close())

    def removed(self, app, window):
        if self.transfer and self.transfer.window is window:
            self.transfer.cancel()

    def replace(self, window):
        if self.transfer:
            self.transfer.cancel()
        old, self.window = self.window, window
        if self.request:
            self.request.cancel()
            self.request = None
        if old:
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = None
            dialog = old.get_visible_dialog()
            if isinstance(dialog, PasswordDialog):
                dialog.clear()
            old.destroy()
        for controller, signal in (
            (Gtk.EventControllerKey(), "key-pressed"),
            (Gtk.EventControllerMotion(), "motion"),
            (Gtk.GestureClick(button=0), "pressed"),
            (Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES), "scroll"),
        ):
            controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            controller.connect(signal, self.arm)
            window.add_controller(controller)
        if not self.session.is_locked:
            for name, _, key in commands(self.session.is_private):
                if not self.session.is_open and name != "copy-import":
                    continue
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda action, _: self.start_transfer(action.get_name()))
                window.add_action(action)
                self.app.set_accels_for_action("win." + name, ["<Primary>" + key])
        action = Gio.SimpleAction.new("shortcuts", None)
        action.connect("activate", lambda *_: self.shortcuts())
        window.add_action(action)
        self.app.set_accels_for_action("win.shortcuts", ["<Primary>question"])
        window.present()
        self.arm()

    def start_transfer(self, mode):
        if (self.transfer or self.writing or self.request or self.window.get_visible_dialog()
                or self.session.is_locked or self.app.get_property("screensaver-active")):
            return
        if self.session.is_open and (self.window.pending or (mode == "contacts-import" and self.window.editing)):
            self.report(tr("请先保存或放弃未保存的更改。"))
            return
        self.transfer = Transfer(self, mode)
        self.transfer.choose({"copy-export": "save", "plain-export": "select_folder"}.get(mode, "open"))

    def arm(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add_seconds(600, self.idle)
        return False

    def idle(self):
        self.timer = None
        self.secure()
        return GLib.SOURCE_REMOVE

    def screen_changed(self, app, *_):
        if app.get_property("screensaver-active"):
            self.secure()

    def secure(self):
        if self.session.is_open:
            self.window._lock()
        elif self.window:
            self.landing()

    def landing(self):
        locked = self.session.is_locked
        title = tr("Forest 示例") if self.preview else "Forest"
        window = Adw.ApplicationWindow(application=self.app, title=title,
                                       default_width=600, default_height=500)
        layout = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.pack_end(Gtk.Button(icon_name="preferences-desktop-keyboard-shortcuts-symbolic",
                                   tooltip_text=tr("键盘快捷键"), action_name="win.shortcuts"))
        layout.add_top_bar(header)
        page = Adw.StatusPage(title=tr("Forest 已锁定") if locked else title,
                              icon_name="changes-prevent-symbolic" if locked else "folder-symbolic")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_halign(Gtk.Align.CENTER)
        page.set_child(box)
        # Keep the actions near the top in short windows. The header already
        # identifies the application, but the locked state must stay visible.
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-height: 480sp"))
        compact.add_setter(page, "icon-name", GObject.Value(str, None))
        if not locked:
            compact.add_setter(page, "title", "")
        window.set_size_request(300, 240)
        window.add_breakpoint(compact)
        layout.set_content(page)
        self.overlay = Adw.ToastOverlay(child=layout)
        window.set_content(self.overlay)

        def command(label, name, shortcut, callback, primary=False):
            item = button(label, callback, primary=primary)
            box.append(item)
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_: callback())
            window.add_action(action)
            self.app.set_accels_for_action("win." + name, [shortcut])
            if primary:
                window.set_default_widget(item)

        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: window.close())
        window.add_action(quit_action)
        self.app.set_accels_for_action("win.quit", ["<Primary>q"])

        if locked:
            command(tr("解锁"), "unlock", "<Primary>u", self.unlock, True)
            command(tr("关闭资料库"), "leave", "<Primary>w", self.leave)
        else:
            page.set_description(tr("仅用于测试。请选择虚构资料库。") if self.preview else
                                 tr("打开已有资料库，或在空文件夹中新建资料库。"))
            if os.path.lexists("/.flatpak-info"):
                page.set_description(tr("资料库保存在应用内。打开外部资料库请用 --qt 启动。"))
            command(tr("打开资料库…"), "open", "<Primary>o", lambda: self.choose("open"), True)
            command(tr("新建资料库…"), "new", "<Primary>n", self.new)
            box.append(button(tr("导入加密副本…"), lambda: self.start_transfer("copy-import")))
            if self.recent:
                box.append(Gtk.Label(label=tr("最近打开")))
                for path in self.recent:
                    mode = "reopen-private" if self.recent[path] else "open"
                    item = button(path.name, lambda p=path, m=mode: self.selected(m, p))
                    item.get_child().set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                    item.set_tooltip_text(str(path))
                    box.append(item)
        self.replace(window)
        if locked:
            announce(page, tr("Forest 已锁定"))

    def shortcuts(self):
        dialog = Adw.Dialog(title=tr("键盘快捷键"), content_width=400)
        body = dialog_body(dialog)
        for label, key in [(tr("退出"), "q"), (tr("打开资料库…"), "o"), (tr("新建资料库…"), "n"),
                           (tr("锁定资料库"), "l"), (tr("解锁"), "u"),
                           (tr("修改加密库密码…"), "<Shift>p"), (tr("复制到新的加密库…"), "<Shift>p"),
                           *((label, key) for _, label, key in commands(self.session.is_private)),
                           (tr("关闭资料库"), "w"), (tr("键盘快捷键"), "question")]:
            row = Adw.ActionRow(title=label)
            row.add_suffix(Gtk.ShortcutLabel(accelerator="<Primary>" + key))
            body.append(row)
        dialog.present(self.window)

    def new(self):
        dialog = Adw.AlertDialog(heading=tr("新建资料库"), body=tr("选择独立的空目录"))
        dialog.add_response("cancel", tr("取消"))
        dialog.add_response("plain", tr("普通资料库"))
        dialog.add_response("private", tr("加密资料库"))
        dialog.set_default_response("private")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("private", Adw.ResponseAppearance.SUGGESTED)
        window = self.window

        def response(_, mode):
            if mode != "cancel" and self.window is window:
                self.choose(mode)

        dialog.connect("response", response)
        dialog.present(self.window)

    def choose(self, mode):
        if self.request or self.session.is_locked or self.app.get_property("screensaver-active"):
            return
        self.request = token = Gio.Cancellable()

        def done(path, error):
            if token is not self.request or token.is_cancelled():
                return
            self.request = None
            if error:
                self.report(tr("无法访问所选文件夹。"))
            elif path:
                self.selected(mode, path)

        if os.path.lexists("/.flatpak-info"):
            app_storage.choose(self.window, mode, token, done)
            return
        select_folder(self.window, title=tr("打开资料库…") if mode == "open" else tr("选择独立的空目录"),
                      done=done, cancellable=token)

    def selected(self, mode, path):
        try:
            native_folder(path)
            if mode == "reopen-private":
                raise PasswordRequired()
            if mode == "open":
                self.session.open(path)
            elif mode == "plain":
                self.session.create(path)
            else:
                vaultcrypt.check_destination(path)

                def create(password):
                    native_folder(path)
                    self.session.create(path, password=password, copy=mode == "copy")
                    self.opened()

                self.prompt(tr("设置加密库密码"), tr("创建"), create, new=True)
                return
        except PasswordRequired:
            def decrypt(password):
                native_folder(path)
                self.session.open_private(path, password)
                self.opened()

            self.prompt(tr("打开加密库"), tr("解锁"), decrypt)
            return
        except (OSError, ValueError, vaultcrypt.VaultError, GLib.Error, RuntimeError):
            self.report(tr("操作失败。请检查文件夹和读写权限。"))
            return
        self.opened()

    def prompt(self, title, submit, attempt, **options):
        window = self.window

        def apply(*args):
            if window is not self.window or self.app.get_property("screensaver-active"):
                raise OSError("Expired request")
            attempt(*args)

        PasswordDialog(title, submit, apply, **options).present(window)

    def unlock(self):
        if self.writing:
            self.report(tr("正在导入联系人"))
            return

        def resume(password=None):
            self.session.unlock(password)
            self.opened()

        if self.session.is_private:
            self.prompt(tr("Forest 已锁定"), tr("解锁"), resume)
        else:
            resume()

    def report(self, text):
        self.overlay.add_toast(Adw.Toast.new(text))
        announce(self.window, text)

    def opened(self):
        path = self.session.root
        previous = [p for p in self.recent if p != path][:4]
        self.recent = {path: self.session.is_private, **{p: self.recent[p] for p in previous}}
        window = ForestWindow(self.app, self.session, library_flow=self)
        if self.preview:
            window.set_title(tr("Forest 示例"))
        window._action(self.app, "leave", ["<Primary>w"], self.leave)
        window._action(self.app, "password", ["<Primary><Shift>p"], self.password)
        self.overlay = window.overlay
        self.replace(window)
        if self.session.is_private:
            self.report(tr("加密库已打开 · 闲置 10 分钟自动锁定 · Ctrl+L 立即锁定"))
        else:
            announce(window, tr("资料库已打开"))
        self.review_trash(window)

    def review_trash(self, window):
        try:
            entries = self.session.expired_entries()
        except Exception:
            self.report(tr("回收站清理未完成，请检查权限或重新打开库。"))
            return
        if not entries:
            return
        dialog = Adw.AlertDialog(
            heading=tr("清理到期笔记？"),
            body=tr("回收站有 {count} 份笔记已到保留期限。永久删除后无法恢复。", count=len(entries)))
        dialog.add_response("later", tr("稍后"))
        dialog.add_response("keep", tr("永久保留"))
        dialog.add_response("delete", tr("永久删除"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("later")
        dialog.set_close_response("later")

        def respond(_, choice):
            if self.window is not window or not self.session.is_open or window.locked:
                return
            try:
                if choice == "keep":
                    self.session.keep_trash()
                elif choice == "delete":
                    self.session.clean_trash(entries)
            except Exception:
                self.report(tr("回收站清理未完成，请检查权限或重新打开库。"))

        dialog.connect("response", respond)
        dialog.present(window)

    def leave(self):
        if self.writing:
            self.report(tr("正在导入联系人"))
            return

        def close():
            if self.session.is_open:
                self.window._lock(show_landing=False)
            self.session.close()
            self.landing()

        if self.session.is_open and self.window.pending:
            self.window._confirm(tr("关闭资料库？"), tr("未保存的更改将丢失。"), tr("关闭资料库"), close)
        else:
            close()

    def password(self):
        if self.session.is_private:
            def change(current, new):
                self.session.change_password(current, new)
                self.report(tr("已更改密码。以前的备份仍然用原来的密码。"))

            self.prompt(tr("更改密码"), tr("更改密码"), change, new=True, current=True)
        elif self.window.pending:
            self.report(tr("请先保存或放弃未保存的更改。"))
        else:
            self.window._confirm(tr("复制到新的加密库？"),
                                 tr("仅复制已保存的 people/ 和模板。回收站不复制，原库仍是明文。"),
                                 tr("复制"), lambda: self.choose("copy"))


def run_application(program, *, warning=""):
    app_id = "io.github.jasonl111.Forest"
    GLib.set_prgname(app_id)
    app = Adw.Application(application_id=app_id)
    flow = LibraryFlow(app, preview=False)

    def native_icon(_app, window):
        # An extracted archive has no installed desktop entry or icon theme.
        data = Path(__file__).resolve().parents[3] / "data"
        theme = Gtk.IconTheme.get_for_display(window.get_display())
        if (data / "forest.svg").is_file() and str(data) not in theme.get_search_path():
            theme.add_search_path(str(data))
        if theme.has_icon("forest"):
            window.set_icon_name("forest")
        # Loose SVGs have no registered sizes for GTK's X11 icon list.
        if (data / "forest.svg").is_file():
            try:
                image = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(data / "forest.svg"), 128, 128, True)
                icon = Gdk.Texture.new_for_pixbuf(image)
            except GLib.Error:
                return
            window.connect_after("realize", lambda w: w.get_surface().set_icon_list([icon]))

    app.connect("window-added", native_icon)

    def activate(_app):
        if flow.window:
            flow.window.present()
        else:
            flow.landing()
            if warning:
                flow.report(warning)

    app.connect("activate", activate)
    return app.run([program])
