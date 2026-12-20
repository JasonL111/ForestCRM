"""Dispatch must not import two UI toolkits or open an implicit fallback library."""
import os
import sys
from unittest.mock import Mock, patch

import pytest

from forest import __main__ as launcher, bundle, harden


@pytest.fixture
def routes(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("FOREST_UI", raising=False)
    monkeypatch.setattr(bundle, "active", lambda: False)
    monkeypatch.setattr(launcher.os.path, "lexists", lambda _: False)
    hardening = {"not_dumpable": True, "rlimit_core": True}
    monkeypatch.setattr(harden, "disable_core_dumps", lambda: hardening)
    gtk, qt = Mock(return_value=7), Mock(return_value=8)
    monkeypatch.setattr(launcher, "_gtk_main", gtk)
    monkeypatch.setattr(launcher, "_qt_main", qt)
    return gtk, qt, hardening


def test_linux_default_never_retries_with_qt(routes):
    gtk, qt, hardening = routes
    assert launcher.main(["forest"]) == 7
    gtk.assert_called_once_with("forest", hardening)
    qt.assert_not_called()


@pytest.mark.parametrize(("desktop", "renderer", "args", "expected"), [
    ("KDE", None, [], "cairo"), ("plasma", None, [], "cairo"),
    ("Vendor:KDE", "gl", [], "gl"), ("GNOME", None, [], None),
    ("", None, [], None), ("KDE", None, ["--qt"], None),
])
def test_native_renderer_default(routes, desktop, renderer, args, expected):
    with patch.dict(os.environ, XDG_CURRENT_DESKTOP=desktop):
        os.environ.pop("GSK_RENDERER", None)
        if renderer:
            os.environ["GSK_RENDERER"] = renderer
        launcher.main(["forest", *args])
        assert os.environ.get("GSK_RENDERER") == expected


@pytest.mark.parametrize(("args", "expected"), [
    (["--qt"], []), (["--qt", "test library"], ["test library"]),
    (["test library"], ["test library"]),
])
def test_qt_switch_and_legacy_library(routes, args, expected):
    gtk, qt, hardening = routes
    assert launcher.main(["forest", *args]) == 8
    qt.assert_called_once_with(["forest", *expected], hardening)
    gtk.assert_not_called()


@pytest.mark.parametrize("case", ["env", "other-platform"])
def test_qt_compatibility(routes, monkeypatch, case):
    gtk, qt, _ = routes
    if case == "env":
        monkeypatch.setenv("FOREST_UI", "qt")
    else:
        monkeypatch.setattr(sys, "platform", "darwin")
    assert launcher.main(["forest"]) == 8
    gtk.assert_not_called()
    qt.assert_called_once()


def test_missing_gtk_explains_explicit_fallback(monkeypatch, capsys):
    monkeypatch.setattr(harden, "private_diagnostics", lambda **kwargs: None)
    monkeypatch.setattr(launcher.i18n, "use_saved_setting", lambda: None)
    with patch.dict(sys.modules, {"gi": None}):
        assert launcher._gtk_main("forest", {}) == 1
    message = capsys.readouterr().err
    assert "libadwaita 1.7" in message and "--qt" in message


def test_qt_escape_hatch_starts_without_gtk(tmp_path):
    """Run the real Qt startup up to its event loop, using disposable settings."""
    from pathlib import Path
    import subprocess

    pytest.importorskip("PySide6.QtWidgets")
    code = """
import sys
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from forest.__main__ import main
sys.modules["gi"] = None
with patch.object(QApplication, "exec", return_value=17) as loop:
    assert main(["forest", "--qt"]) == 17
    loop.assert_called_once()
assert "forest.gnome.library" not in sys.modules
"""
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path),
               XDG_DATA_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path),
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               QT_QPA_PLATFORM="offscreen")
    subprocess.run([sys.executable, "-B", "-c", code], cwd=tmp_path,
                   env=env, timeout=25, check=True)


def test_existing_library_and_settings_survive_native_read(tmp_path, monkeypatch):
    from forest import settings
    from forest.gnome.library_adapter import LibraryAdapter
    from forest.vault import Library

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "existing library"
    (root / "people").mkdir(parents=True)
    library = Library(root)
    person = library.create_person("sample", "Sample", [("role", "Designer")])
    person.set_body("Existing note\n")
    library.save(person)
    old = settings.Settings(ui_language="zh", due_days=14, backend="Vulkan0")
    old.remember_library(root)
    settings.save(old)
    native = LibraryAdapter()
    try:
        native.open(root)
        contact, = native.contacts()
        assert native.load(contact.key) == "Existing note\n"
    finally:
        native.close()
    assert settings.load() == old
    restored, = Library(root).scan().people
    assert restored.body == "Existing note\n"
    assert restored.field("role") == "Designer"


@pytest.mark.parametrize("image", [True, False], ids=["appimage", "flatpak"])
def test_packaged_default_and_explicit_fallback(routes, monkeypatch, image):
    gtk, qt, _ = routes
    monkeypatch.setattr(bundle, "active", lambda: image)
    monkeypatch.setattr(os.path, "lexists", lambda p: not image and p == "/.flatpak-info")
    assert launcher.main(["forest"]) == 7
    assert launcher.main(["forest", "--qt"]) == 8
    gtk.assert_called_once()
    qt.assert_called_once()


@pytest.mark.parametrize(("distro", "desktop", "x11", "wayland", "override", "expected"), [
    ("opensuse-tumbleweed", "KDE", ":0", "wayland-0", None, "x11,wayland"),
    ("opensuse-tumbleweed", "Vendor:Plasma", ":0", "wayland-1", None, "x11,wayland"),
    ("opensuse-tumbleweed", "KDE", ":0", "wayland-0", "wayland", "wayland"),
    ("opensuse-tumbleweed", "KDE", "", "wayland-0", None, None),
    ("opensuse-tumbleweed", "KDE", ":0", "", None, None),
    ("opensuse-tumbleweed", "GNOME", ":0", "wayland-0", None, None),
    ("debian", "KDE", ":0", "wayland-0", None, None),
])
def test_appimage_gtk_backend(distro, desktop, x11, wayland, override, expected):
    env = dict(XDG_CURRENT_DESKTOP=desktop, DISPLAY=x11, WAYLAND_DISPLAY=wayland,
               GSK_RENDERER="cairo")
    if override:
        env["GDK_BACKEND"] = override
    with patch.dict(os.environ, env, clear=True), patch(
            "platform.freedesktop_os_release", return_value={"ID": distro}):
        bundle._gtk_display_defaults()
        assert os.environ.get("GDK_BACKEND") == expected


@pytest.mark.parametrize(("available", "override", "expected"), [
    (False, None, "cairo"), (False, "gl", "gl"), (True, None, None),
])
def test_appimage_renderer_without_gles(available, override, expected):
    env = {"GSK_RENDERER": override} if override else {}
    with patch.dict(os.environ, env, clear=True), patch(
            "ctypes.CDLL", side_effect=None if available else OSError):
        bundle._gtk_display_defaults()
        assert os.environ.get("GSK_RENDERER") == expected
