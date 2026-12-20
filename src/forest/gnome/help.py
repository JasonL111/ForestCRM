"""Primary menu and keyboard help for the GNOME preview."""
from html import escape
from pathlib import Path
from xml.etree import ElementTree

from gi.repository import Adw, Gio, GLib, Gtk

from .file_dialog import requires_portal

from .. import __version__
from ..i18n import language, tr

SITE = "https://github.com/JasonL111/ForestCRM"
PAGES = ("contacts", "today", "assistant", "capture")
ACCELS = {
    "search": "<Primary>f",
    "edit": "<Primary>e",
    "save": "<Primary>s",
    "lock": "<Primary>l",
    "preferences": "<Primary>comma",
    "shortcuts": "<Primary>question",
    "about": "<Primary>F1",
    "menu": "F10",
    "close": "<Primary>w",
    "quit": "<Primary>q",
    **{name: f"<Alt>{i}" for i, name in enumerate(PAGES, 1)},
}


def password_label(session):
    return tr("修改加密库密码…") if session.is_private else tr("复制到新的加密库…")


def translate_menu(button, session=None):
    menu = Gio.Menu()
    library = Gio.Menu()
    library.append(tr("锁定资料库"), "win.lock")
    if session is not None:
        library.append(password_label(session), "win.password")
        library.append(tr("关闭资料库"), "win.leave")
    menu.append_section(None, library)
    if session is not None:
        from .transfers import commands
        data = Gio.Menu()
        for name, label, _ in commands(session.is_private):
            data.append(label, "win." + name)
        menu.append_section(None, data)
    general = Gio.Menu()
    general.append(tr("设置"), "win.preferences")
    general.append(tr("键盘快捷键"), "win.shortcuts")
    general.append(tr("关于 Forest"), "win.about")
    menu.append_section(None, general)
    button.set_menu_model(menu)
    button.set_tooltip_text(tr("主菜单"))
    button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                           [tr("主菜单"), tr("按 F10 打开主菜单")])


def shortcut_groups(session=None):
    close = tr("关闭窗口") if session is None else tr("关闭资料库")
    extra = ()
    contact_groups = ()
    if session is not None:
        from .transfers import commands
        from . import activity, lifecycle, followups
        contact_groups = (
            (tr("联系人快捷键"), (
                *((label, key) for _, label, key in lifecycle.commands()),
                (tr("联系人快捷键"), "<Primary>k"),
                *lifecycle.trash_commands(),
            )),
            (tr("动态快捷键"), (
                *((label, key) for _, label, key in activity.commands()),
                (tr("编辑往来"), "Return"), (tr("删除往来"), "Delete"),
            )),
            (tr("跟进快捷键"), (
                *((label, key) for _, label, key in followups.commands()),
                (tr("标记完成"), "space"), (tr("删除"), "Delete"), (tr("延期"), "<Alt>p"),
                (tr("今日完成"), "<Alt>c"), (tr("打开联系人"), "Return"),
            )),
            (tr("资料快捷键"), (
                (tr("添加资料"), "<Alt>f"), (tr("添加重要日期"), "<Alt>d"),
                (tr("更换头像"), "<Alt>a"), (tr("移除头像"), "<Alt>x"),
                (tr("还原为已存版本"), "<Alt>r"), (tr("撤销删除"), "<Alt>z"),
                (tr("资料快捷键"), "<Alt>k"),
            )),
        )
        extra = ((password_label(session), "<Primary><Shift>p"),
                 *((label, "<Primary>" + key) for _, label, key in commands(session.is_private)))
    return (
        (tr("常规"), (
            (tr("主菜单"), ACCELS["menu"]),
            (tr("设置"), ACCELS["preferences"]),
            (tr("键盘快捷键"), ACCELS["shortcuts"]),
            (tr("关于 Forest"), ACCELS["about"]),
            (close, ACCELS["close"]),
            *extra,
            (tr("退出"), ACCELS["quit"]),
        )),
        (tr("切换页面"), (
            (tr("返回上一页"), "<Alt>Left"),
            (tr("联系人"), ACCELS["contacts"]),
            (tr("今日"), ACCELS["today"]),
            (tr("助手"), ACCELS["assistant"]),
            (tr("速记"), ACCELS["capture"]),
        )),
        (tr("联系人"), (
            (tr("查找联系人"), ACCELS["search"]),
            (tr("编辑笔记"), ACCELS["edit"]),
            (tr("清除搜索"), "Escape"),
            (tr("保存"), ACCELS["save"]),
            (tr("取消编辑"), "Escape"),
            (tr("锁定资料库"), ACCELS["lock"]),
        )),
        *contact_groups,
        (tr("助手") if session else tr("助手示例"), (
            (tr("提问"), "<Primary>Return"),
            (tr("选择引用"), "<Primary>at"),
            *(((tr("写邮件"), "<Primary><Shift>m"),) if session else ()),
            (tr("停止或返回"), "Escape"),
        )),
        (tr("速记"), (
            (tr("整理建议"), "<Primary>Return"),
            (tr("准备、开始或完成听写"), "<Primary>d"),
            (tr("确认写入所选建议"), "<Primary>Return"),
            (tr("停止或返回"), "Escape"),
        )) if session is not None else (tr("速记示例"), (
            (tr("查看建议"), "<Primary>Return"),
            (tr("返回草稿"), "Escape"),
        )),
    )


