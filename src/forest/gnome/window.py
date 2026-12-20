"""Opt-in, native GNOME view for the first Forest contact slice."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Protocol

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from .. import settings
from .help import ACCELS, PAGES, about, shortcuts, translate_menu
from ..i18n import EN_, language, resolve, set_language, tr
from .lifecycle import ContactActions
from .accessibility import announce
from .today_view import TodayView
from .navigation import StatusPanel, describe_row, editor_card
from .assistant_preview import AssistantPreview
from .capture_filing import Filing
from .capture_preview import CapturePreview
from .preferences import LANGUAGE_VALUES, PreviewPreferences
from .profile_view import ProfileView
from .note_typography import note_attributes
from .profile_editor import ProfileEditor


class Contact(Protocol):
    key: str
    name: str
    subtitle: str


class Session(Protocol):
    def contacts(self) -> Iterable[Contact]: ...
    def load(self, key: str) -> str: ...
    def save(self, key: str, text: str) -> None: ...
    def lock(self) -> None: ...


_SIDEBAR_SP = 280


def _size_header_column(column, *_):
    width = Adw.length_unit_to_px(Adw.LengthUnit.SP, _SIDEBAR_SP, column.get_settings())
    column.set_size_request(round(width), -1)


class ForestWindow(Adw.ApplicationWindow):
    """The window owns widgets and transient editing state, never file paths."""

    def __init__(self, app: Adw.Application, session: Session, *, today=date.today, library_flow=None) -> None:
        super().__init__(application=app, title="Forest", default_width=960, default_height=680)
        self.set_size_request(360, 294)
        self.session = session
        self.library_flow = library_flow
        self.contacts_ui = None
        self.key: str | None = None
        self.locked = False
        self.read_failed = False
        self.search_opening = False
        self.saved = ""
        self.editing = False
        self.rows: list[Gtk.ListBoxRow] = []
        self.pending: dict[str, str] = {}

        self.overlay = Adw.ToastOverlay()
        self.set_content(self.overlay)
        self.split = Adw.NavigationSplitView(min_sidebar_width=_SIDEBAR_SP, max_sidebar_width=_SIDEBAR_SP)
        self.clock = today
        saved = settings.load()
        self.due_days = min(saved.due_days, 365)
        self.language = LANGUAGE_VALUES.index(saved.ui_language)
        set_language(resolve(saved.ui_language))
        self.preferences = None
        self.menus = []
        self.page_headers = {}
        self.icon_theme = Gtk.IconTheme.get_for_display(self.get_display())
        icon_path = str(Path(__file__).with_name("icons"))
        if icon_path not in self.icon_theme.get_search_path():
            self.icon_theme.add_search_path(icon_path)
        self.views = Adw.ViewStack(vexpand=True)
        self.views.add_titled_with_icon(self.split, "contacts", tr("联系人"),
                                       "forest-preview-contacts-symbolic")
        chrome = Adw.ToolbarView()
        chrome.set_content(self.views)
        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.views)
        chrome.add_bottom_bar(self.switcher_bar)
        self.overlay.set_child(chrome)
        # Allow for all three window controls, the edit slot and four
        # unabridged English labels before moving navigation to the bottom.
        breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 940sp"))
        breakpoint.add_setter(self.split, "collapsed", True)
        breakpoint.add_setter(self.switcher_bar, "reveal", True)
        self.add_breakpoint(breakpoint)

        list_view = Adw.ToolbarView()
        self.list_header = Adw.HeaderBar(title_widget=Adw.WindowTitle())
        self.list_header.pack_end(self._app_menu())
        list_view.add_top_bar(self.list_header)
        self.sidebar = Adw.NavigationPage.new(list_view, tr("联系人"))
        self.split.set_sidebar(self.sidebar)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        list_view.set_content(side)
        self.search = Gtk.SearchEntry(margin_start=8,
                                      margin_end=8, margin_top=4, margin_bottom=4)
        self.search.connect("search-started", self._start_typing)
        self.search.connect("search-changed", lambda *_: self._filter())
        self.search.connect("stop-search", lambda *_: self._close_search())
        self.search.connect("activate", self._activate_search_match)
        side.append(self.search)
        self.scan_warning = Adw.Banner()
        self.scan_warning.connect("button-clicked", lambda *_: self.reload_contacts())
        side.append(self.scan_warning)
        self.sidebar_stack = Gtk.Stack(vexpand=True)
        side.append(self.sidebar_stack)
        scrolling = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.sidebar_stack.add_named(scrolling, "contacts")
        self.list_status = Adw.StatusPage()
        self.list_status.add_css_class("compact")
        self.clear_search = Gtk.Button(halign=Gtk.Align.CENTER)
        self.clear_search.connect("clicked", lambda *_: self._close_search())
        self.list_status.set_child(self.clear_search)
        self.list_panel = StatusPanel(self.list_status)
        self.sidebar_stack.add_named(self.list_panel.view, "status")
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE,
                                margin_start=8, margin_end=8, margin_top=6, margin_bottom=8)
        self.list.add_css_class("navigation-sidebar")
        self.list.connect("row-activated", self._activate)
        scrolling.set_child(self.list)
        self.search.set_key_capture_widget(self.list)
        if hasattr(session, "create_contact"):
            self.new_contact = Gtk.Button(icon_name="list-add-symbolic", action_name="win.new-contact")
            self.list_header.pack_start(self.new_contact)
            self.create_first = Gtk.Button(action_name="win.new-contact", halign=Gtk.Align.CENTER,
                                           css_classes=["pill", "suggested-action"])

        detail = Adw.ToolbarView()
        self.detail_header = detail_header = Adw.HeaderBar()
        self.heading = Adw.WindowTitle()
        self.detail_switcher = Adw.ViewSwitcher(stack=self.views, policy=Adw.ViewSwitcherPolicy.WIDE)
        detail_header.set_title_widget(self.detail_switcher)
        self.save_button = Gtk.Button(action_name="win.save")
        self.save_button.add_css_class("suggested-action")
        self.save_button.set_visible(False)
        detail_header.pack_end(self.save_button)
        self.edit_button = Gtk.Button(action_name="win.edit",
                                      icon_name="document-edit-symbolic")
        # Keep the note action accessible even halfway through a long note.
        # The empty stack child reserves its natural width without a focus target.
        self.edit_slot = Gtk.Stack()
        self.edit_slot.add_named(Gtk.Box(), "empty")
        self.edit_slot.add_named(self.edit_button, "edit")
        self.header_action_width = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.header_action_width.add_widget(self.edit_slot)
        detail_header.pack_end(self.edit_slot)
        self.cancel_button = Gtk.Button(action_name="win.cancel-edit", visible=False)
        detail_header.pack_start(self.cancel_button)
        detail.add_top_bar(detail_header)
        self.detail = Adw.NavigationPage.new(detail, tr("联系人详情"))
        self.split.set_content(self.detail)

        self.stack = Gtk.Stack()
        detail.set_content(self.stack)
        self.status = Adw.StatusPage(icon_name="system-users-symbolic", title=tr("选择一位联系人"),
                                     description=tr("选择联系人，查看资料和笔记。"))
        self.stack.add_named(StatusPanel(self.status).view, "status")
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.stack.add_named(scroll, "note")
        self.note_scroll = scroll.get_vadjustment()
        self.read_offset = 0
        clamp = Adw.Clamp(maximum_size=640, tightening_threshold=540)
        scroll.set_child(clamp)
        note = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20,
                         margin_start=24, margin_end=24, margin_top=24, margin_bottom=24)
        breakpoint.add_setter(note, "margin-start", 18)
        breakpoint.add_setter(note, "margin-end", 18)
        breakpoint.add_setter(note, "margin-top", 20)
        clamp.set_child(note)
        identity = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.identity_avatar = Adw.Avatar(size=56, show_initials=True, valign=Gtk.Align.CENTER)
        identity.append(self.identity_avatar)
        identity_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                                valign=Gtk.Align.CENTER, hexpand=True)
        self.identity_name = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.identity_name.add_css_class("title-1")
        self.identity_subtitle = Gtk.Label(xalign=0, wrap=True,
                                           wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.identity_subtitle.add_css_class("dim-label")
        identity_text.append(self.identity_name)
        identity_text.append(self.identity_subtitle)
        identity.append(identity_text)
        header = Adw.WrapBox(child_spacing=16, line_spacing=12,
                             justify=Adw.JustifyMode.FILL, justify_last_line=True,
                             wrap_policy=Adw.WrapPolicy.NATURAL)
        identity.set_hexpand(True)
        header.append(identity)
        note.append(header)
        # Size to the active section: an unmapped Notes page must not
        # impose its width on Profile at larger system text sizes.
        self.contact_views = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, vexpand=True)
        self.contact_switcher = Adw.ToggleGroup(homogeneous=True)
        for section in ("profile", "notes"):
            self.contact_switcher.add(Adw.Toggle(name=section))
        note.append(self.contact_switcher)
        note.append(self.contact_views)
        notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.profile_view = ProfileView()
        profile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        profile.append(self.profile_view)
        self.contact_views.add_titled(profile, "profile", tr("资料"))
        self.contact_views.add_titled(notes, "notes", tr("笔记"))
        self.contact_views.connect("notify::visible-child-name", self._contact_view_changed)
        self.contact_switcher.bind_property("active-name", self.contact_views, "visible-child-name",
                                            GObject.BindingFlags.BIDIRECTIONAL)
        self.profile_editor = ProfileEditor(self)
        identity.append(self.profile_editor.tools)
        self.note_stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, vexpand=True)
        self.followups = None
        self.activity = None
        if hasattr(session, "_profile_person"):
            from .activity import Activity
            self.activity = Activity(self, app)
            header.append(self.activity)
            profile.append(self.activity.history)
            from .followups import FollowUps
            self.followups = FollowUps(self, app)
            profile.append(self.followups)
        notes.append(self.note_stack)
        self.reader = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                selectable=True, yalign=0, valign=Gtk.Align.START)
        # GtkLabel draws an insertion caret on focus even when read-only.
        # Give keyboard focus to the reading pane and keep native selection.
        self.reader.set_can_focus(False)
        self.reader.set_hexpand(True)
        reading = self.reading = Gtk.Box(focusable=True)
        reading.append(self.reader)
        click = Gtk.GestureClick()
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._focus_reading_at_pointer)
        reading.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._reading_key_pressed)
        reading.add_controller(keys)
        self.note_stack.add_named(reading, "read")
        self.editor = Gtk.TextView(accepts_tab=False, wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12,
                                   bottom_margin=12, left_margin=12, right_margin=12,
                                   vexpand=True)
        self._reset_editor("")
        # Give the text view its own adjustment so keyboard navigation tracks
        # the caret even when the full note is much taller than the window.
        editor_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                           child=self.editor, min_content_height=88)
        self.note_stack.add_named(editor_card(editor_scroll), "edit")
        editor_keys = Gtk.EventControllerKey()
        editor_keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        editor_keys.connect("key-pressed", self._editor_key_pressed)
        self.add_controller(editor_keys)
        self.note_stack.set_visible_child_name("read")

        self.save_action = self._action(app, "save", [ACCELS["save"]], self._save)
        self.edit_action = self._action(app, "edit", [ACCELS["edit"]], self._begin_edit)
        self.cancel_action = self._action(app, "cancel-edit", [], self._request_cancel_edit)
        self.split.connect("notify::show-content", self._on_detail_visibility)
        self.lock_action = self._action(app, "lock", [ACCELS["lock"]], self._ask_lock)
        self.search_action = self._action(app, "search", [ACCELS["search"]], self._focus_search)
        self._show_reading()
        self._reload_contacts()
        self.contacts_ui = ContactActions(self, app) if hasattr(session, "create_contact") else None
        if self.contacts_ui:
            for widget, prop in ((self.split, "collapsed"), (self.split, "show-content"),
                                 (self.views, "visible-child-name")):
                widget.connect("notify::" + prop, lambda *_: self.contacts_ui.update())
        today_shell = Adw.ToolbarView()
        today_shell.add_top_bar(self._page_header("today", breakpoint))
        self.today_view = TodayView(self._open_today_contact, self._focus_search, ui_language=language())
        if self.followups:
            self.today_view.decorate = self.followups.decorate
        today_shell.set_content(self.today_view)
        self.views.add_titled_with_icon(today_shell, "today", tr("今日"),
                                       "forest-preview-today-symbolic")
        if library_flow:
            from .local_assistant import LocalAssistant
            from .local_model import LocalTurn, unload
            from .capture_model import serve

            def prepare_voice(stop, ready):
                # Speech needs the exclusive socket and a separate voice model.
                unload(wait=True)
                serve(settings.load(), stop, ready)

            self.assistant_preview = LocalAssistant(session)
            compose = self._action(app, "compose-mail", ["<Primary><Shift>m"],
                                   self.assistant_preview.compose_mail)
            compose.set_enabled(False)
            self.assistant_preview.connect("map", lambda *_: compose.set_enabled(True))
            self.assistant_preview.connect("unmap", lambda *_: compose.set_enabled(False))
            self.connect("unrealize", lambda *_: self.assistant_preview.lock())
        else:
            self.assistant_preview = AssistantPreview()
        assistant_shell = self.assistant_preview
        assistant_shell.root_bar.add_top_bar(self._page_header("assistant", breakpoint))
        self.views.add_titled_with_icon(assistant_shell, "assistant", tr("助手"),
                                       "forest-preview-assistant-symbolic")
        self.capture_preview = CapturePreview(
            filing=Filing(session._active, today) if library_flow else None,
            model_turn=(lambda: LocalTurn(settings.load())) if library_flow else None,
            prepare_voice=prepare_voice if library_flow else None,
            can_file=lambda: not self.locked and not self.pending and not (
                self.profile_editor.draft and self.profile_editor.draft.dirty),
            filed=self.reload_contacts,
        )
        self.connect("unrealize", lambda *_: self.capture_preview.lock())
        capture_shell = self.capture_preview
        capture_shell.root_bar.add_top_bar(self._page_header("capture", breakpoint))
        self.views.add_titled_with_icon(capture_shell, "capture", tr("速记"),
                                       "forest-preview-capture-symbolic")
        self._translate_controls()
        self.split.connect("notify::collapsed", self._navigation_titles)
        self.views.connect("notify::visible-child-name", self._view_changed)
        self._action(app, "preferences", [ACCELS["preferences"]], self._preferences)
        self._action(app, "menu", [ACCELS["menu"]], self._open_menu)
        self._action(app, "about", [ACCELS["about"]], lambda: about(self))
        self._action(app, "quit", [ACCELS["quit"]], self.close)
        if library_flow:
            # LibraryFlow installs landing-page help before presenting each
            # window and owns Ctrl+W (leave). Bind main-window help on map.
            self.connect("map", lambda *_: self._bind_shortcuts(app))
        else:
            self._bind_shortcuts(app)
            self._action(app, "close", [ACCELS["close"]], self.close)
        for page in PAGES:
            self._action(app, page, [ACCELS[page]], lambda name=page: self.views.set_visible_child_name(name))
        self.connect("close-request", self._close)
        self._sync_navigation()

    def _clear_rows(self):
        for row in self.rows:
            self.list.remove(row)
            row.set_title("")
            row.set_subtitle("")
            row.reset_property(Gtk.AccessibleProperty.DESCRIPTION)
            row.avatar.set_text("")
            row.contact = None
        self.rows.clear()

    def _reload_contacts(self, contacts=None):
        self._clear_rows()
        self.read_failed = False
        try:
            if contacts is None:
                contacts = self.session.contacts()
            for c in contacts:
                row = Adw.ActionRow(use_markup=False, activatable=True)
                row.set_title(c.name)
                row.set_subtitle(c.subtitle)
                row.avatar = Adw.Avatar(size=36, text=c.name, show_initials=True,
                                        valign=Gtk.Align.CENTER)
                row.add_prefix(row.avatar)
                describe_row(row, tr("打开联系人"))
                row.contact = c
                self.rows.append(row)
                self.list.append(row)
                if c.key == self.key:
                    self.list.select_row(row)
        except Exception:
            self.read_failed = True
        errors = getattr(self.session, "scan_errors", ())
        self.read_failed = self.read_failed or bool(errors)
        self.scan_warning.set_revealed(self.read_failed)
        if self.read_failed:
            message = tr("有 {count} 份笔记无法读取。", count=len(errors)) if errors else tr("无法读取联系人。")
            self.scan_warning.set_title(message)
            self.scan_warning.set_button_label(tr("重试"))
            announce(self, message)
        self._filter()

    def _clear_contact(self):
        self.key = None
        self.saved = ""
        self.pending.clear()
        self.profile_editor.clear()
        self.profile_editor.load_avatar()
        self.contact_views.set_visible_child_name("profile")
        self._show_reading()
        self.identity_name.set_text("")
        self.identity_avatar.set_text("")
        self.identity_subtitle.set_text("")
        self.identity_subtitle.set_visible(False)
        self.heading.set_title("")
        self.stack.set_visible_child_name("status")

    def _navigation_titles(self, *_args):
        # Four equal-width tabs share 360 px at large text sizes. Keep the
        # full page headings and use short English captions in the bottom bar.
        compact = self.split.get_collapsed() and language() == EN_
        self._sync_navigation()
        self.views.get_page(self.split).set_title(tr("通讯录") if compact else tr("联系人"))
        for name, title in (("today", tr("今日")), ("assistant", tr("助手")), ("capture", tr("速记"))):
            self.page_headers[name].set_title(title)
            caption = title
            if compact and name == "assistant":
                caption = tr("提问")
            elif compact and name == "capture":
                caption = tr("写下")
            self.views.get_page(self.views.get_child_by_name(name)).set_title(caption)

    def reload_contacts(self):
        # After an import: rebuild the list and keep the open contact.
        if self.locked:
            return
        if self.editing or self.pending:
            self._toast(tr("请先保存或放弃未保存的更改。"))
            return
        key = self.key
        self._reload_contacts()
        if key:
            row = next((item for item in self.rows if item.contact.key == key), None)
            if row:
                try:
                    self.saved = self.session.load(key)
                except Exception:
                    self._clear_contact()
                    self._toast(tr("无法打开此联系人。"))
                    return
                self.profile_editor.clear()
                self._show_reading()
                self.identity_name.set_text(row.contact.name)
                self.identity_avatar.set_text(row.contact.name)
                self.identity_subtitle.set_text(row.contact.subtitle)
                self.identity_subtitle.set_visible(bool(row.contact.subtitle))
                self._contact_view_changed()
            else:
                self._clear_contact()
        self._refresh_today()

    def _translate_controls(self) -> None:
        for menu in self.menus:
            translate_menu(menu, self.session if self.library_flow else None)
            if self.contacts_ui:
                section = Gio.Menu()
                self.contacts_ui.populate_menu(section)
                menu.get_menu_model().prepend_section(None, section)
        self._navigation_titles()
        self.sidebar.set_title(tr("联系人"))
        for row in self.rows:
            describe_row(row, tr("打开联系人"))
        self.search.set_placeholder_text(tr("搜索联系人"))
        self.search.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                    [tr("搜索联系人"), tr("输入姓名或职务，按回车打开首个结果")])
        self.edit_button.set_tooltip_text(tr("编辑笔记"))
        self.edit_button.update_property([Gtk.AccessibleProperty.LABEL], [tr("编辑笔记")])
        self.cancel_button.set_tooltip_text(tr("取消编辑"))
        self.save_button.set_tooltip_text(tr("保存"))
        for button, description in ((self.edit_button, tr("按 Ctrl+S 保存，按 Esc 取消编辑")),
                                    (self.save_button, tr("保存更改至资料库")),
                                    (self.cancel_button, tr("已保存的笔记不会改变。")),
                                    (self.clear_search, tr("显示所有联系人"))):
            button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
        if self.contacts_ui:
            self.new_contact.set_tooltip_text(tr("新建联系人…"))
            self.new_contact.update_property([Gtk.AccessibleProperty.LABEL], [tr("新建联系人…")])
            self.create_first.set_label(tr("新建联系人…"))
            for button in (self.new_contact, self.create_first):
                button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [tr("输入新联系人的姓名")])
        for button, label in ((self.clear_search, tr("清除搜索")), (self.save_button, tr("保存")),
                              (self.cancel_button, tr("取消"))):
            button.set_label(label)
        self.contact_switcher.update_property(
            [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
            [tr("联系人分区"), tr("切换资料和笔记")])
        self.reading.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                     [tr("笔记"), tr("只读。按 Ctrl+A 全选，Ctrl+C 复制，Ctrl+E 编辑。")])
        self.reader.update_property([Gtk.AccessibleProperty.LABEL], [tr("笔记")])
        self.editor.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                    [tr("笔记"), tr("按 Ctrl+S 保存，按 Esc 取消编辑")])
        for name, title in (("notes", tr("笔记")), ("profile", tr("资料"))):
            page = self.contact_views.get_page(self.contact_views.get_child_by_name(name))
            page.set_title(title)
            self.contact_switcher.get_toggle_by_name(name).set_label(title)
        if self.activity:
            self.activity.render()
            self.followups.render()

    def _app_menu(self) -> Gtk.MenuButton:
        button = Gtk.MenuButton(icon_name="open-menu-symbolic", primary=True)
        self.menus.append(button)
        return button

    def _bind_shortcuts(self, app):
        self._action(app, "shortcuts", [ACCELS["shortcuts"]], lambda: shortcuts(self))

    def _open_menu(self):
        for button in self.menus:
            if button.get_mapped():
                button.popup()
                break

    def _page_header(self, name, breakpoint):
        title = self.page_headers[name] = Adw.WindowTitle()
        switcher = Adw.ViewSwitcher(stack=self.views, policy=Adw.ViewSwitcherPolicy.WIDE)
        # Align the title with Contacts without creating a sidebar in the
        # body. On pages without a sidebar the primary menu goes at the end.
        row = Gtk.Box()
        start = Gtk.CenterBox()
        start.set_start_widget(Gtk.WindowControls(side=Gtk.PackType.START))
        start.set_center_widget(Adw.WindowTitle(title="Forest"))
        start.add_css_class("toolbar")
        leading = Gtk.WindowHandle(child=start)
        _size_header_column(leading)

        # Do not let the process-wide settings object retain closed windows.
        def mapped(column):
            _size_header_column(column)
            column.dpi_handler = column.get_settings().connect_object(
                "notify::gtk-xft-dpi", _size_header_column, column)

        leading.connect("map", mapped)
        leading.connect("unmap", lambda column: column.get_settings().disconnect(column.dpi_handler))
        row.append(leading)
        header = Adw.HeaderBar(title_widget=switcher, hexpand=True, show_start_title_buttons=False)
        row.append(header)
        # Pair the menu with the note action slot so the switcher always
        # gets the same allocation, including with three window controls.
        menu = self._app_menu()
        self.header_action_width.add_widget(menu)
        header.pack_end(menu)
        breakpoint.add_setter(leading, "visible", False)
        breakpoint.add_setter(header, "show-start-title-buttons", True)
        breakpoint.add_setter(header, "title-widget", title)
        return row

    def _sync_navigation(self):
        # Protect both the note editor and pending profile changes, including
        # keyboard navigation and the split view's swipe-to-go-back gesture.
        busy = self.editing or bool(self.pending)
        enabled = not busy and not self.locked
        if self.activity:
            editable = enabled and self.can_edit_contact
            self.activity.set_sensitive(editable)
            self.activity.rows.set_sensitive(editable)
            self.followups.set_sensitive(editable)
            self.activity.update()
            self.followups.update()
        narrow = self.split.get_collapsed()
        focus = self.get_focus()
        if busy and focus and focus.is_ancestor(self.sidebar):
            self.set_focus(None)
        self.sidebar.set_sensitive(enabled)
        self.detail.set_can_pop(not busy)
        self.edit_slot.set_visible(not busy)
        self.detail_header.set_show_back_button(not busy)
        self.detail_header.set_show_start_title_buttons(not busy)
        self.detail_header.set_show_end_title_buttons(not busy)
        self.detail_header.set_title_widget(self.heading if narrow or busy else self.detail_switcher)
        edit_title = tr("编辑") if narrow else tr("编辑笔记")
        self.heading.set_title(edit_title if self.editing else "")
        self.list_header.get_title_widget().set_title(tr("联系人") if narrow else "Forest")
        self.switcher_bar.set_sensitive(enabled)
        self.switcher_bar.set_visible(enabled)
        self.detail_switcher.set_sensitive(enabled)
        self.search_action.set_enabled(enabled)
        if busy and self.key is not None and not self.split.get_show_content():
            self.split.set_show_content(True)
        for name in (*PAGES, "new-contact", "trash", "menu"):
            action = self.lookup_action(name)
            if action:
                action.set_enabled(enabled or (self.locked and name == "menu"))
        if self.contacts_ui:
            self.contacts_ui.update()
            if busy:
                self.lookup_action("trash-contact").set_enabled(False)

    def _preferences(self) -> None:
        if self.locked or self.preferences:
            return
        if self.library_flow:
            self.assistant_preview.stop()
        dialog = PreviewPreferences(ui_language=language(), language=self.language, due_days=self.due_days,
                                    with_models=bool(self.library_flow),
                                    set_language=self._set_language, set_due_days=self._set_due_days)
        self.preferences = dialog
        dialog.connect("closed", lambda *_: setattr(self, "preferences", None))
        dialog.present(self)

    def _set_language(self, index: int) -> None:
        # Apply immediately so open views update while preferences are still visible.
        self.language = index
        self._apply_language()

    def _apply_language(self) -> None:
        # Change only UI text. Keep editor buffers, undo history and drafts intact.
        selected = resolve(LANGUAGE_VALUES[self.language])
        if selected == language():
            return
        set_language(selected)
        self._translate_controls()
        self._filter()
        if self.locked:
            self.lock_page.set_title(tr("资料库已锁定"))
            self.lock_page.set_description(tr("关闭此窗口以退出资料库。"))
        else:
            self.detail.set_title(tr("联系人详情"))
            if self.key is not None:
                self._sync_navigation()
                if not self.editing and not self.saved:
                    self._render_reader(tr("暂无笔记。"))
                if self.contact_views.get_visible_child_name() == "profile":
                    self._contact_view_changed()
        self.today_view.ui_language = selected
        self.today_view.find_button.set_label(tr("查找联系人"))
        self._refresh_today()
        self.assistant_preview.retranslate()
        self.capture_preview.retranslate()

    def _set_due_days(self, due_days: int) -> None:
        self.due_days = due_days
        self._refresh_today()

    def _view_changed(self, *_args) -> None:
        if self.editing or self.pending or self.locked:
            self.views.set_visible_child_name("contacts")
            return
        if self.views.get_visible_child_name() != "capture":
            self.capture_preview._cancel_background()
        if self.views.get_visible_child_name() != "assistant":
            self.assistant_preview.stop()
        elif self.library_flow and not self.locked:
            self.assistant_preview.refresh_contacts([row.contact for row in self.rows])
        if self.views.get_visible_child_name() == "today":
            self._refresh_today()

    def _today_snapshot(self, today):
        combined = getattr(self.session, "today_with_contacts", None)
        if combined is None:
            reader = getattr(self.session, "today", None)
            return reader(today, self.due_days) if reader else None
        snapshot, contacts = combined(today, self.due_days)
        if contacts != [row.contact for row in self.rows] or self.read_failed or self.session.scan_errors:
            self._reload_contacts(contacts)
            if self.key and not self.editing and not self.pending and not any(c.key == self.key for c in contacts):
                self._clear_contact()
        elif self.search.get_text():
            self._filter()  # Body and profile changes can affect an existing search.
        if self.read_failed and not contacts:
            raise OSError("No readable contacts")
        return snapshot

    def _refresh_today(self) -> None:
        today = self.clock()
        try:
            snapshot = None if self.locked else self._today_snapshot(today)
        except Exception:
            self.today_view.render(today, unavailable=True)
            return
        self.today_view.render(today, snapshot, locked=self.locked)

    def _open_today_contact(self, key: str) -> None:
        if self.locked:
            return
        row = next((row for row in self.rows if row.contact.key == key), None)
        if row is None:
            self._reload_contacts()
            row = next((row for row in self.rows if row.contact.key == key), None)
        if row is None:
            self._toast(tr("无法打开此联系人。"))
            return
        self.views.set_visible_child_name("contacts")
        self.search.set_text("")
        self._filter()
        self._activate(self.list, row, reload=True)

    def _action(self, app, name, shortcuts, callback):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)
        app.set_accels_for_action(f"win.{name}", shortcuts)
        return action

    def _toast(self, title: str) -> None:
        self.overlay.add_toast(Adw.Toast.new(title))

    def _start_typing(self, entry):
        entry.grab_focus()
        entry.set_position(-1)

    def _focus_search(self) -> None:
        if self.search_action.get_enabled():
            self.views.set_visible_child_name("contacts")
            self.search_opening = True
            try:
                self.split.set_show_content(False)
                self.search.grab_focus()
            finally:
                self.search_opening = False

    def _close_search(self) -> None:
        self.search.set_text("")
        self._filter()
        row = self.list.get_selected_row() or self.list.get_row_at_index(0)
        if row:
            row.grab_focus()

    def _activate_search_match(self, _entry) -> None:
        # Gtk.SearchEntry debounces search-changed, but Enter is immediate.
        self._filter()
        row = next((row for row in self.rows if row.get_visible()), None)
        if row is not None:
            self.list.emit("row-activated", row)

    def _filter(self) -> None:
        query = self.search.get_text().strip().casefold()
        matches = getattr(self.session, "matches", None)
        words = query.split()
        count = 0
        for row in self.rows:
            c = row.contact
            visible = not self.locked and (matches(c.key, words) if matches else
                                            query in f"{c.name} {c.subtitle}".casefold())
            row.set_visible(visible)
            count += visible
        if self.locked:
            return
        if self.read_failed and not self.rows:
            self.list_panel.set_icon_name("dialog-warning-symbolic")
            self.list_status.set_title(tr("无法读取联系人"))
            self.list_panel.set_description(tr("请关闭并重新打开资料库后再试。"))
        else:
            self.list_panel.set_icon_name("system-search-symbolic" if query else
                                           "system-users-symbolic")
            self.list_status.set_title(tr("没有匹配的联系人") if query else tr("暂无联系人"))
            self.list_panel.set_description(tr("请换个关键词试试。") if query else
                                             tr("此资料库还没有联系人。"),
                                             optional=bool(query) or hasattr(self, "create_first"))
        can_create = not self.rows and not self.read_failed and hasattr(self, "create_first")
        self.list_status.set_child(self.create_first if can_create else self.clear_search)
        self.clear_search.set_visible(bool(self.rows) and bool(query))
        self.sidebar_stack.set_visible_child_name("contacts" if count else "status")
        if self.key is None:
            self.status.set_title(tr("选择一位联系人"))
            self.status.set_description(tr("选择联系人，查看资料和笔记。"))

    def _reset_editor(self, text: str) -> None:
        # Replacing the buffer detaches its undo/redo history and selection from
        # the view. Clearing text in place could let Ctrl+Z reveal older notes.
        old_buffer = self.editor.get_buffer()
        handler = getattr(self, "_editor_changed_id", None)
        if handler is not None:
            old_buffer.disconnect(handler)
        old_buffer.set_enable_undo(False)
        old_buffer.set_text("")
        buffer = Gtk.TextBuffer()
        buffer.set_text(text)
        buffer.set_enable_undo(True)
        self.editor.set_buffer(buffer)
        self._editor_changed_id = buffer.connect("changed", self._changed)

    def _text(self) -> str:
        buffer = self.editor.get_buffer()
        return buffer.get_text(*buffer.get_bounds(), True)

    def _changed(self, *_args) -> None:
        if self.key is None or not self.editing:
            return
        text = self._text()
        if text == self.saved:
            self.pending.pop(self.key, None)
        else:
            self.pending[self.key] = text
        self.save_action.set_enabled(self.key in self.pending)

    def _activate(self, _list, row, *, reload=False) -> None:
        if self.locked or row.contact is None or (self.editing and not self.pending):
            return
        c = row.contact
        if c.key == self.key and (not reload or self.pending or self.editing):
            if not self.pending and not self.editing:
                self.contact_views.set_visible_child_name("profile")
                self.stack.get_child_by_name("note").get_vadjustment().set_value(0)
            self.split.set_show_content(True)
            return
        if self.key in self.pending:
            self._confirm(tr("要保存更改吗？"), tr("未保存的更改将丢失。"),
                          tr("放弃"), lambda: self._discard_and_activate(row),
                          after_save=lambda: self._activate(self.list, row))
            previous = next((r for r in self.rows if r.contact.key == self.key), None)
            self.list.select_row(previous)
            return
        try:
            text = self.session.load(c.key)
        except Exception:
            self._toast(tr("无法打开此联系人。"))
            previous = next((r for r in self.rows if r.contact.key == self.key), None)
            self.list.select_row(previous)
            return
        self.list.select_row(row)
        self.profile_editor.clear()
        self.key = c.key
        self.profile_editor.load_avatar()
        self.saved = text
        self._show_reading()
        if self.contact_views.get_visible_child_name() == "profile":
            self._contact_view_changed()
        else:
            self.contact_views.set_visible_child_name("profile")
        self.detail.set_title(tr("联系人详情"))
        self.identity_name.set_text(c.name)
        self.identity_avatar.set_text(c.name)
        self.identity_subtitle.set_text(c.subtitle)
        self.identity_subtitle.set_visible(bool(c.subtitle))
        self.stack.set_visible_child_name("note")
        self.stack.get_child_by_name("note").get_vadjustment().set_value(0)
        self.split.set_show_content(True)
        # A narrow page may not be allocated yet when the row is activated.
        # Move focus after GTK starts drawing the new detail, when the
        # breakpoint has applied and the header is available for keyboard input.
        self.add_tick_callback(self._focus_open_contact, c.key)

    def _focus_open_contact(self, _widget, _clock, key: str) -> bool:
        if (self.key == key and self.split.get_collapsed() and self.split.get_show_content()
                and self.views.get_visible_child_name() == "contacts"
                and not self.locked and not self.editing and not self.pending):
            if self.contact_views.get_visible_child_name() == "profile":
                self.contact_switcher.grab_focus()
            else:
                self.edit_button.grab_focus()
            self.reader.select_region(0, 0)
        return False

    def _discard_and_activate(self, row) -> None:
        self.pending.pop(self.key, None)
        self._show_reading()
        self._activate(self.list, row)

    @property
    def can_edit_contact(self):
        return self.key is not None and not self.locked and not getattr(self.session, "read_only", False)

    def _contact_view_changed(self, *_args) -> None:
        show_profile = self.contact_views.get_visible_child_name() == "profile"
        if show_profile and self.editing:
            self.contact_views.set_visible_child_name("notes")
            return
        if not show_profile and self.profile_editor.draft and self.profile_editor.draft.dirty:
            self.contact_views.set_visible_child_name("profile")
            return
        self.edit_action.set_enabled(self.can_edit_contact and not show_profile)
        self.edit_slot.set_visible_child_name("edit" if self.edit_action.get_enabled() else "empty")
        if not show_profile or self.key is None or self.locked:
            self.profile_editor.clear()
            return
        loader = getattr(self.session, "profile", None)
        try:
            if self.profile_editor.open():
                return
            result = loader(self.key, self.clock()) if loader is not None else None
        except Exception:
            result = None
        self.profile_view.render(result)

    def _render_reader(self, text: str) -> None:
        if self.followups:
            self.followups.render()
        self.reader.select_region(0, 0)
        self.reader.set_text(text)
        self.reader.set_attributes(note_attributes(text))

    def _show_reading(self) -> None:
        self.editing = False
        if self.activity:
            self.activity.render()
        if self.contacts_ui:
            self.contacts_ui.update()
        self._reset_editor("")
        self._render_reader((self.saved or tr("暂无笔记。")) if self.key is not None else "")
        if self.saved:
            self.reader.remove_css_class("dim-label")
        else:
            self.reader.add_css_class("dim-label")
        self.note_stack.set_visible_child_name("read")
        self.contact_switcher.set_sensitive(not self.locked)
        self.contact_switcher.set_visible(True)
        self.edit_action.set_enabled(self.can_edit_contact and
                                     self.contact_views.get_visible_child_name() == "notes")
        self.edit_slot.set_visible_child_name("edit" if self.edit_action.get_enabled() else "empty")
        self.cancel_action.set_enabled(False)
        self.cancel_button.set_visible(False)
        self._set_save_available(False)

    def _begin_edit(self) -> None:
        if (not self.can_edit_contact or self.editing
                or self.views.get_visible_child_name() != "contacts"
                or (self.split.get_collapsed() and not self.split.get_show_content())):
            return
        if self.pending:
            return
        self.read_offset = self.note_scroll.get_value() if self.reader.get_mapped() else 0
        anchor = self._reading_anchor()
        self.contact_views.set_visible_child_name("notes")
        self.editing = True
        if self.activity:
            self.activity.render()
        if self.contacts_ui:
            self.contacts_ui.update()
        self.contact_switcher.set_sensitive(False)
        self.contact_switcher.set_visible(False)
        self._set_save_available(False)
        self._reset_editor(self.saved)
        self._render_reader("")
        self.note_stack.set_visible_child_name("edit")
        self.edit_action.set_enabled(False)
        self.edit_slot.set_visible_child_name("empty")
        self.cancel_action.set_enabled(True)
        self.cancel_button.set_visible(True)
        self.editor.grab_focus()
        if anchor:
            buffer = self.editor.get_buffer()
            buffer.place_cursor(buffer.get_iter_at_offset(anchor))

            def position_editor():
                if self.editor.get_buffer() is buffer and self.editor.get_mapped():
                    cursor = buffer.get_iter_at_mark(buffer.get_insert())
                    y = self.editor.get_iter_location(cursor).y
                    self.editor.get_vadjustment().set_value(y - self.editor.get_height() / 4)
                return GLib.SOURCE_REMOVE

            # GtkTextView validates offscreen lines at idle. Avoid animating
            # through the whole document while its adjustment is still small.
            self._after_layout(self.editor, lambda: GLib.idle_add(
                position_editor, priority=GLib.PRIORITY_LOW))

    def _reading_anchor(self):
        # Match the visible text, not a fraction of two differently wrapped
        # documents. Pango indexes UTF-8 bytes, GtkTextBuffer uses characters.
        if not self.read_offset or not self.saved:
            return 0
        scroll = self.stack.get_child_by_name("note")
        ok, bounds = self.reader.compute_bounds(scroll)
        if not ok or bounds.get_y() >= 0:
            return 0
        y = scroll.get_height() / 4 - bounds.get_y() - self.reader.get_layout_offsets()[1]
        _, index, _ = self.reader.get_layout().xy_to_index(0, int(y * Pango.SCALE))
        return len(self.saved.encode("utf-8")[:index].decode("utf-8"))

    def _focus_reading_at_pointer(self, *_):
        # The click is already in view. Scrolling the entire pane into view
        # would move a long note under the pointer as selection starts.
        viewport = self.reading.get_ancestor(Gtk.Viewport)
        follow = viewport.get_scroll_to_focus()
        viewport.set_scroll_to_focus(False)
        try:
            self.reading.grab_focus()
        finally:
            viewport.set_scroll_to_focus(follow)

    def _reading_key_pressed(self, controller, key, _code, state):
        if state & Gdk.ModifierType.CONTROL_MASK and key in (Gdk.KEY_a, Gdk.KEY_c, Gdk.KEY_Insert):
            return controller.forward(self.reader)
        if state & Gdk.ModifierType.SHIFT_MASK and key in (
                Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Home, Gdk.KEY_End):
            return controller.forward(self.reader)
        return False

    def _editor_key_pressed(self, _controller, keyval, _keycode, _state) -> bool:
        if keyval != Gdk.KEY_Escape or not self.editing or self.get_visible_dialog():
            return False
        self._request_cancel_edit()
        return True

    def _request_cancel_edit(self) -> None:
        if not self.editing:
            return
        if self.key in self.pending:
            self._confirm(tr("要放弃未保存的更改吗？"), tr("已保存的笔记不会改变。"),
                          tr("放弃"), self._finish_edit)
        else:
            self._finish_edit()

    def _finish_edit(self) -> None:
        self.pending.pop(self.key, None)
        self._show_reading()
        self.edit_button.grab_focus()
        if self.read_offset:
            # The reading page regains its full height at the next allocation.
            offset = self.read_offset
            self._after_layout(self.reader, lambda: self.note_scroll.set_value(offset))

    def _after_layout(self, widget, callback):
        key = self.key
        clock = self.get_frame_clock()
        if not clock:
            return

        def restore(clock):
            clock.disconnect(handler)
            if not self.locked and key == self.key and widget.get_mapped():
                callback()

        handler = clock.connect_after("layout", restore)

    def _on_detail_visibility(self, split, _property) -> None:
        if split.get_show_content():
            return
        if (self.editing or self.pending) and not self.locked:
            split.set_show_content(True)
            return
        if (split.get_collapsed() and not self.search_opening and not self.locked
                and self.views.get_visible_child_name() == "contacts"):
            row = self.list.get_selected_row()
            if row is not None and row.get_visible():
                row.add_tick_callback(self._focus_back_row)

    def _focus_back_row(self, row, _clock) -> bool:
        if (not self.locked and self.split.get_collapsed() and not self.split.get_show_content()
                and self.views.get_visible_child_name() == "contacts"
                and row is self.list.get_selected_row() and row.get_mapped()):
            row.grab_focus()
        return False

    def _set_save_available(self, available: bool) -> None:
        self.save_action.set_enabled(available)
        self.save_button.set_visible(available or self.editing)
        self._sync_navigation()

    def _save(self) -> None:
        if self.locked or self.key is None or self.key not in self.pending:
            return
        if self.profile_editor.draft:
            self.profile_editor.save()
            return
        text = self.pending[self.key]
        try:
            self.session.save(self.key, text)
        except Exception:
            message = tr("无法保存笔记。更改仍在此处。")
            self._toast(message)
            announce(self, message)
            return
        self.saved = text
        self._finish_edit()
        self._filter()
        self._toast(tr("笔记已保存"))
        announce(self, tr("笔记已保存"))

    def _ask_lock(self) -> None:
        if self.pending:
            self._confirm(tr("要锁定资料库吗？"), tr("未保存的更改将会丢失。"),
                          tr("锁定"), self._lock)
        else:
            self._lock()

    def _lock(self, *, show_landing=True) -> None:
        if self.locked or (self.library_flow and self.library_flow.window is not self):
            return
        self.capture_preview._cancel_background()
        try:
            self.session.lock()
        except Exception:
            self._toast(tr("无法锁定资料库。"))
            return
        self.locked = True
        self.lookup_action("preferences").set_enabled(False)
        if self.preferences:
            self.preferences.clear()
            self.preferences.force_close()
        if self.library_flow and self.library_flow.transfer:
            self.library_flow.transfer.cancel()
        self.set_focus(None)
        self.assistant_preview.lock()
        self.capture_preview.lock()
        self.read_failed = False
        self.scan_warning.set_revealed(False)
        self.scan_warning.set_title("")
        if self.contacts_ui:
            self.contacts_ui.lock()
        self._clear_contact()
        self._clear_rows()
        self.search.set_enable_undo(False)
        self.search.set_text("")
        self.search.set_sensitive(False)
        self.lock_action.set_enabled(False)
        self.detail.set_title("Forest")
        self._refresh_today()
        # Retire the whole browsing surface, including transient overlays.
        # Private libraries then return to their existing Unlock landing page.
        locked = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = self._app_menu()
        translate_menu(menu)
        header.pack_end(menu)
        locked.add_top_bar(header)
        self.lock_page = Adw.StatusPage(icon_name="changes-prevent-symbolic",
                                        title=tr("资料库已锁定"),
                                        description=tr("关闭此窗口以退出资料库。"))
        locked.set_content(StatusPanel(self.lock_page).view)
        self.set_content(locked)
        if self.library_flow and show_landing:
            # The old accessible disappears on lock. Wait until the new
            # window has reached AT-SPI and skip if already unlocked.
            self.library_flow.landing()
            landing = self.library_flow.window

            def report_lock():
                if landing.get_mapped() and self.library_flow.window is landing and self.session.is_locked:
                    announce(landing, tr("资料库已锁定"))
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(250, report_lock)
        else:
            announce(self, tr("资料库已锁定"))

    def _close(self, *_args) -> bool:
        if not self.pending:
            return False
        self._confirm(tr("要保存更改吗？"), tr("未保存的更改将丢失。"),
                      tr("放弃"), self.destroy, after_save=self.destroy)
        return True

    def _confirm(self, heading, body, confirm, callback, *, after_save=None) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", tr("取消"))
        if after_save and self.get_height() < 400 and self.get_width() < 540:
            # Short AdwAlertDialogs force a single response row. Give
            # Discard a separate line so all three labels fit at 150%.
            discard = Gtk.Button(label=confirm, css_classes=["destructive-action", "flat"])

            def discard_changes(_):
                dialog.close()
                if not self.locked:
                    callback()

            discard.connect("clicked", discard_changes)
            dialog.set_extra_child(discard)
        else:
            dialog.add_response("confirm", confirm)
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        if after_save:
            dialog.add_response("save", tr("保存"))
            dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save" if after_save else "cancel")
        dialog.set_close_response("cancel")

        def respond(_, response):
            if self.locked:
                return
            if response == "confirm":
                callback()
            elif response == "save" and after_save:
                self._save()
                if not self.pending:
                    after_save()

        dialog.connect("response", respond)
        dialog.present(self)
        # Stacked responses can otherwise focus the destructive button on Enter.
        if default := dialog.get_default_widget():
            default.grab_focus()
