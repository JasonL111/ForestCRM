"""The AppImage bundle: choosing its llama-server, sandboxing it, the
launcher, the optional menu entry, and uninstalling.  Uses a tiny fake
bundle in a temporary folder, never a real one; the AppImage itself (runtime
and image) is tested by building it, see docs/DEVELOPMENT.md."""

import json
import os
import subprocess
import shutil
from pathlib import Path

import pytest

from forest import bundle, settings, uninstall
from forest.llm import sandbox
from forest.llm.server import prepare_socket_dir

REPO = Path(__file__).resolve().parents[1]
LAUNCHER = REPO / "packaging" / "launcher.sh"


def make_bundle(root: Path) -> Path:
    (root / "llama").mkdir(parents=True)
    (root / "llama" / "llama-server").write_text("#!/bin/sh\n")
    (root / "llama" / "llama-server").chmod(0o755)
    (root / "libexec").mkdir()
    (root / "libexec" / "bwrap").write_text("")
    (root / "fonts").mkdir()
    (root / "fonts" / "JetBrainsMono-Regular.ttf").write_bytes(b"")
    (root / "fonts" / "OFL.txt").write_text("")
    (root / "BUNDLE.json").write_text("{}")
    return root


# ----------------------------------------------------------- server choice
def test_not_a_bundle(tmp_path):
    assert not bundle.active(tmp_path)
    assert bundle.llama_dir(tmp_path) is None and bundle.bwrap(tmp_path) is None
    assert bundle.font_files(tmp_path) == []
    c = bundle.resolve_server(bundle.BUILTIN, tmp_path)
    assert c == bundle.ServerChoice("/usr/bin/llama-server", None, False)
    c = bundle.resolve_server("/opt/x/llama-server", tmp_path)
    assert c.path == "/opt/x/llama-server" and not c.builtin


def test_bundle_parts(tmp_path):
    root = make_bundle(tmp_path / "forest")
    assert bundle.active(root)
    assert bundle.llama_dir(root) == root / "llama"
    assert bundle.bwrap(root) == str(root / "libexec" / "bwrap")
    assert [p.name for p in bundle.font_files(root)] == ["JetBrainsMono-Regular.ttf"]


def test_builtin_and_fallback(tmp_path):
    root = make_bundle(tmp_path / "forest")
    c = bundle.resolve_server(bundle.BUILTIN, root)
    assert c.builtin and c.root == root / "llama" and c.path == str(root / "llama" / "llama-server")
    # a path that does not exist falls back to the bundle's own server
    assert bundle.resolve_server("/nowhere/llama-server", root).builtin
    # an existing path is used as it is (for example the system's ROCm build)
    other = tmp_path / "sys" / "llama-server"
    other.parent.mkdir()
    other.write_text("")
    c = bundle.resolve_server(str(other), root)
    assert c == bundle.ServerChoice(str(other), None, False)


def test_builtin_is_vulkan_only(tmp_path):
    root = make_bundle(tmp_path / "forest")
    builtin = bundle.resolve_server(bundle.BUILTIN, root)
    assert bundle.backend_for(builtin, "ROCm0") == "Vulkan0"
    assert bundle.backend_for(builtin, "Vulkan0") == "Vulkan0"
    system = bundle.ServerChoice("/usr/bin/llama-server", None, False)
    assert bundle.backend_for(system, "ROCm0") == "ROCm0"


def test_settings_accept_builtin(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"server_path": "builtin"}))
    assert settings.load(p).server_path == "builtin"
    p.write_text(json.dumps({"server_path": "builtin2"}))
    assert settings.load(p).server_path == "builtin"            # the default
    p.write_text(json.dumps({"server_path": "/usr/bin/llama-server"}))
    assert settings.load(p).server_path == "/usr/bin/llama-server"   # an older choice is kept


