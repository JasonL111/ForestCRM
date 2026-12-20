"""Start forest:  python3 -m forest [--qt] [library-dir]"""

from __future__ import annotations

import datetime as dt
import os
import sys
from . import i18n
from .i18n import tr


def fixed_today() -> dt.date | None:
    """FOREST_TODAY=YYYY-MM-DD pins "today", for trying the reminders on the
    test library (whose dates are in 2027).  Ignored when malformed."""
    raw = os.environ.get("FOREST_TODAY", "")
    try:
        return dt.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    # First thing, before any note is read: no core dumps, not ptrace-able.
    from .harden import disable_core_dumps
    hardening = disable_core_dumps()

    force_qt = argv[1:2] == ["--qt"]
    if force_qt:
        argv.pop(1)
    # Legacy library arguments still belong to Qt. GTK only accepts
    # directories chosen by the user in the native folder picker.
    if (sys.platform == "linux" and len(argv) == 1 and not force_qt
            and os.environ.get("FOREST_UI") != "qt"):
        # On Plasma, accelerated GTK rendering can leave stale pixels after
        # layout changes and drop CJK strokes. Respect explicit renderer choices.
        desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").casefold().split(":")
        if "kde" in desktops or "plasma" in desktops:
            os.environ.setdefault("GSK_RENDERER", "cairo")
        return _gtk_main(argv[0], hardening)
    return _qt_main(argv, hardening)


def _gtk_main(program: str, hardening: dict[str, bool]) -> int:
    from .harden import private_diagnostics, ptrace_restricted
    private_diagnostics(qt=False)
    from . import bundle
    if bundle.active():
        bundle.prepare_gtk()
    i18n.use_saved_setting()
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw
        if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 7):
            raise ImportError
    except (ImportError, ValueError):
        print(tr("需要 PyGObject、GTK 4 和 libadwaita 1.7 或更高版本。可用 --qt 启动 Qt 版。"),
              file=sys.stderr)
        return 1

    # Do not launch a second toolkit or reopen a saved library on GTK errors.
    from .gnome.library import run_application
    warning = ""
    if not all(hardening.values()):
        warning = tr("没能完全关闭核心转储")
    elif not ptrace_restricted():
        warning = tr("无法确认系统限制了进程调试，同一账号下的程序可能读取模型内存。")
    return run_application(program, warning=warning)


def _qt_main(argv: list[str], hardening: dict[str, bool]) -> int:
    from .harden import private_diagnostics, ptrace_restricted
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        i18n.use_saved_setting()
        print(tr("Qt 版需要 PySide6。"), file=sys.stderr)
        return 1
    private_diagnostics()

    from . import settings as settings_mod
    from .gui import pickers, theme
    from .gui.main_window import MainWindow

    pickers.configure()
    app = QApplication(argv)
    app.setApplicationName("forest")
    app.setApplicationDisplayName("Forest")
    from . import bundle, flatpak
    # Inside Flatpak the desktop file (and the Wayland app id) is the app id.
    app.setDesktopFileName(flatpak.app_id() or "forest")

    from .gui.app_icon import window_icon
    bundle.refresh_menu_name()
    bundle.refresh_menu_icon()
    app.setWindowIcon(window_icon(flatpak.app_id() or "forest", appimage=bundle.appimage() is not None))
    s = settings_mod.load()
    i18n.set_language(i18n.resolve(s.ui_language))
    theme.install(app, s.chinese_font)
    pinned = fixed_today()
    win = MainWindow(s, today=(lambda: pinned) if pinned else dt.date.today)
    if not all(hardening.values()):
        win.notify(tr("没能完全关闭核心转储"), 15000, warning=True)
    elif not ptrace_restricted():
        win.notify(tr("无法确认系统限制了进程调试，同一账号下的程序可能读取模型内存。"), 15000, warning=True)
    elif pinned:
        win.notify(tr("「今天」固定为 {date}", date=pinned.isoformat()), 15000)
    target = argv[1] if len(argv) > 1 else s.library
    if target:
        win.open_library(target, at_launch=len(argv) <= 1)
    win.show()
    code = app.exec()
    if win.restart_command:
        # 设置 › 界面语言 › 现在重启: the window closed like a quit; start again.
        from . import relaunch
        # A language-change restart drops --qt and any library argument.
        os.environ["FOREST_UI"] = "qt"
        try:
            relaunch.restart(win.restart_command)
        except OSError:
            win.prompter.language_restart_failed(None, i18n.resolve(win.settings.ui_language))
    return code


if __name__ == "__main__":
    sys.exit(main())
