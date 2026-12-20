"""Real GTK smoke for the Assistant preview, using fictional data only."""
from threading import Event
from time import monotonic, sleep

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk
from unittest.mock import patch

from forest.gnome import assistant_preview

from forest.gnome.window import ForestWindow
from forest.llm import prompts
from gnome_smoke import Session, capture, widget_descendants


def wait_for(condition, message):
    context = GLib.MainContext.default()
    deadline = monotonic() + 3
    while monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if condition():
            return
        sleep(0.01)
    raise AssertionError(message)


def assert_430(window, **widgets):
    assert 0 < window.get_width() <= 430, f"{type(window).__name__} width {window.get_width()}px exceeds 430px"
    for name, widget in widgets.items():
        mapped, bounds = widget.compute_bounds(window)
        x = bounds.get_x() if mapped else None
        width = bounds.get_width() if mapped else None
        assert mapped and widget.get_mapped() and x >= -1 and width > 0 and x + width <= 431, (
            f"{name}: mapped={mapped}, x={x}, width={width}, window={window.get_width()}px at 150%"
        )


def tab_to(container, window, target, name):
    visited = []
    for _ in range(20):
        focus = window.get_focus()
        if focus is target or (focus is not None and focus.is_ancestor(target)):
            return
        if focus in visited:
            break
        visited.append(focus)
        if not container.child_focus(Gtk.DirectionType.TAB_FORWARD):
            break
    raise AssertionError(f"{name} unreachable at {window.get_width()}px/150%; "
                         f"visited {[type(widget).__name__ for widget in visited]}")


def verify():
    app = Adw.Application(application_id="io.github.jasonl111.Forest.AssistantSmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    window = ForestWindow(app, Session())
    window.set_default_size(430, 680)
    window.views.set_visible_child_name("assistant")
    assistant = window.assistant_preview
    window.present()
    controls = (
        (prompts.CHAT, "Your Question", "Example Reply"),
        (prompts.ASK, "Question About a Person", "Example Answer"),
        (prompts.DRAFT, "Message Brief", "Example Message"),
        (prompts.TOPICS, "Meeting Details", "Example Talking Points"),
    )
    draft = "A fictional question."
    settings = assistant.answer.get_settings()
    select_on_focus = settings.get_property("gtk-label-select-on-focus")
    settings.set_property("gtk-label-select-on-focus", True)
    try:
        wait_for(lambda: assistant.try_button.get_width() > 0, "Run did not receive a layout")
        for mode, prompt_title, result_title in controls:
            assistant.mode.set_selected(prompts.TASKS.index(mode))
            assert assistant.compose.get_title() == prompt_title
            assert not assistant.references
            if mode == prompts.ASK:
                assert assistant.references_group.get_next_sibling() == assistant.compose
                assistant.try_button.emit("clicked")
                assert not assistant.try_button.get_sensitive() and not assistant.source_id
                assert assistant.mode_help.get_text() and assistant.mode_help.get_visible()
                assert assistant.pages.get_visible_page_tag() == "compose"
                assistant.picker.popup()
                assistant.options.get_first_child().emit("clicked")
                assert len(assistant.references) == 1
            else:
                assert assistant.compose.get_next_sibling() == assistant.references_group

            buffer = assistant.question.get_buffer()
            buffer.set_text(draft)
            assistant.try_button.emit("clicked")
            assert assistant.stop_button.get_visible()
            assert isinstance(assistant.spinner, Adw.Spinner) and assistant.spinner.get_visible()
            wait_for(lambda: assistant.pages.get_visible_page_tag() == "result",
                     f"No result page after {mode}")
            assert not assistant.spinner.get_visible()
            assert assistant.result_page.get_title() == result_title
            assert assistant.answer.get_text() and assistant.answer.get_mapped()
            assert assistant.answer.is_focus()
            assert not assistant.answer.get_selection_bounds()[0], "A new result must not select all"
            assert not assistant.footer.get_visible()
            if mode == prompts.TOPICS:
                capture(window, "forest-gnome-assistant-result-narrow.png")
            assistant.answer.select_region(0, 1)
            assert assistant.answer.get_selection_bounds()[0], "Users can still select reply text"
            assert assistant.pages.pop()
            assert assistant.pages.get_visible_page_tag() == "compose"
            assert buffer.get_text(*buffer.get_bounds(), True) == draft
            assert assistant.footer.get_visible()

        font_dpi = settings.get_property("gtk-xft-dpi")
        long_result = ("A fictional project plan with detailed notes and follow-up actions. " * 25
                       + "UnbrokenFictionalProjectIdentifier" * 10)
        try:
            settings.set_property("gtk-xft-dpi", round((font_dpi if font_dpi > 0 else 96 * 1024) * 1.5))
            with patch.dict(assistant_preview._SAMPLE_REPLIES, {prompts.TOPICS: long_result}):
                assistant.try_button.emit("clicked")
                wait_for(lambda: assistant.answer.get_text() == long_result and assistant.answer.get_width() > 0,
                         "Long fictional result did not receive a GTK layout at 430px/150%")
                capture(window, "forest-gnome-assistant-long-150-narrow.png")
                back = next(w for w in widget_descendants(assistant.result_header)
                            if isinstance(w, Gtk.Button) and w.get_mapped() and w.get_focusable())
                assert_430(window, answer=assistant.answer, back_button=back)
                assert assistant.answer.is_focus(), "Long result must receive initial keyboard focus"
                tab_to(window, window, back, "Assistant Back to Prompt")
        finally:
            settings.set_property("gtk-xft-dpi", font_dpi)
        assert assistant.pages.pop()
        assistant.change_reference("Mina Park", True)
        for action in ("stop", "lock"):
            entered, release, finished = Event(), Event(), Event()
            observed = []

            def stalled_sample(_task):
                def stream(messages, *, should_stop, **_options):
                    try:
                        observed.append(messages)
                        yield "Queued sample text."
                        entered.set()
                        release.wait(3)
                        observed.append(should_stop())
                        yield "Late sample text."
                    finally:
                        finished.set()
                return stream

            with patch.object(assistant_preview, "_sample_transport", stalled_sample):
                try:
                    assistant.try_button.emit("clicked")
                    assert assistant.source_id
                    wait_for(entered.is_set, "Synthetic worker did not start")
                    request = repr(observed[0])
                    assert draft not in request, "Typed draft must stay in the preview"
                    assert "Mina Park" in request and "Alex Rivera" not in request
                    if action == "stop":
                        assistant.stop_button.emit("clicked")
                        assert assistant.status.get_text() == "Simulation stopped"
                    else:
                        window.lookup_action("lock").activate(None)
                        assert window.locked and assistant.locked
                        assert assistant.question.get_buffer().get_char_count() == 0
                        assert not assistant.try_button.get_sensitive()
                finally:
                    release.set()
                wait_for(finished.is_set, "Synthetic worker did not observe cancellation")
                assert observed[-1] is True
                assert not assistant.source_id and not assistant.answer.get_text()
                assert assistant.pages.get_visible_page_tag() == "compose"
                assert assistant.references == ({"Mina Park"} if action == "stop" else set())
    finally:
        settings.set_property("gtk-label-select-on-focus", select_on_focus)
        window.destroy()


if __name__ == "__main__":
    verify()
    from gnome_local_assistant import verify_local
    verify_local(wait_for)
    print("GTK Assistant four-mode preview, result, back, and lock passed")