# ----------------------------------------------------------------- sandbox
def _opt(argv, flag):
    return [argv[i + 1:i + 3] for i, a in enumerate(argv) if a == flag]


def test_bwrap_argv_binds_only_the_llama_folder(tmp_path):
    root = make_bundle(tmp_path / "home" / ".local/opt/forest") / "llama"
    model = tmp_path / "m.gguf"
    model.write_bytes(b"m")
    run = prepare_socket_dir(tmp_path / "rt")
    a = sandbox.bwrap_argv("/usr/bin/bwrap", str(root / "llama-server"), model, run, None,
                           ["--list-devices"], server_root=root)
    i = a.index("--")
    assert a[i + 5] == "-c"
    assert a[a.index("--", i + 1) + 1] == "/opt/llama/llama-server"
    assert [str(root), "/opt/llama"] in _opt(a, "--ro-bind")
    assert not any(str(tmp_path / "home") == x for x in a)       # never the home folder itself
    for flag in ("--unshare-all", "--unshare-net", "--die-with-parent", "--clearenv"):
        assert flag in a[:i]
    assert a[a.index("--cap-drop") + 1] == "ALL"
    # nothing else from the home folder is bound
    home_binds = [b for b in _opt(a, "--ro-bind") + _opt(a, "--bind") if str(tmp_path / "home") in b[0]]
    assert home_binds == [[str(root), "/opt/llama"]]


def test_bwrap_argv_refuses_server_outside_its_folder(tmp_path):
    root = make_bundle(tmp_path / "forest") / "llama"
    model = tmp_path / "m.gguf"
    model.write_bytes(b"m")
    run = prepare_socket_dir(tmp_path / "rt")
    for bad in (tmp_path / "evil" / "llama-server", root / ".." / "libexec" / "bwrap"):
        with pytest.raises(sandbox.SandboxError):
            sandbox.bwrap_argv("/usr/bin/bwrap", str(bad), model, run, None, [], server_root=root)
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv("/usr/bin/bwrap", str(root / "llama-server"), model, run, None, [],
                           server_root=Path("relative/llama"))
    # without a server_root the old rule stays: only /usr
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv("/usr/bin/bwrap", str(root / "llama-server"), model, run, None, [])


def test_system_bwrap_comes_first(monkeypatch, tmp_path):
    root = make_bundle(tmp_path / "forest")
    monkeypatch.setattr(bundle, "ROOT", root)
    monkeypatch.setattr(bundle.bwrap, "__defaults__", (root,))
    monkeypatch.setattr(sandbox.shutil, "which", lambda name, path=None: "/usr/bin/bwrap")
    assert sandbox.bwrap_path() == "/usr/bin/bwrap"
    monkeypatch.setattr(sandbox.shutil, "which", lambda name, path=None: None)
    assert sandbox.bwrap_path() == str(root / "libexec" / "bwrap")


# ---------------------------------------------------------------- AppImage
@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
                "APPIMAGE", "APPDIR"):
        monkeypatch.delenv(var, raising=False)
    return h


@pytest.fixture
def mounted(tmp_path, monkeypatch, home):
    """A fake AppImage: a bundle folder as its runtime would mount it, and
    the AppImage file, with the variables the runtime sets."""
    root = make_bundle(tmp_path / ".mount_forest.abc123")
    shutil.copytree(REPO / "data", root / "data")
    image = tmp_path / "Apps" / "forest-9.9.9-x86_64.AppImage"
    image.parent.mkdir()
    image.write_bytes(b"\x7fELF fake")
    monkeypatch.setenv("APPDIR", str(root))
    monkeypatch.setenv("APPIMAGE", str(image))
    return root, image