def shortcuts(parent):
    groups = shortcut_groups(parent.session if parent.library_flow else None)
    if hasattr(Adw, "ShortcutsDialog"):
        dialog = Adw.ShortcutsDialog()
        for title, rows in groups:
            section = Adw.ShortcutsSection(title=title)
            for label, accel in rows:
                section.add(Adw.ShortcutsItem(title=label, accelerator=accel))
            dialog.add(section)
        dialog.present(parent)
        return

    # GTK 4.14 / libadwaita 1.5–1.7 have no Adw.ShortcutsDialog.
    # The legacy two-column window cannot shrink to a phone viewport.
    if parent.get_width() < 760 or parent.get_height() < 600:
        dialog = Adw.PreferencesDialog(title=tr("快捷键"), search_enabled=False)
        page = Adw.PreferencesPage()
        dialog.add(page)
        for title, rows in groups:
            group = Adw.PreferencesGroup(title=title)
            for label, accel in rows:
                row = Adw.ActionRow(title=label, title_lines=0)
                row.add_suffix(Gtk.ShortcutLabel(accelerator=accel))
                group.add(row)
            page.add(group)
        dialog.present(parent)
        return

    window = Gtk.ShortcutsWindow(transient_for=parent, modal=True, destroy_with_parent=True,
                                 title=tr("键盘快捷键"))
    section = Gtk.ShortcutsSection(section_name="forest", title=tr("键盘快捷键"))
    for title, rows in groups:
        group = Gtk.ShortcutsGroup(title=title)
        for label, accel in rows:
            group.add_shortcut(Gtk.ShortcutsShortcut(title=label, accelerator=accel))
        section.add_group(group)
    window.add_section(section)
    window.present()


def release_notes():
    # Prefer the preview's installed component. In a checkout only the main
    # component currently contains releases. Never fetch metadata online.
    root = Path(__file__).resolve().parents[3] / "flatpak"
    for path in (Path("/app/share/metainfo/io.github.jasonl111.Forest.Preview.metainfo.xml"),
                 root / "io.github.jasonl111.Forest.Preview.metainfo.xml",
                 root / "io.github.jasonl111.Forest.metainfo.xml"):
        try:
            release = ElementTree.parse(path).find("releases/release")
        except (OSError, ElementTree.ParseError):
            continue
        if release is None:
            continue
        paragraphs = []
        for p in release.findall("description/p"):
            lang = p.get("{http://www.w3.org/XML/1998/namespace}lang", "en")
            text = " ".join("".join(p.itertext()).split())
            if lang.startswith(language()):
                paragraphs.append(text)
            elif language() == "zh" and text == "First Flatpak release.":
                paragraphs.append(tr("首次发布 Flatpak 版本。"))
        if paragraphs:
            return release.get("version", ""), "".join(f"<p>{escape(p)}</p>" for p in paragraphs)
    return "", ""


def _open_link(dialog, uri):
    # Only handle the two fixed project URLs. Keep any other About links
    # (such as license links) on libadwaita's standard path.
    if uri not in (SITE, SITE + "/issues"):
        return False

    def failed():
        if not dialog.get_mapped():
            return
        alert = Adw.AlertDialog(heading=tr("无法打开浏览器"), body=uri)
        alert.add_response("close", tr("关闭"))
        alert.add_response("copy", tr("复制链接"))
        alert.set_close_response("close")
        alert.set_default_response("copy")

        def respond(_, response):
            if response == "copy":
                dialog.get_clipboard().set(uri)

        alert.connect("response", respond)
        alert.present(dialog)

    def finished(launcher, result):
        try:
            if not launcher.launch_finish(result):
                failed()
        except GLib.Error as error:
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                failed()

    try:
        if requires_portal():
            Gtk.UriLauncher.new(uri).launch(dialog.get_root(), None, finished)
        else:
            browser = Gio.AppInfo.get_default_for_uri_scheme("https")
            if not browser or not browser.launch_uris([uri], dialog.get_display().get_app_launch_context()):
                failed()
    except GLib.Error:
        failed()
    return True


def about(parent):
    preview = not parent.library_flow or parent.library_flow.preview
    icon = "io.github.jasonl111.Forest.Preview" if preview else "forest"
    if not Gtk.IconTheme.get_for_display(parent.get_display()).has_icon(icon):
        icon = "forest-preview-contacts-symbolic"
    dialog = Adw.AboutDialog(
        application_name="Forest", application_icon=icon,
        developer_name="JasonL111", developers=["JasonL111"], version=__version__,
        license_type=Gtk.License.AGPL_3_0, website=SITE, issue_url=SITE + "/issues",
        comments=tr("Forest GNOME 预览版（示例数据）") if not parent.library_flow else tr("离线联系人笔记"),
    )
    dialog.connect("activate-link", _open_link)
    dialog.add_acknowledgement_section(tr("致谢"), ["GNOME", "GTK", "libadwaita"])
    version, notes = release_notes() if preview else ("", "")
    if notes:
        dialog.set_release_notes_version(version)
        dialog.set_release_notes(notes)
    dialog.present(parent)
