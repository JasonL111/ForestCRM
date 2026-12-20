"""Capture the G14 HIG review matrix of the GNOME preview with fictional data.

Run once per language and colour scheme, for example:

    FOREST_GNOME_SCREENSHOT_DIR=shots FOREST_HIG_LANG=zh FOREST_HIG_SCHEME=dark \
    LANGUAGE=zh_CN PYTHONPATH=src GSK_RENDERER=cairo GDK_BACKEND=x11 \
    GSETTINGS_BACKEND=memory xvfb-run -a dbus-run-session -- \
    /usr/bin/python3 -B tests/gnome_hig_capture.py

It only drives the existing preview and writes PNG files; it changes no
product code, touches no library on disk and opens no network connection.
Xvfb renders with the cairo renderer, so these images are review material,
not a GNOME Wayland or Orca sign-off.
"""
import os
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from subprocess import run
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkX11", "4.0")
from gi.repository import Adw, GdkX11, Gio, GLib, Gtk  # noqa: E402

from forest import important_dates, settings  # noqa: E402
from forest.gnome.profile import Profile  # noqa: E402
from forest.gnome.window import ForestWindow  # noqa: E402
from forest.llm import prompts  # noqa: E402

LANG = os.environ.get("FOREST_HIG_LANG", "en")
SCHEME = os.environ.get("FOREST_HIG_SCHEME", "light")
OUT = Path(os.environ.get("FOREST_GNOME_SCREENSHOT_DIR", "gnome-hig-shots"))
DAY = date(2027, 3, 12)
SIZES = {"wide": (960, 680), "narrow": (360, 640), "min": (360, 294)}
# Optional larger text, e.g. FOREST_HIG_TEXT_SCALE=1.5 for the 150% check.
TEXT_SCALE = float(os.environ.get("FOREST_HIG_TEXT_SCALE", "1"))
TAG = f"-text{round(TEXT_SCALE * 100)}" if TEXT_SCALE != 1 else ""


@dataclass(frozen=True)
class Contact:
    key: str
    name: str
    subtitle: str


DATA = {
    "en": dict(
        contacts=[("a", "Alex Rivera", "Community organizer"), ("b", "Mina Park", "Product designer"),
                  ("c", "Renée Dubois", "Photographer"), ("d", "Jordan Kim", "Archivist"),
                  ("e", "Sam Okafor", "Illustrator"), ("f", "Tessa Morrow", "Librarian")],
        note="## Latest conversation\n\nMet at the neighborhood plant swap. Alex is helping the "
             "library start a seed exchange this spring.\n\n## Follow-up\n\nSend the volunteer "
             "roster after Thursday’s meeting and ask which herbs they still need.",
        edit=" Also ask about the spring planting plan.",
        basic=(("Residence", "River District"), ("Email", "alex@example.invalid")),
        other=(("How you met", "Neighborhood plant swap"),),
        today=("Confirm volunteers for the seed swap", "Send the workshop date", "Design workshop"),
        question="What should I follow up on before Friday?",
        search="zzz",
    ),
    "zh": dict(
        contacts=[("a", "林燕", "园艺志愿者"), ("b", "王晓明", "产品设计师"),
                  ("c", "欧阳思远", "城市档案与社区口述历史资料整理志愿者协作小组"),
                  ("d", "Renée Dubois", "摄影师"), ("e", "陈一", "图书馆员"), ("f", "周可", "陶艺师")],
        note="## 最近一次聊天\n\n在社区换苗会上认识。她在帮图书馆筹办春季种子交换。\n\n"
             "## 跟进\n\n周四开完会后把志愿者名单发给她，再问问还缺哪些香草。",
        edit="另外问问春季种植计划。",
        basic=(("Residence", "北京市海淀区"), ("Email", "lin@example.invalid")),
        other=(("How you met", "社区换苗会"),),
        today=("确认换种会的志愿者", "发送工作坊日期", "设计工作坊"),
        question="周五前我该跟进哪些事？",
        search="不存在",
    ),
}[LANG]