def test_appimage_is_recognised_only_from_its_own_mount(mounted, monkeypatch, tmp_path):
    root, image = mounted
    assert bundle.appimage(root) == image
    assert bundle.appimage(tmp_path) is None                 # not a bundle
    monkeypatch.setenv("APPDIR", str(tmp_path))              # someone else's APPDIR
    assert bundle.appimage(root) is None
    monkeypatch.setenv("APPDIR", str(root))
    monkeypatch.setenv("APPIMAGE", "relative.AppImage")
    assert bundle.appimage(root) is None
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "gone.AppImage"))
    assert bundle.appimage(root) is None


def test_add_to_menu_and_uninstall_removes_it(mounted, home):
    root, image = mounted
    assert bundle.menu_state(image, root) == "none"
    bundle.add_to_menu(image, root)
    entry = home / ".local/share/applications/forest.desktop"
    icon = home / ".local/share/icons/hicolor/scalable/apps/forest.svg"
    text = entry.read_text()
    assert f'Exec="{image}"\n' in text and "Icon=forest" in text and bundle.ENTRY_MARK in text
    assert icon.read_bytes() == (REPO / "data/forest.svg").read_bytes()
    assert bundle.menu_state(image, root) == "this"
    assert bundle.menu_state(image.with_name("other.AppImage"), root) == "other"
    assert not list(entry.parent.glob(".forest*")) and not list(icon.parent.glob(".forest*"))
    # uninstall finds both and removes them; the AppImage file itself stays
    items = {it.label: it for it in uninstall.plan([])}
    assert not items["菜单项"].blocked and not items["图标"].blocked
    assert "程序" not in items
    assert uninstall.remove([items["菜单项"], items["图标"]]) == []
    assert not entry.exists() and not icon.exists() and image.exists()


# The original Forest drawing, byte-for-byte as installed by 0.1.
LEGACY_MENU_ICON = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">\n'
    b'  <rect width="64" height="64" rx="12" fill="#2f5d3a"/>\n'
    b'  <polygon points="22,10 8,38 36,38" fill="#7fbf7f"/>\n'
    b'  <polygon points="42,16 28,46 56,46" fill="#a8d8a0"/>\n'
    b'  <rect x="20" y="38" width="4" height="12" fill="#6b4a2b"/>\n'
    b'  <rect x="40" y="46" width="4" height="8" fill="#6b4a2b"/>\n'
    b'</svg>\n'
)


@pytest.mark.parametrize("previous_filename", [False, True])
def test_appimage_refreshes_only_its_older_menu_icon(mounted, previous_filename):
    root, image = mounted
    icon = bundle.menu_icon()
    assert not bundle.refresh_menu_icon(root)
    assert not icon.exists()
    bundle.add_to_menu(image.with_name("forest-1.0.1.AppImage") if previous_filename else image, root)
    assert not bundle.refresh_menu_icon(root)
    entry = bundle.menu_entry().read_bytes()
    icon.write_bytes(LEGACY_MENU_ICON)
    assert bundle.refresh_menu_icon(root)
    assert icon.read_bytes() == (root / "data" / "forest.svg").read_bytes()
    assert bundle.menu_entry().read_bytes() == entry


@pytest.mark.parametrize("different", ["unknown-icon", "icon-symlink", "entry-symlink", "other-app", "edited-entry"])
def test_appimage_menu_refresh_preserves_other_icons(mounted, tmp_path, different):
    root, image = mounted
    entry, icon = bundle.menu_entry(), bundle.menu_icon()
    bundle.add_to_menu(image, root)
    if different == "other-app":
        entry.write_text("[Desktop Entry]\nName=Other\nExec=/usr/bin/other\nIcon=forest\n")
    icon.write_bytes(b"my custom icon" if different == "unknown-icon" else LEGACY_MENU_ICON)
    if different == "edited-entry":
        with entry.open("ab") as f:
            f.write(b"# customized\n")
    if different in {"entry-symlink", "icon-symlink"}:
        target = entry if different == "entry-symlink" else icon
        points_to = tmp_path / "original"
        target.rename(points_to)
        target.symlink_to(points_to)
    original_icon = icon.read_bytes()
    original_entry = entry.read_bytes()
    assert not bundle.refresh_menu_icon(root)
    assert icon.read_bytes() == original_icon
    assert entry.read_bytes() == original_entry
    if different in {"entry-symlink", "icon-symlink"}:
        assert target.is_symlink()


