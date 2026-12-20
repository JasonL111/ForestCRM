"""Real library mode with synthetic notes, simulated downloads and a stalled transport."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from gnome_smoke import capture, settle_frames, widget_descendants
from gi.repository import Adw, Gio, Gtk

from forest import settings
from forest.gnome.library import LibraryFlow
from forest.gnome.local_assistant import LocalAssistant
from forest.llm.download import DownloadError
from forest.llm import prompts
from forest.llm.models import ModelStore
from forest.llm.presets import PRESETS, by_filename
from forest.vault import Library


def respond(dialog, response):
    prompt = dialog.prompt
    settle_frames()
    assert prompt.get_default_response() == prompt.get_close_response() == "cancel"
    button = next(w for w in widget_descendants(prompt) if isinstance(w, Gtk.Button)
                  and w.get_label() == prompt.get_response_label(response))
    button.emit("clicked")
    settle_frames()


def models(window, wait):
    window.lookup_action("preferences").activate(None)
    dialog = window.get_visible_dialog()
    settle_frames()
    dialog.set_visible_page_name("models")
    settle_frames()
    page = dialog.model_page
    page.ctx.set_value(4096)
    row, _ = page.rows["fixture.gguf"]
    row.emit("activated")
    assert settings.load().ctx == 4096 and settings.load().model == "fixture.gguf"
    assert row.get_mapped()
    assert row.get_width() <= window.get_width()
    capture(window, "forest-gnome-local-models.png")
    row.action_button.emit("clicked")
    respond(dialog, "cancel")
    assert dialog.store.get("fixture.gguf").present

    preset = PRESETS[0]
    remote, bar = page.rows[preset.filename]
    done, stopped = Event(), Event()

    def download(item, directory, progress, cancelled):
        assert item == preset
        progress(1, 2)
        while not cancelled():
            if done.wait(.02):
                return
        stopped.set()
        raise DownloadError("cancelled")

    with patch("forest.gnome.model_page.download.download", download):
        try:
            remote.action_button.emit("clicked")
            respond(dialog, "confirm")
            wait(lambda: bar.get_fraction() == .5, "Missing inline download progress")
            remote.action_button.emit("clicked")
            wait(lambda: stopped.is_set() and page.job is None, "Download did not cancel")
        finally:
            done.set()
    # Exercise the real downloader and pinned digest with a tiny offline response.
    data = b"small fixture"
    tiny = replace(preset, size=len(data), sha256=sha256(data).hexdigest())
    response = BytesIO(data)
    response.headers = {}
    response.geturl = lambda: tiny.url

    def lookup(name):
        return tiny if name == tiny.filename else by_filename(name)

    with patch("forest.llm.models.by_filename", lookup), \
            patch("forest.llm.download._opener") as opener:
        opener.return_value.open.return_value = response
        remote.action_button.emit("clicked")
        respond(dialog, "confirm")
        wait(lambda: page.job is None, "Download did not finish")
        assert dialog.store.get(tiny.filename).path.read_bytes() == data
        remote.action_button.emit("clicked")
        respond(dialog, "confirm")
        assert not dialog.store.get(tiny.filename).present

    extra, _ = page.rows["extra.gguf"]
    extra.action_button.emit("clicked")
    respond(dialog, "confirm")
    assert not dialog.store.get("extra.gguf").present and "extra.gguf" not in page.rows
    assert settings.load().model == "fixture.gguf"
    dialog.close()
    wait(lambda: window.get_visible_dialog() is None, "Settings stayed open")


def turns(window, wait):
    ui = window.assistant_preview
    assert isinstance(ui, LocalAssistant)
    ui.picker.popup()
    settle_frames()
    option = ui.options.get_first_child()
    assert option.get_width() >= 160, option.get_width()
    assert option.get_child().get_layout().get_line_count() <= 2
    assert option.get_child().get_text() != option.get_next_sibling().get_child().get_text()
    ui.picker.popdown()
    requests = []

    def stream(_self, messages, **opts):
        requests.append(messages)
        yield "first"
        yield " <second>"

    with patch("forest.gnome.local_assistant.LocalTurn.__call__", stream):
        for task in prompts.TASKS:
            ui.mode.set_selected(prompts.TASKS.index(task))
            ui.question.get_buffer().set_text("my question")
            if task != prompts.CHAT:
                ui.start()
                assert not ui.source_id
                ui.change_reference("one", True)
            ui.start()
            wait(lambda: ui.answer.get_text() == "first <second>", "Missing local answer")
            assert not ui.answer.get_selection_bounds()[0]
            text = requests[-1][-1]["content"]
            assert "my question" in text and "excluded note" not in text
            assert ("selected note" in text) == (task != prompts.CHAT)
            assert ui.pages.pop()
    assert len(requests) == 4

    def email(_self, messages, **opts):
        requests.append(messages)
        yield "Subject: Lunch\n\nHello,\n"
        yield "See you soon."

    with patch("forest.gnome.local_assistant.LocalTurn.__call__", email):
        ui.mode.set_selected(ui.tasks.index("email"))
        ui.change_reference("one", True)
        ui.question.get_buffer().set_text(" ")
        before = len(requests)
        ui.start()
        assert not ui.source_id and len(requests) == before
        assert "details" in ui.status.get_text()
        ui.question.get_buffer().set_text("请用英语写，约周五午餐。")
        ui.start()
        wait(lambda: not ui.source_id and ui.send.get_mapped()
             and ui.answer.get_text().startswith("Subject:"), "Missing email action")
        assert requests[-1][-1]["content"].endswith("请用英语写，约周五午餐。")
        assert "邮件" in requests[-1][0]["content"] and "Subject:" in requests[-1][0]["content"]
        assert "excluded note" not in requests[-1][-1]["content"]
        ui.send.emit("clicked")
        settle_frames()
        form = ui.mail_dialog
        assert form.fields["subject"].get_text() == "Lunch"
        assert form.editor.get_buffer().props.text == "Hello,\nSee you soon."
        form.close()
        settle_frames()
        assert not form.editor.get_buffer().props.text
        assert ui.pages.pop()
        ui.mode.set_selected(ui.tasks.index(prompts.TOPICS))
        ui.change_reference("one", True)
    with patch("forest.llm.sandbox.bwrap_path", return_value=None), \
            patch("forest.gnome.assistant_preview.announce") as speech:
        ui.start()
        wait(lambda: not ui.source_id, "Sandbox error was not reported")
        assert "sandbox" in ui.status.get_text() and not ui.answer.get_text()
        wait(lambda: not ui.announcement_id, "Missing failure announcement")
        speech.assert_called_with(ui, ui.status.get_text())

    for action in ("stop", "mode", "lock"):
        release, finished = Event(), Event()

        def late(_self, messages, **opts):
            yield "partial"
            release.wait(4)
            try:
                yield "late"
            finally:
                finished.set()

        with patch("forest.gnome.local_assistant.LocalTurn.__call__", late):
            ui.start()
            wait(lambda: ui.partial.get_text() == "partial", "No streaming text")
            if action == "stop":
                ui.stop_button.emit("clicked")
            elif action == "mode":
                ui.mode.set_selected(prompts.TASKS.index(prompts.CHAT))
            else:
                window._lock()
            release.set()
            wait(finished.is_set, "Late output did not arrive")
            settle_frames()
            assert not ui.partial.get_text() and not ui.answer.get_text() and not ui.source_id
    assert ui.locked and not ui.announcement_id and not ui.contacts and not ui.references
    assert ui.options.get_first_child() is None and ui.question.get_buffer().get_char_count() == 0


def verify_local(wait):
    app = Adw.Application(application_id="io.github.jasonl111.Forest.LocalSmoke",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    with TemporaryDirectory() as tmp, patch.dict("os.environ", {
        f"XDG_{key}_HOME": str(Path(tmp) / key) for key in ("DATA", "CONFIG", "STATE")
    }):
        settings.save(settings.Settings(ui_language="en"))
        store = ModelStore()
        store.dir.mkdir(parents=True)
        (store.dir / "extra.gguf").write_bytes(b"other")
        (store.dir / "fixture.gguf").write_bytes(b"test")
        store.record("fixture.gguf", sha256(b"test").hexdigest())
        root = Path(tmp) / "notes"
        (root / "people").mkdir(parents=True)
        library = Library(root)
        for key, body in (("one", "selected note"), ("two", "excluded note")):
            person = library.create_person(key, "Same name")
            person.set_body(body)
            library.save(person)
        flow = LibraryFlow(app)
        flow.session.open(root)
        flow.opened()
        window = flow.window
        window.set_default_size(360, 680)
        window.views.set_visible_child_name("assistant")
        settle_frames()
        try:
            models(window, wait)
            capture(window, "forest-gnome-local-assistant.png")
            turns(window, wait)
            assert library.load(person.path).body.strip() == "excluded note"
        finally:
            flow.window.destroy()
            flow.session.close()
