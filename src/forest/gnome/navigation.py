"""Shared presentation helpers for the main GNOME views."""
from gi.repository import Adw, Gtk


def editor_card(child):
    # Clip the text view's opaque background to the Adwaita card radius.
    # ScrolledWindow handles its own viewport and scrollbar clipping.
    return Adw.Bin(child=child, css_classes=["card"], overflow=Gtk.Overflow.HIDDEN)


def describe_row(row, hint):
    # AdwActionRow points DESCRIBED_BY at an internal label, which takes
    # precedence over DESCRIPTION even when AT-SPI reads it as empty.
    # Keep the subtitle together with the action hint for screen readers.
    row.reset_relation(Gtk.AccessibleRelation.DESCRIBED_BY)
    description = " · ".join(filter(None, (row.get_subtitle(), hint)))
    row.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])


class ResultView(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.pages = Adw.NavigationView(vexpand=True, hhomogeneous=False, vhomogeneous=False)
        self.append(self.pages)
        self.root_bar = Adw.ToolbarView()
        self.root_page = Adw.NavigationPage.new_with_tag(self.root_bar, "", "compose")
        self.pages.add(self.root_page)
        self.result_bar = Adw.ToolbarView()
        self.result_header = Adw.HeaderBar()
        self.result_bar.add_top_bar(self.result_header)
        self.result_page = Adw.NavigationPage.new_with_tag(self.result_bar, "", "result")
        self.pages.add(self.result_page)
        # The header button, keyboard shortcuts and swipe all use this path.
        self.pages.connect("popped", self._popped)

    def _popped(self, _view, _page):
        if not self.locked:
            self.return_to_draft()

    def return_to_draft(self):
        raise NotImplementedError


class StatusPanel:
    """Give the message priority over its illustration in short viewports."""

    def __init__(self, page):
        self.page = page
        self.icon = page.get_icon_name()
        self.hint = None
        self.view = Adw.BreakpointBin(child=page, width_request=1, height_request=1)
        short = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-height: 250sp"))
        self.view.add_breakpoint(short)
        self.view.connect("notify::current-breakpoint", self._update)

    def set_icon_name(self, icon):
        self.icon = icon
        self._update()

    def set_description(self, text, *, optional=False):
        # Keep recovery instructions. Only omit redundant hints above an
        # action when they would push the button below the viewport.
        self.hint = text if optional else None
        self.page.set_description(text)
        self._update()

    def _update(self, *_):
        compact = self.view.get_current_breakpoint() is not None
        self.page.set_icon_name(None if compact else self.icon)
        if self.hint:
            self.page.set_description("" if compact else self.hint)