@pytest.mark.parametrize("kind", ["localized", "old-Chinese", "custom", "symlink"])
def test_appimage_capitalizes_only_its_own_launcher(mounted, tmp_path, kind):
    root, image = mounted
    entry = bundle.menu_entry()
    bundle.add_to_menu(image.with_name("forest-previous.AppImage"), root)
    lines = entry.read_text().splitlines()
    if kind == "old-Chinese":
        lines = ["GenericName=人脉笔记" if line.startswith("GenericName=") else
                 "Comment=离线的人脉笔记管理" if line.startswith("Comment=") else line
                 for line in lines if not line.startswith(("GenericName[", "Comment[", "Keywords"))]
    if kind == "custom":
        lines.append("# personal edit")
    previous = ("\n".join(lines) + "\n").replace("\nName=Forest\n", "\nName=forest\n")
    entry.write_text(previous)
    if kind == "symlink":
        moved = tmp_path / "other.desktop"
        entry.rename(moved)
        entry.symlink_to(moved)
    if kind in {"custom", "symlink"}:
        assert not bundle.refresh_menu_name(root)
        assert entry.read_text() == previous
    else:
        assert bundle.refresh_menu_name(root)
        assert entry.read_text() == previous.replace("\nName=forest\n", "\nName=Forest\n")
        assert not bundle.refresh_menu_name(root)


def test_menu_entry_paths_are_quoted(mounted, tmp_path):
    root, _ = mounted
    odd = tmp_path / 'my "apps" $HOME' / "forest.AppImage"
    odd.parent.mkdir()
    odd.write_bytes(b"x")
    bundle.add_to_menu(odd, root)
    line = next(l for l in bundle.menu_entry().read_text().splitlines() if l.startswith("Exec="))
    assert line == r'Exec="' + str(odd.parent.parent).replace("\\", "\\\\") + r'/my \\"apps\\" \\$HOME/forest.AppImage"'
    with pytest.raises(OSError):
        bundle.add_to_menu(tmp_path / "bad\nname.AppImage", root)


def test_add_to_menu_never_follows_a_link(mounted, home, tmp_path):
    root, image = mounted
    target = tmp_path / "elsewhere.desktop"
    target.write_text("keep")
    entry = bundle.menu_entry()
    entry.parent.mkdir(parents=True)
    entry.symlink_to(target)
    with pytest.raises(OSError):
        bundle.add_to_menu(image, root)
    assert target.read_text() == "keep"


def test_uninstall_never_takes_another_programs_entry(home):
    entry = bundle.menu_entry()
    entry.parent.mkdir(parents=True)
    entry.write_text("[Desktop Entry]\nExec=/usr/bin/someone-else\n")
    item = next(it for it in uninstall.plan([]) if it.label == "菜单项")
    assert item.blocked


def test_running_from_the_appimage_protects_nothing_of_the_mount(mounted, monkeypatch):
    root, _ = mounted
    monkeypatch.setattr(uninstall, "REPO", root)
    assert uninstall.running_bundle()
    assert all(why == "笔记库" for _, why in uninstall.protected([]))


