"""库 › 卸载 Forest…: only forest's own folders go, nothing else, no symlink is followed."""

import os
from pathlib import Path

import pytest

from forest import uninstall


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(var, raising=False)
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    share = h / ".local/share"
    (share / "forest/models").mkdir(parents=True)
    (share / "forest/models/m.gguf").write_bytes(b"x" * 5000)
    (share / "forest/model-hashes.json").write_text("{}")
    (h / ".config/forest").mkdir(parents=True)
    (h / ".config/forest/settings.json").write_text("{}")
    (h / ".local/state/forest").mkdir(parents=True)
    (h / ".local/state/forest/forest.log").write_text("x start\n")
    (run / "forest/run").mkdir(parents=True)
    (share / "applications").mkdir()
    (share / "applications/forest.desktop").write_text(
        "[Desktop Entry]\nName=forest\nExec=/opt/src/Forest/bin/forest\n")
    (share / "applications/other.desktop").write_text("[Desktop Entry]\nExec=/usr/bin/other\n")
    icons = share / "icons/hicolor/scalable/apps"
    icons.mkdir(parents=True)
    (icons / "forest.svg").write_bytes((uninstall.REPO / "data/forest.svg").read_bytes())
    (share / "other-app").mkdir()
    (share / "other-app/keep.txt").write_text("keep")
    (h / "notes/people").mkdir(parents=True)
    (h / "notes/people/chen-yu.md").write_text("陈雨\n")
    return h


def names(items):
    return [it.label for it in items]


def test_plan_lists_only_forest(home):
    items = uninstall.plan([str(home / "notes")])
    assert names(items) == ["模型和记录", "设置", "日志", "运行时", "菜单项", "图标"]
    assert all(not it.blocked for it in items)
    data = items[0]
    assert data.path == home / ".local/share/forest" and data.size >= 5000 and "其中模型" in data.detail
    assert (home / ".local/share/forest").exists()          # plan removes nothing


def test_remove_everything_and_nothing_else(home, tmp_path):
    items = uninstall.plan([str(home / "notes")])
    assert uninstall.remove(items) == []
    for it in items:
        assert not os.path.lexists(it.path)
    share = home / ".local/share"
    assert (share / "applications/other.desktop").exists()
    assert (share / "other-app/keep.txt").read_text() == "keep"
    assert (home / "notes/people/chen-yu.md").read_text() == "陈雨\n"
    assert (home / ".config").is_dir() and (tmp_path / "run").is_dir()
    assert uninstall.plan([]) == []


def test_symlinks_are_not_followed(home, tmp_path):
    outside = tmp_path / "elsewhere"
    (outside / "big").mkdir(parents=True)
    (outside / "big/model.gguf").write_bytes(b"m")
    (outside / "cfg").mkdir()
    (outside / "cfg/keep").write_text("k")
    os.symlink(outside / "big", home / ".local/share/forest/models/linked")
    cfg = home / ".config/forest"
    for f in cfg.iterdir():
        f.unlink()
    cfg.rmdir()
    os.symlink(outside / "cfg", cfg)
    items = uninstall.plan([])
    link = next(it for it in items if it.label == "设置")
    assert link.kind == "link"
    assert uninstall.remove(items) == []
    assert (outside / "big/model.gguf").read_bytes() == b"m"
    assert (outside / "cfg/keep").read_text() == "k"
    assert not os.path.lexists(cfg)


def test_library_inside_is_kept(home):
    lib = home / ".local/share/forest/notes"
    (lib / "people").mkdir(parents=True)
    (lib / "people/a.md").write_text("a")
    items = uninstall.plan([str(lib)])
    data = items[0]
    assert data.blocked and "笔记库" in data.blocked
    uninstall.remove(items)
    assert (lib / "people/a.md").read_text() == "a"
    assert not (home / ".config/forest").exists()


def test_foreign_menu_entry_is_kept(home):
    share = home / ".local/share"
    (share / "applications/forest.desktop").write_text("[Desktop Entry]\nExec=/usr/bin/forest-game\n")
    (share / "icons/hicolor/scalable/apps/forest.svg").write_text("<svg/>")
    items = uninstall.plan([])
    blocked = {it.label for it in items if it.blocked}
    assert blocked == {"菜单项", "图标"}
    uninstall.remove(items)
    assert (share / "applications/forest.desktop").exists()
    assert (share / "icons/hicolor/scalable/apps/forest.svg").exists()


def test_follows_xdg_variables(home, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg-home"
    (cfg / "forest").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    items = uninstall.plan([])
    assert next(it for it in items if it.label == "设置").path == cfg / "forest"
    uninstall.remove(items)
    assert not (cfg / "forest").exists() and cfg.is_dir()
    assert (home / ".config/forest").exists()                 # not the XDG one: left alone


def test_relative_xdg_is_ignored(home, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", "relative/dir")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "relative")
    items = uninstall.plan([])
    assert items[0].path == home / ".local/share/forest"
    assert "运行时" not in names(items)


@pytest.mark.parametrize("marker", ["people/a.md", "_template.md", "backup.forest"])
def test_untracked_libraries_survive_uninstall(home, marker):
    note = home / ".local/share/forest/restore" / marker
    note.parent.mkdir(parents=True)
    note.write_text("keep")
    items = uninstall.plan([])
    assert items[0].blocked
    uninstall.remove(items)
    assert note.read_text() == "keep"


def test_uninstall_rechecks_after_confirmation(home):
    items = uninstall.plan([])
    note = home / ".config/forest/other/people/keep.md"
    note.parent.mkdir(parents=True)
    note.write_text("keep")
    assert uninstall.remove(items)
    assert note.read_text() == "keep"


def test_menu_icon_of_an_earlier_version_is_ours(home):
    """After the icon changed, the menu icon an older forest installed still goes."""
    import hashlib
    icon = home / ".local/share/icons/hicolor/scalable/apps/forest.svg"
    old = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">\n'
           b'  <rect width="64" height="64" rx="12" fill="#2f5d3a"/>\n'
           b'  <polygon points="22,10 8,38 36,38" fill="#7fbf7f"/>\n'
           b'  <polygon points="42,16 28,46 56,46" fill="#a8d8a0"/>\n'
           b'  <rect x="20" y="38" width="4" height="12" fill="#6b4a2b"/>\n'
           b'  <rect x="40" y="46" width="4" height="8" fill="#6b4a2b"/>\n'
           b'</svg>\n')
    assert hashlib.sha256(old).hexdigest() in uninstall.EARLIER_ICONS
    icon.write_bytes(old)
    item = next(it for it in uninstall.plan([str(home / "notes")]) if it.label == "图标")
    assert not item.blocked
