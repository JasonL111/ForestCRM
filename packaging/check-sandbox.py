"""Run with the extracted AppImage's isolated Python, in its root directory."""
import datetime as dt
import hashlib
import os
import runpy
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from forest.llm import landlock, sandbox
from forest.llm.syscalls import policy
from forest.llm.models import ModelStore
from forest.llm.server import LaunchOptions, LlamaServer, ServerError

# Replay the Wayland icon copy with this AppImage's actual Qt and SVG plugin.
from PySide6.QtGui import QIcon, QImage, QPainter
from PySide6.QtWidgets import QApplication
from forest.gui.app_icon import app_icon, _WaylandWindowIconEngine

qt = QApplication(["forest-package-check", "-platform", "offscreen"])
ordinary = app_icon()
native = QIcon(_WaylandWindowIconEngine(ordinary)).pixmap(16, 16)
assert native.width() == native.height() == 16
wire = QImage(native.size(), QImage.Format.Format_ARGB32)
wire.fill(0)
with QPainter(wire) as painter:
    painter.drawPixmap(wire.rect(), native, native.rect())
expected = ordinary.pixmap(16, 16).toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
assert wire.constBits().tobytes() == expected.constBits().tobytes()
print("Wayland title-bar icon pixels verified with bundled Qt", flush=True)

root = Path.cwd()
llama = root / "llama"
server = str(llama / "llama-server")
with TemporaryDirectory() as directory:
    tmp = Path(directory)
    # Test the actual AppImage's data/icon/template paths without touching
    # any real desktop registration or trying to start a compositor in CI.
    from forest import bundle
    image, = root.parent.glob("*.AppImage")
    legacy = b"old forest icon for the isolated refresh check"
    with patch.dict(os.environ, {"XDG_DATA_HOME": str(tmp / "xdg"), "APPDIR": str(root),
                                 "APPIMAGE": str(image)}), \
            patch.object(bundle, "EARLIER_ICONS", {hashlib.sha256(legacy).hexdigest()}):
        bundle.add_to_menu(image.with_name("forest-previous.AppImage"))
        entry = bundle.menu_entry().read_bytes()
        assert b"\nName=Forest\n" in entry
        bundle.menu_entry().write_bytes(entry.replace(b"\nName=Forest\n", b"\nName=forest\n", 1))
        assert bundle.refresh_menu_name()
        bundle.menu_icon().write_bytes(legacy)
        assert bundle.refresh_menu_icon()
        assert bundle.menu_icon().read_bytes() == (root / "data" / "forest.svg").read_bytes()
        assert bundle.menu_entry().read_bytes() == entry
    # A source-only i18n change is not sufficient: exercise the setting in
    # the actual packaged modules, then reload the setting with no real vault.
    from forest import i18n, settings
    from forest.gui.dialogs import Prompter
    from forest.gui.main_window import MainWindow
    from forest.llm import prompts
    from forest.vault.frontmatter import Document
    from forest.vault.person import Person

    # -I excludes the script directory. Load only the checks, keeping bundled imports.
    check_window = runpy.run_path(str(Path(__file__).with_name("check_window.py")))["check_window"]

    class AnswerLater(Prompter):
        """Says 稍后 to the restart question, so this check never restarts."""
        def __init__(self):
            self.asked = []

        def language_restart(self, parent, lang, can_restart):
            self.asked.append((lang, can_restart))
            return "later"

    settings_path = tmp / "settings.json"
    with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(tmp / "config"),
                                 "XDG_STATE_HOME": str(tmp / "state"),
                                 "XDG_DATA_HOME": str(tmp / "data")}):
        for language, target in (("zh", "en"), ("en", "zh")):
            i18n.set_language(language)
            prompter = AnswerLater()
            window = MainWindow(settings.load(settings_path), settings_path=settings_path, prompter=prompter)
            assert window.windowTitle() == "Forest"
            check_window(window)
            page = window.assistant_page
            assert page.current_task() == prompts.CHAT
            assert page.task.buttons[0].text() == i18n.tr("自由对话")
            assert page.task.buttons[prompts.TASKS.index(prompts.TOPICS)].text() == i18n.tr("会面准备")
            page.question.setPlainText("A general question")
            page.refresh_notes()
            assert not page.notes_to_send()
            free_chat = prompts.build_messages(prompts.CHAT, "Hi", [])
            assert free_chat[-1]["content"] == "Hi"
            assert "<笔记 " in free_chat[0]["content"]
            # Instantiate the profile using packaged code and a synthetic contact.
            window.editor._today = lambda: dt.date(2027, 3, 5)
            doc = Document.parse("---\nname: Example\nbirthday: 2007-03-08\n---\n")
            window.editor.set_person(Person(Path("example.md"), doc))
            assert window.editor.age_label.text() == "19"
            layout = window.editor.column_lay
            titles = [w.text() for index in range(layout.count())
                      if (w := layout.itemAt(index).widget()) is not None
                      and w.objectName() == "CardTitle"]
            assert titles[:3] == [i18n.tr("身份"), i18n.tr("基本信息"), i18n.tr("重要日期")]
            assert "7" in window.editor.birthday_status.text()
            window.editor.set_person(None)
            # 设置 › 通用 › 界面语言, in Settings › General (HIG Settings).
            prefs = window.settings_window()
            prefs.open("general")
            selector = prefs.general.language
            assert [selector.itemData(i) for i in range(selector.count())] == ["", "zh", "en"]
            index = selector.findData(target)
            selector.setCurrentIndex(index)
            selector.activated.emit(index)
            assert settings.load(settings_path).ui_language == target
            # The restart offer, with a command to start the packaged forest again.
            assert prompter.asked == [(target, True)], prompter.asked
            assert window.restart_command is None
            prefs.close()
            window.close()
        i18n.set_language("en")
    print("Interface language setting, persistence and restart offer verified with bundled Qt", flush=True)
    probe = tmp / "probe.gguf"
    probe.write_bytes(b"probe")
    run = tmp / "run"
    run.mkdir(mode=0o700)
    # Use the exact model mount, namespace, environment and capability policy.
    with policy() as sec:
        argv = sandbox.bwrap_argv(str(root / "libexec/bwrap"), server, probe, run,
                                  None, ["--version"], server_root=llama, policy_fd=sec,
                                  digest=hashlib.sha256(b"probe").hexdigest())
        helper_source = Path(sandbox.__file__).with_name("landlock.py").resolve()
        if str(helper_source) in argv:
            raise AssertionError("the Landlock helper source must not be bind-mounted")
        result = subprocess.run(argv, check=True, capture_output=True, text=True,
                                env={}, timeout=60, pass_fds=(sec,))
        print(result.stderr, end="")
        if not any(line.startswith(landlock.STATUS) for line in result.stderr.splitlines()):
            raise AssertionError("model launch did not report the Landlock status")

    store = ModelStore(tmp / "models", tmp / "hashes.json")
    srv = LlamaServer(store, root=tmp / "runtime")
    opts = LaunchOptions(server=server, backend="Vulkan0", server_root=llama)
    model = SimpleNamespace(path=probe, name="probe")
    with patch.object(sandbox, "bwrap_path", return_value=None), \
            patch.object(subprocess, "Popen", side_effect=AssertionError("unsafe launch")) as popen:
        try:
            srv.start(model, opts, verify=False)
        except ServerError as error:
            if "bwrap" not in str(error):
                raise
        else:
            raise AssertionError("accepted a launch without bubblewrap")
        popen.assert_not_called()