# ---------------------------------------------------------------- launcher
@pytest.mark.parametrize("env, want", [
    ({"QT_IM_MODULE": "fcitx", "WAYLAND_DISPLAY": "wayland-0"},
     {"QT_IM_MODULE": "", "QT_IM_MODULES": "wayland;ibus"}),
    ({"QT_IM_MODULE": "fcitx"}, {"QT_IM_MODULE": "", "QT_IM_MODULES": "ibus"}),
    ({"QT_IM_MODULE": "ibus"}, {"QT_IM_MODULE": "ibus", "QT_IM_MODULES": ""}),
    ({"QT_QPA_PLATFORMTHEME": "kde"}, {"QT_QPA_PLATFORMTHEME": "xdgdesktopportal"}),
    ({}, {"QT_QPA_PLATFORMTHEME": "xdgdesktopportal"}),
    ({"QT_QPA_PLATFORMTHEME": "qt6ct"}, {"QT_QPA_PLATFORMTHEME": "qt6ct"}),
    ({"PYTHONPATH": "/evil", "QT_PLUGIN_PATH": "/usr/lib64/qt6/plugins"},
     {"PYTHONPATH": "", "QT_PLUGIN_PATH": ""}),
])
def test_launcher_environment(tmp_path, env, want):
    root = tmp_path / "forest"
    (root / "bin").mkdir(parents=True)
    (root / "python/bin").mkdir(parents=True)
    launcher = root / "bin/forest"
    launcher.write_text(LAUNCHER.read_text())
    launcher.chmod(0o755)
    fake = root / "python/bin/python3.13"
    names = " ".join(want)
    fake.write_text("#!/bin/sh\necho \"$@\"\nfor n in " + names
                    + "; do eval \"printf '%s=%s\\n' $n \\\"\\${$n:-}\\\"\"; done\n")
    fake.chmod(0o755)
    r = subprocess.run([str(launcher), "/tmp/lib"], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", **env}, timeout=10)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[0] == "-I -B -m forest /tmp/lib"
    got = dict(line.split("=", 1) for line in lines[1:])
    assert got == want


@pytest.mark.parametrize(("probe", "args", "expected"), [
    (0, [], "python3.13"), (1, [], "forest-gtk"), (139, [], "forest-gtk"),
    (1, ["--qt"], "python3.13"), (1, ["library"], "python3.13"),
])
def test_appimage_uses_only_wayland(tmp_path, probe, args, expected):
    launcher = tmp_path / "bin/forest"
    launcher.parent.mkdir()
    shutil.copy2(LAUNCHER, launcher)
    interpreters = tmp_path / "python/bin"
    interpreters.mkdir(parents=True)
    for name in ("python3.13", "forest-gtk"):
        fake = interpreters / name
        fake.write_text("""#!/bin/sh
set -eu
test "$GDK_BACKEND" = wayland
test "$QT_QPA_PLATFORM" = wayland
test -z "${DISPLAY:-}"
if [ "$3" = -c ]; then
    echo probe >> "$LOG"
    exit "$PROBE"
fi
echo "${0##*/} $*" >> "$LOG"
""")
        fake.chmod(0o755)
    log = tmp_path / "log"
    env = dict(PATH="/usr/bin:/bin", PROBE=str(probe), LOG=str(log), DISPLAY=":0",
               WAYLAND_DISPLAY="wayland-0", GDK_BACKEND="x11", QT_QPA_PLATFORM="xcb")
    subprocess.run([launcher, *args], env=env, timeout=10, check=True)
    assert log.read_text().splitlines() == ([] if args else ["probe"]) + [
        " ".join([expected, "-I", "-B", "-m", "forest", *args])]


def test_system_gtk_keeps_host_typelibs_and_loaders(monkeypatch):
    monkeypatch.setattr("sys.executable", "/app/python/bin/python3.13")
    for key in ("GI_TYPELIB_PATH", "GSETTINGS_SCHEMA_DIR", "GDK_PIXBUF_MODULE_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("GSK_RENDERER", raising=False)

    def missing_library(name):
        raise OSError(name)

    monkeypatch.setattr("ctypes.CDLL", missing_library)
    bundle.prepare_gtk()
    assert os.environ["GSK_RENDERER"] == "cairo"
    for key in ("GI_TYPELIB_PATH", "GSETTINGS_SCHEMA_DIR", "GDK_PIXBUF_MODULE_FILE"):
        assert key not in os.environ
