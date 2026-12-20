"""Flatpak libraries stay in the app's own data directory, never a portal mount."""
from pathlib import Path

from .. import flatpak
from ..i18n import tr


def root():
    if flatpak.app_id() != "io.github.jasonl111.Forest":
        raise PermissionError("Unknown Flatpak identity")
    # Do not derive the storage boundary from a user-settable XDG override.
    directory = flatpak.app_dir() / "data" / "libraries"
    if directory.resolve() != directory:
        raise PermissionError("Unexpected link in storage path")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def child(directory: Path, name: str):
    if not name or name.startswith(".") or "/" in name or "\x00" in name or name == "people":
        raise ValueError
    path = directory / name
    if path.is_symlink() or path.resolve() != path:
        raise PermissionError
    return path


def choose(parent, mode, token, done):
    """Return a direct child for open, a fresh folder, or a new backup file."""
    from gi.repository import Adw, Gtk, GObject, Pango
    from .library import button, dialog_body

    try:
        directory = root()
        folders = sorted(p.name for p in directory.iterdir()
                         if not p.name.startswith(".") and not p.is_symlink() and p.is_dir()
                         and p.name != "people" and any(p.iterdir())) if mode == "open" else []
    except (OSError, RuntimeError) as error:
        done(None, error)
        return

    title = {"open": tr("打开资料库…"), "save": tr("导出加密副本…")}.get(mode, tr("新建文件夹"))
    dialog = Adw.Dialog(title=title, content_width=420)
    body = dialog_body(dialog)
    body.append(Gtk.Label(label=tr("文件保存在应用数据目录。删除应用数据前，请先备份。"),
                          wrap=True, xalign=0))
    body.append(Gtk.Label(label=str(directory), selectable=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                          xalign=0, css_classes=["dim-label"]))
    fields = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
    body.append(fields)
    result = None

    def closed(*_):
        GObject.signal_handler_disconnect(token, cancel_id)
        if not token.is_cancelled():
            done(result, None)

    def accept(name):
        nonlocal result
        if token.is_cancelled():
            return
        try:
            if mode == "save" and name and not name.endswith(".forest"):
                name += ".forest"
            path = child(directory, name)
            if mode == "open":
                if not path.is_dir():
                    raise ValueError
            elif mode == "save":
                if path.exists():
                    raise ValueError
            else:
                path.mkdir(mode=0o700, exist_ok=True)
                if any(path.iterdir()):
                    raise ValueError
        except (OSError, ValueError, RuntimeError):
            error.set_visible(True)
            return
        result = path
        dialog.close()

    error = Gtk.Label(label=tr("无法使用这个名称。请选择其他名称。"), wrap=True,
                      visible=False, css_classes=["error"])
    body.append(error)
    if mode == "open":
        if not folders:
            body.append(Gtk.Label(label=tr("还没有资料库。请先新建或导入加密副本。"), wrap=True))
        for name in folders:
            row = Adw.ActionRow(title=name, use_markup=False, activatable=True)
            row.connect("activated", lambda _, value=name: accept(value))
            fields.append(row)
    else:
        entry = Adw.EntryRow(title=tr("文件名") if mode == "save" else tr("文件夹名称"),
                             activates_default=True)
        fields.append(entry)
        if mode == "save":
            entry.set_text("Forest.forest")
        submit = button(tr("保存") if mode == "save" else tr("创建"),
                        lambda: accept(entry.get_text().strip()), primary=True)
        body.append(submit)
        dialog.set_default_widget(submit)
        dialog.set_focus(entry)
    cancel_id = GObject.Object.connect(token, "cancelled", lambda *_: dialog.force_close())
    dialog.connect("closed", closed)
    dialog.present(parent)