class Session:
    def __init__(self, *, empty_today=False, empty=False, unavailable=False):
        self.locked = False
        self.empty_today = empty_today
        self.empty = empty
        self.unavailable = unavailable
        self.notes = {key: "" for key, *_ in DATA["contacts"]}
        self.notes["a"] = DATA["note"]

    def contacts(self):
        if self.unavailable:
            raise OSError
        return [] if self.empty else [Contact(*row) for row in DATA["contacts"]]

    def load(self, key):
        return self.notes[key]

    def save(self, key, text):
        raise AssertionError("the capture run never saves")

    def lock(self):
        self.locked = True

    def profile(self, key, day):
        seed = important_dates.ImportantDate.decode('["Seed swap", "2027-04-17", "yearly", 7]')
        return Profile(basic=DATA["basic"], important=(seed,) if seed else (), other=DATA["other"])

    def today(self, day, _due):
        if self.unavailable:
            raise OSError
        if self.empty_today:
            return SimpleNamespace(empty=lambda: True, contacts=[], tasks=[], upcoming=[],
                                   quiet=[], recent=[], bad_fields=[])
        names = DATA["contacts"]
        first = SimpleNamespace(name=names[0][1], stem="a")
        second = SimpleNamespace(name=names[1][1], stem="b")
        reason, task, event = DATA["today"]
        return SimpleNamespace(
            empty=lambda: False,
            contacts=[SimpleNamespace(person=first, date=day, reason=reason)],
            tasks=[(second, SimpleNamespace(title=task, due=day + timedelta(days=1)))],
            upcoming=[SimpleNamespace(person=second, title=event, kind="date",
                                      date=day + timedelta(days=4))],
            quiet=[], recent=[], bad_fields=[])


def settle(seconds=0.4):
    deadline = monotonic() + seconds
    context = GLib.MainContext.default()
    while monotonic() < deadline:
        while context.pending() and monotonic() < deadline:
            context.iteration(False)
        sleep(0.01)


def shot(window, name, *, screen=False):
    OUT.mkdir(parents=True, exist_ok=True)
    settle()
    if name.startswith("shortcuts-"):
        window = next((w for w in Gtk.Window.list_toplevels()
                       if w.get_transient_for() == window and w.get_mapped()), window)
    target = OUT / f"{name}{TAG}-{LANG}-{SCHEME}.png"
    if screen:
        # Popovers are separate X11 surfaces; grab the screen area of the
        # window instead. Without a window manager the window sits at 0,0.
        surface = window.get_surface()
        popup = next(b.get_popover().get_surface() for b in window.menus if b.get_mapped())
        width = max(surface.get_width(), popup.get_position_x() + popup.get_width())
        height = max(surface.get_height(), popup.get_position_y() + popup.get_height())
        crop = f"{width}x{height}+0+0"
        run(["import", "-window", "root", "-crop", crop, str(target)], check=True)
        return
    xid = GdkX11.X11Surface.get_xid(window.get_surface())
    run(["import", "-window", hex(xid), str(target)], check=True)


def contacts_notes(w):
    w.list.emit("row-activated", w.rows[0])
    w.contact_views.set_visible_child_name("notes")


def contacts_profile(w):
    w.list.emit("row-activated", w.rows[0])
    assert w.contact_views.get_visible_child_name() == "profile"


def contacts_edit(w):
    contacts_notes(w)
    w.lookup_action("edit").activate(None)
    buffer = w.editor.get_buffer()
    buffer.insert(buffer.get_end_iter(), DATA["edit"])


def contacts_discard(w):
    contacts_edit(w)
    settle()
    w.lookup_action("cancel-edit").activate(None)


def contacts_search(w):
    w.lookup_action("search").activate(None)
    w.search.set_text(DATA["search"])
    w._filter()


def contacts_locked(w):
    contacts_notes(w)
    w._lock()


def today(w):
    w.views.set_visible_child_name("today")


def assistant(w):
    w.views.set_visible_child_name("assistant")
    a = w.assistant_preview
    a.change_reference("Mina Park", True)  # fixed fictional list in the preview
    a.question.get_buffer().set_text(DATA["question"])


def assistant_running(w):
    assistant(w)
    w.assistant_preview.start()


def assistant_result(w):
    assistant_running(w)
    settle(1.5)


def assistant_missing_reference(w):
    w.views.set_visible_child_name("assistant")
    a = w.assistant_preview
    a.mode.set_selected(prompts.TASKS.index(prompts.ASK))
    a.start()
    settle(1.2)


