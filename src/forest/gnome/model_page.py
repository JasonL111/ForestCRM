"""Model management in the real library's preferences dialog."""
from threading import Event, Lock, Thread

from gi.repository import Adw, GLib, Gtk

from .. import settings, uninstall
from ..i18n import tr
from ..llm import download
from ..llm.models import UnknownModel
from .local_model import current_name, unload

# The existing downloader uses a fixed .part path per preset.
_download_slot = Lock()


class ModelPage(Adw.PreferencesPage):
    def __init__(self, dialog):
        super().__init__(name="models", icon_name="applications-system-symbolic")
        self.dialog = dialog
        self.job = None
        self.rows = {}
        self.context = Adw.PreferencesGroup()
        self.add(self.context)
        self.ctx = Adw.SpinRow.new_with_range(0, 262144, 512)
        self.ctx.set_numeric(True)
        self.ctx.set_update_policy(Gtk.SpinButtonUpdatePolicy.IF_VALID)
        self.ctx.set_value(settings.load().ctx)
        self.ctx.connect("notify::value", self._set_context)
        self.context.add(self.ctx)
        self.models = Adw.PreferencesGroup()
        self.add(self.models)
        self.refresh()
        dialog.connect("notify::visible-page", self._shown)

    def _shown(self, *_):
        if self.dialog.get_visible_page() == self and not self.dialog.cancelled.is_set():
            self.refresh()

    def _set_context(self, row, _):
        if self.dialog.cancelled.is_set():
            return
        saved = settings.load()
        value = int(row.get_value())
        if value == saved.ctx:
            return
        if 0 < value < 512:
            row.set_value(512)
            return
        old = saved.ctx
        saved.ctx = value
        if not self._save(saved):
            row.set_value(old)

    def _save(self, saved):
        try:
            settings.save(saved)
            unload()
        except (OSError, ValueError):
            self.dialog._report(tr("无法保存设置，已恢复原值。"))
            return False
        return True

    def refresh(self):
        self.set_title(tr("模型"))
        self.context.set_title(tr("上下文长度"))
        self.ctx.set_title(tr("词元"))
        self.ctx.set_subtitle(tr("0 使用模型默认值。"))
        self.models.set_title(tr("本地模型"))
        self.models.set_description(tr("点按已核对的模型进行选择。更改从下次提问起生效。关闭设置会取消下载。"))
        selected = current_name(settings.load())
        files = [m for m in self.dialog.store.list()
                 if not m.voice and not m.name.startswith(".") and m.name.isprintable()]
        for name in set(self.rows) - {m.name for m in files}:
            row, progress = self.rows.pop(name)
            self.models.remove(row)
            self.models.remove(progress)
        for model in files:
            name = model.name
            if name not in self.rows:
                row = Adw.ActionRow(title=model.label, use_markup=False)
                row.connect("activated", self._select, name)
                button = Gtk.Button(valign=Gtk.Align.CENTER)
                button.add_css_class("flat")
                button.connect("clicked", self._action, name)
                row.add_suffix(button)
                row.action_button = button
                progress = Gtk.ProgressBar(visible=False)
                self.models.add(row)
                self.models.add(progress)
                self.rows[name] = row, progress
            row, progress = self.rows[name]
            running = self.job is not None and self.job[0] == name
            row.set_activatable(bool(model.present and model.expected))
            size = uninstall.human_size(model.size if model.present else model.preset.size)
            if running:
                state, icon, action = tr("正在下载…"), "process-stop-symbolic", tr("取消下载 {name}", name=model.label)
            elif model.present:
                state = (tr("尚未信任") if not model.expected else
                         tr("当前模型") if name == selected else tr("点按选择"))
                icon, action = "user-trash-symbolic", tr("删除 {name}", name=model.label)
            else:
                state, icon, action = tr("未下载"), "folder-download-symbolic", tr("下载 {name}", name=model.label)
            row.set_subtitle(f"{state} · {size}")
            button = row.action_button
            button.set_icon_name(icon)
            button.set_tooltip_text(action)
            button.update_property([Gtk.AccessibleProperty.LABEL], [action])
            button.set_sensitive(running or (not self.job and not self.dialog.busy))
            progress.set_visible(running)
            progress.update_property([Gtk.AccessibleProperty.LABEL], [action])
        if self.dialog.remove_row:
            self.dialog.remove_row.set_sensitive(not self.job and not self.dialog.busy)
        self.dialog.trust.set_sensitive(not self.job and not self.dialog.busy)

    def _select(self, _, name):
        if self.dialog.cancelled.is_set():
            return
        model = self.dialog.store.get(name)
        if not model.present or not model.expected:
            self.dialog._report(tr("请先在设置的隐私页核对并信任这个文件。"))
            return
        saved = settings.load()
        saved.model = name
        if self._save(saved):
            self.refresh()
            self.dialog._report(tr("已选择本地模型。"))

    def _action(self, _, name):
        if self.dialog.cancelled.is_set() or self.dialog.busy:
            return
        if self.job:
            if self.job[0] == name:
                self.job[1].set()
            return
        model = self.dialog.store.get(name)
        if model.present:
            self.dialog._confirm(tr("删除 {label}？", label=model.label),
                                 tr("将删除本地模型文件和对应的信任记录。笔记不会改变。"),
                                 tr("删除"), lambda _: self._delete(name))
        elif model.preset:
            preset = model.preset
            self.dialog._confirm(tr("下载 {label}？", label=model.label),
                                 tr("从 Hugging Face 的 {repo} 下载 {size}，完成后核对 SHA-256。不会上传笔记。",
                                    repo=preset.repo.replace("/", "/\u200b").replace("-", "-\u200b"),
                                    size=uninstall.human_size(preset.size)),
                                 tr("下载"), lambda _: self._download(preset), destructive=False)

    def _delete(self, name):
        try:
            self.dialog.store.delete(name)
            unload()
        except (UnknownModel, OSError, ValueError):
            self.dialog._report(tr("无法删除模型文件。"))
            return
        saved = settings.load()
        if saved.model == name:
            saved.model = ""
            self._save(saved)
        for row, model in self.dialog.files.copy():
            if model.name == name:
                self.dialog.trust.remove(row)
                self.dialog.files.remove((row, model))
        self.refresh()
        self.dialog._report(tr("已删除模型文件。"))

    def _download(self, preset):
        if not _download_slot.acquire(blocking=False):
            self.dialog._report(tr("请等待上一次下载结束。"))
            return
        cancel = Event()
        self.job = preset.filename, cancel
        bar = self.rows[preset.filename][1]
        bar.set_fraction(0)
        self.refresh()
        self.dialog._report(tr("正在下载…"))
        directory = self.dialog.store.dir
        last = -1

        def update(fraction):
            if not cancel.is_set() and self.job == (preset.filename, cancel):
                bar.set_fraction(fraction)

        def progress(done, total):
            nonlocal last
            pct = 100 * done // total
            if pct != last:
                last = pct
                GLib.idle_add(update, done / total)

        def finish(ok):
            if self.dialog.cancelled.is_set():
                return
            self.job = None
            self.refresh()
            self.dialog._report(tr("下载并核对完成。") if ok else tr("已取消") if cancel.is_set()
                                else tr("下载失败。请检查网络、可用空间和文件校验。"))

        def worker():
            ok = False
            try:
                download.download(preset, directory, progress=progress, cancelled=cancel.is_set)
                ok = True
            except (OSError, download.DownloadError):
                pass
            finally:
                _download_slot.release()
                GLib.idle_add(finish, ok)

        Thread(target=worker, daemon=True).start()

    def clear(self):
        if self.job:
            self.job[1].set()
            self.job = None
        for row, bar in self.rows.values():
            row.set_title("")
            row.action_button.set_tooltip_text(None)
            for widget in (row.action_button, bar):
                widget.reset_property(Gtk.AccessibleProperty.LABEL)
        self.rows.clear()
