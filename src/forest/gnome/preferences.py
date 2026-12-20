"""Native preferences. The model page is available in library mode."""
from threading import Event, Thread

from gi.repository import Adw, GLib, Gtk

from .. import bundle, flatpak, settings, uninstall
from ..i18n import EN_, language_as, resolve, tr
from ..llm.models import ModelStore, is_sha256, sha256_file
from .accessibility import announce

LANGUAGE_VALUES = settings.UI_LANGUAGES


class PreviewPreferences(Adw.PreferencesDialog):
    def __init__(self, *, language, due_days, set_language, set_due_days, ui_language=EN_, with_models=False):
        super().__init__(search_enabled=True)
        self.cancelled = Event()
        self.connect("closed", lambda *_: self.clear())
        self.general = self._page("general", "preferences-system-symbolic")
        self.reminders = self._page("reminders", "alarm-symbolic")
        self.privacy = self._page("privacy", "changes-prevent-symbolic")
        self.language = Adw.ComboRow(use_subtitle=True)
        self.language_sample = Adw.ActionRow(use_markup=False, title_lines=0, activatable=False, selectable=False)
        self.interface = Adw.PreferencesGroup()
        self.interface.add(self.language)
        self.interface.add(self.language_sample)
        self.general.add(self.interface)
        self.image = None if flatpak.inside() else bundle.appimage()
        if self.image:
            self.menu = Adw.ActionRow()
            self.menu.connect("activated", self._add_menu)
            self.interface.add(self.menu)

        self.today = Adw.PreferencesGroup()
        self.due = Adw.SpinRow.new_with_range(1, 365, 1)
        self.due.set_numeric(True)
        self.due.set_snap_to_ticks(True)
        self.due.set_update_policy(Gtk.SpinButtonUpdatePolicy.IF_VALID)
        self.due.set_value(due_days)
        self.today.add(self.due)
        self.reminders.add(self.today)

        self.trust = Adw.PreferencesGroup()
        self.privacy.add(self.trust)
        self.store = ModelStore()
        self.files = []
        self.busy = False
        for model in self.store.list():
            if (model.present and not model.preset and not model.voice
                    and not model.name.startswith(".") and model.name.isprintable()):
                row = Adw.ActionRow(title=model.name, use_markup=False, activatable=True)
                row.connect("activated", self._ask_trust, model)
                self.files.append((row, model))
                self.trust.add(row)
        self.remove_row = None
        if not flatpak.inside():
            group = Adw.PreferencesGroup()
            self.remove_row = Adw.ActionRow(activatable=True)
            self.remove_row.connect("activated", self._ask_remove)
            group.add(self.remove_row)
            self.privacy.add(group)
        self.prompt = None
        self.updating = False
        self.values = {"ui_language": language, "due_days": int(self.due.get_value())}
        self.model_page = None
        if with_models:
            from .model_page import ModelPage
            self.model_page = ModelPage(self)
            self.add(self.model_page)
        self._translate(ui_language)
        self.language.connect("notify::selected", self._change, "ui_language", set_language)
        self.due.connect("notify::value", self._change, "due_days", set_due_days)

    def _page(self, name, icon):
        page = Adw.PreferencesPage(name=name, icon_name=icon)
        self.add(page)
        return page

    def _translate(self, lang):
        if self.cancelled.is_set():
            return
        self.updating = True
        with language_as(resolve(lang)):
            self.set_title(tr("设置"))
            if self.model_page:
                self.model_page.refresh()
            self.general.set_title(tr("常规"))
            # Four tabs at 360 px and 150% need a short name. This page
            # controls only how far ahead the Today view looks.
            self.reminders.set_title(tr("今日") if self.model_page else tr("提醒"))
            self.privacy.set_title(tr("隐私"))
            self.interface.set_title(tr("界面"))
            self.language.set_title(tr("界面语言"))
            labels = [tr("跟随系统"), tr("简体中文"), tr("英语")]
            index = self.values["ui_language"]
            self.language.set_model(Gtk.StringList.new(labels))
            self.language.set_selected(index)
            self.language_sample.set_title(tr("语言示例：{language}", language=labels[index]))
            self.language_sample.set_subtitle(tr("立即切换界面语言，不改变笔记内容。"))
            if self.image:
                self._menu_state()
            self.today.set_title(tr("提醒提前天数"))
            self.today.set_description(tr("在「今日」显示未来几天的计划联系"))
            self.due.set_title(tr("天数"))
            self.due.set_subtitle(tr("仅影响今日列表。"))
            self.trust.set_title(tr("本地文件信任"))
            self.trust.set_description(tr("核对手动添加的模型文件。") if self.files else
                                       tr("没有可核对的本地模型文件。"))
            recorded = self.store.recorded()
            for row, model in self.files:
                row.set_subtitle(tr("已记录校验值，点按可重新核对。") if model.name in recorded else tr("信任…"))
            if self.remove_row:
                self.remove_row.set_title(tr("卸载 Forest…"))
                self.remove_row.set_subtitle(tr("查看将删除的项目。笔记库会保留。"))
        self.updating = False

    def _report(self, text):
        self.add_toast(Adw.Toast.new(text))
        announce(self, text)

    def _change(self, row, _, key, apply):
        if self.updating or self.cancelled.is_set():
            return
        language = key == "ui_language"
        value = row.get_selected() if language else int(row.get_value())
        if value == self.values[key] or (language and value >= len(LANGUAGE_VALUES)):
            return
        try:
            # Re-read so a change in another pane is not overwritten by a stale snapshot.
            current = settings.load()
            setattr(current, key, LANGUAGE_VALUES[value] if language else value)
            settings.save(current)
        except (OSError, ValueError):
            self.updating = True
            (row.set_selected if language else row.set_value)(self.values[key])
            self.updating = False
            self._report(tr("无法保存设置，已恢复原值。"))
            return
        self.values[key] = value
        apply(value)
        if language:
            # Replacing the ComboRow model during its own notify can free the active item.
            GLib.idle_add(self._translate, LANGUAGE_VALUES[value])

    def _menu_state(self):
        here = bundle.menu_state(self.image) == "this"
        self.menu.set_title(tr("应用菜单") if here else tr("添加到应用菜单"))
        self.menu.set_subtitle(tr("Forest 已在应用菜单的「办公」里。") if here else
                               tr("在应用菜单里加一项，启动这个 AppImage。"))
        self.menu.set_activatable(not here)

    def _add_menu(self, *_):
        try:
            bundle.add_to_menu(self.image)
        except OSError:
            self._report(tr("没能添加到应用菜单"))
            return
        self._menu_state()
        self._report(self.menu.get_subtitle())

    def _confirm(self, heading, body, label, callback, entry=None, *, destructive=True):
        prompt = Adw.AlertDialog(heading=heading, body=body)
        prompt.add_response("cancel", tr("取消"))
        prompt.add_response("confirm", label)
        prompt.set_close_response("cancel")
        prompt.set_default_response("cancel")
        if entry is None and destructive:
            prompt.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        elif entry is not None:
            prompt.set_extra_child(entry)
        self.prompt = prompt

        def respond(_, response):
            value = entry.get_text().strip().lower() if entry else ""
            if entry:
                entry.set_text("")
            self.prompt = None
            if response == "confirm" and not self.cancelled.is_set():
                callback(value)

        prompt.connect("response", respond)
        prompt.present(self)
        if not entry and (default := prompt.get_default_widget()):
            default.grab_focus()

    def _ask_trust(self, row, model):
        if self.busy or self.cancelled.is_set():
            return
        entry = Gtk.Entry(placeholder_text=tr("官方 SHA-256（可留空）"))
        entry.update_property([Gtk.AccessibleProperty.LABEL], [entry.get_placeholder_text()])

        def validate(*_):
            value = entry.get_text().strip()
            valid = not value or is_sha256(value)
            prompt.set_response_enabled("confirm", valid)
            if valid:
                entry.remove_css_class("error")
            else:
                entry.add_css_class("error")
            prompt.set_body(description if valid else tr("SHA-256 是 64 位十六进制，或者留空"))

        description = tr("文件大小为 {size}。记录 SHA-256 后，每次加载都会核对。模型能读取选中的笔记，请只信任来源可靠的文件。",
                         size=uninstall.human_size(model.size))
        self._confirm(tr("信任「{name}」？", name=model.name), description, tr("信任"),
                      lambda value: self._check(row, model, value), entry)
        prompt = self.prompt
        entry.connect("changed", validate)
        entry.grab_focus()

    def _check(self, row, model, official):
        self.busy = True
        self.trust.set_sensitive(False)
        if self.remove_row:
            self.remove_row.set_sensitive(False)
        self._report(tr("正在核对模型文件…"))

        def finish(digest):
            if self.cancelled.is_set():
                return
            self.busy = False
            self.trust.set_sensitive(True)
            if self.remove_row:
                self.remove_row.set_sensitive(True)
            if self.model_page:
                self.model_page.refresh()
            if not digest:
                self._report(tr("没能信任这个模型"))
            elif official and digest != official:
                self._report(tr("SHA-256 和你贴的不一致，没有信任这个文件。"))
            else:
                try:
                    self.store.record(model.name, digest)
                except (OSError, ValueError):
                    self._report(tr("没能信任这个模型"))
                    return
                row.set_subtitle(tr("已记录校验值，点按可重新核对。"))
                if self.model_page:
                    self.model_page.refresh()
                self._report(tr("已记录校验值。"))

        def work():
            try:
                digest = sha256_file(model.path, cancelled=self.cancelled.is_set)
            except OSError:
                digest = None
            GLib.idle_add(finish, digest)

        Thread(target=work, daemon=True).start()

    def _ask_remove(self, *_):
        window = self.get_root()
        if self.busy or flatpak.inside() or self.cancelled.is_set():
            return
        if window.pending:
            self._report(tr("请先保存或放弃未保存的更改。"))
            return
        saved = settings.load()
        libraries = [saved.library, *saved.recent_libraries]
        root = getattr(window.session, "root", None)
        if root:
            libraries.append(str(root))
        items = uninstall.plan(libraries)
        if not any(not it.blocked for it in items):
            self._report(tr("没有要删的"))
            return
        lines = [tr("下面这些会一起删除。删掉的模型要重新下载才能再用，删完 Forest 会退出。")]
        lines.extend(f"{it.label} · {uninstall.human_size(it.size)}\n{it.path}" for it in items if not it.blocked)
        lines.extend([tr("不会动"), tr("笔记库")])
        lines.extend(f"{it.path} · {it.blocked}" for it in items if it.blocked)
        if self.image:
            lines.append(str(self.image))
        elif not uninstall.running_bundle():
            lines.extend(f"{label} · {detail}" for label, detail in uninstall.program_notes())

        def remove(_):
            if window.pending or flatpak.inside():
                return
            failed = uninstall.remove(items)
            result = Adw.AlertDialog(heading=tr("有几项没删掉") if failed else tr("已卸载"),
                                     body="\n".join(str(it.path) for it, _ in failed))
            result.add_response("close", tr("关闭"))
            app = window.get_application()
            result.connect("response", lambda *_: app.quit())
            self.prompt = result
            result.present(self)

        self._confirm(tr("卸载 Forest？"), "\n\n".join(lines), tr("卸载"), remove)

    def clear(self):
        if self.cancelled.is_set():
            return
        self.cancelled.set()
        if self.model_page:
            self.model_page.clear()
        if self.prompt:
            entry = self.prompt.get_extra_child()
            if entry:
                entry.set_text("")
            self.prompt.set_body("")
            self.prompt.set_heading("")
            self.prompt.force_close()
            self.prompt = None
        for row, _ in self.files:
            row.set_title("")
        self.files.clear()