def capture_compose(w):
    w.views.set_visible_child_name("capture")
    w.capture_preview.load_sample()


def capture_review(w):
    capture_compose(w)
    w.capture_preview.review()


def menu(w):
    next(button for button in w.menus if button.get_mapped()).popup()


def preferences(w):
    w.lookup_action("preferences").activate(None)


def preferences_page(w, page):
    preferences(w)
    w.preferences.set_visible_page(getattr(w.preferences, page))


STATES = [
    ("menu", menu, {}),
    ("contacts-empty", lambda w: None, {"empty": True}),
    ("contacts-error", lambda w: None, {"unavailable": True}),
    ("contacts-start", lambda w: None, {}),
    ("contacts-notes", contacts_notes, {}),
    ("contacts-profile", contacts_profile, {}),
    ("contacts-edit", contacts_edit, {}),
    ("contacts-close-alert", lambda w: (contacts_edit(w), w.close()), {}),
    ("contacts-discard-alert", contacts_discard, {}),
    ("contacts-search-empty", contacts_search, {}),
    ("contacts-locked", contacts_locked, {}),
    ("today", today, {}),
    ("today-empty", today, {"empty_today": True}),
    ("today-error", today, {"unavailable": True}),
    ("assistant", assistant, {}),
    ("assistant-running", assistant_running, {}),
    ("assistant-result", assistant_result, {}),
    ("assistant-missing-reference", assistant_missing_reference, {}),
    ("capture-empty", lambda w: w.views.set_visible_child_name("capture"), {}),
    ("capture", capture_compose, {}),
    ("capture-review", capture_review, {}),
    ("about", lambda w: w.lookup_action("about").activate(None), {}),
    ("shortcuts", lambda w: w.lookup_action("shortcuts").activate(None), {}),
    ("preferences", preferences, {}),
    ("preferences-reminders", lambda w: preferences_page(w, "reminders"), {}),
    ("preferences-privacy", lambda w: preferences_page(w, "privacy"), {}),
]


def main():
    # A C.UTF-8 LC_ALL overrides LANGUAGE in both gettext and Forest.
    os.environ.pop("LC_ALL", None)
    os.environ["LANGUAGE"] = "zh_CN" if LANG == "zh" else "en_US"
    Adw.init()
    Adw.StyleManager.get_default().set_color_scheme(
        Adw.ColorScheme.FORCE_DARK if SCHEME == "dark" else Adw.ColorScheme.FORCE_LIGHT)
    app = Adw.Application(application_id="io.github.jasonl111.Forest.HigCapture",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    # GNOME's default title buttons. Xvfb otherwise falls back to GTK's
    # minimize/maximize/close layout, which crowds narrow header bars.
    gtk_settings = Gtk.Settings.get_default()
    gtk_settings.set_property("gtk-decoration-layout", "appmenu:close")
    if TEXT_SCALE != 1:
        # Only this Xvfb process; mirrors the existing 150% smoke checks.
        dpi = gtk_settings.get_property("gtk-xft-dpi")
        gtk_settings.set_property("gtk-xft-dpi", round((dpi if dpi > 0 else 96 * 1024) * TEXT_SCALE))
    sizes = {k: v for k, v in SIZES.items()
             if k in os.environ.get("FOREST_HIG_SIZES", ",".join(SIZES)).split(",")}
    only = set(filter(None, os.environ.get("FOREST_HIG_ONLY", "").split(",")))
    for size, (width, height) in sizes.items():
        for name, setup, options in STATES:
            if only and name not in only:
                continue
            with patch.object(settings, "load", return_value=settings.Settings(ui_language=LANG)):
                window = ForestWindow(app, Session(**options), today=lambda: DAY)
            window.set_default_size(width, height)
            window.present()
            settle(0.6)
            try:
                setup(window)
                shot(window, f"{name}-{size}", screen=name == "menu")
            finally:
                for child in Gtk.Window.list_toplevels():
                    if child.get_transient_for() == window:
                        child.destroy()
                window.pending.clear()
                window.destroy()
                settle(0.2)
    app.quit()


if __name__ == "__main__":
    main()
