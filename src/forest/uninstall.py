"""库 › 卸载 Forest…: find and remove what forest put on this machine.

What it removes, and nothing else:

* ``~/.local/share/forest``   models, the recorded model hashes
* ``~/.config/forest``        settings
* ``~/.local/state/forest``   the event log
* ``$XDG_RUNTIME_DIR/forest`` the socket directory (gone after logout anyway)
* the menu entry and icon from ``scripts/install-desktop.sh`` or from
  设置 › 添加到应用菜单 in the AppImage, if they are ours

(The XDG variables move these the same way the rest of forest does.)

Inside the Flatpak package the XDG variables point into
``~/.var/app/<app id>/``, so the first three are ``data/forest``,
``config/forest`` and ``.local/state/forest`` there.  The socket directory is
``~/.var/app/<app id>/.runtime``, and the package's ``cache`` folder
(fonts and shaders cached by Qt) is removed too.  The menu entry and icon
belong to Flatpak and are left to ``flatpak uninstall``.

What it never touches: the notes library, a git checkout forest runs from,
the AppImage file itself (the user is told where it is, to delete it after
quitting), the installed Flatpak app, and packages installed with zypper.
Each target is computed here, never taken
from a file or a setting; a target that is a symlink is removed as a link
without following it; a directory is removed with ``shutil.rmtree``, which
unlinks symlinks inside it instead of following them; a target that holds,
or sits inside, a protected folder is listed but not removed.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from . import bundle, flatpak, paths
from .i18n import tr, trn

APP = paths.APP
REPO = Path(__file__).resolve().parents[2]       # src/forest/uninstall.py -> checkout


@dataclass
class Item:
    label: str
    path: Path
    kind: str            # "dir", "file" or "link"
    size: int = 0
    detail: str = ""     # e.g. how much of it is models
    identity: tuple[int, int] | None = None
    blocked: str = ""    # why it is listed but will not be removed


def _data_home() -> Path:
    return paths.data_dir().parent


def _human(n: int) -> str:
    for unit, k in (("GB", 1000**3), ("MB", 1000**2), ("KB", 1000)):
        if n >= k:
            return f"{n / k:.1f} {unit}"
    return trn("{n} 字节", n)


def _size(p: Path) -> int:
    """Bytes under p, without following any symlink."""
    try:
        st = os.lstat(p)
    except OSError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size
    total = 0
    for root, dirs, files in os.walk(p, followlinks=False):
        for name in dirs + files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode):
                total += st.st_size
    return total


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _real(p: str | os.PathLike) -> Path | None:
    try:
        return Path(os.path.realpath(p))
    except (OSError, ValueError):
        return None


def protected(libraries: list[str]) -> list[tuple[Path, str]]:
    out = []
    for lib in libraries:
        r = _real(lib) if lib else None
        if r is not None:
            out.append((r, tr("笔记库")))
    if not running_bundle():
        out.append((REPO, tr("forest 程序所在的文件夹")))
    return out


def running_bundle() -> bool:
    """True when this forest runs from the AppImage (mounted read-only, or
    unpacked into a temporary folder that its runtime deletes)."""
    return bundle.active(REPO)


def _ours_desktop(p: Path) -> bool:
    try:
        text = p.read_text(encoding="utf-8", errors="replace")[:8192]
    except OSError:
        return False
    lines = text.splitlines()
    if bundle.ENTRY_MARK in lines:
        return True
    return any(line.startswith("Exec=") and line.split()[0].endswith("/bin/forest") for line in lines)


# Earlier Forest artwork still counts as ours when the desktop icon changes.
EARLIER_ICONS = bundle.EARLIER_ICONS


def _ours_icon(p: Path) -> bool:
    try:
        mine = (REPO / "data" / "forest.svg").read_bytes()
        theirs = p.read_bytes()
    except OSError:
        return False
    return theirs == mine or hashlib.sha256(theirs).hexdigest() in EARLIER_ICONS


def _contains_notes(path: Path) -> bool:
    """Protect even forgotten libraries, exports, and interrupted saves."""
    def fail(err):
        raise err
    try:
        for _, dirs, files in os.walk(path, followlinks=False, onerror=fail):
            if "people" in dirs or "vault.meta" in files or ".forest-trash" in dirs or any(n.lower().endswith((".md", ".forest"))
                                       or n.startswith(".forest-") for n in files):
                return True
    except (OSError, RecursionError):
        return True
    return False


def plan(libraries: list[str] = ()) -> list[Item]:
    """Everything forest put here, with sizes.  Nothing is removed."""
    targets: list[tuple[str, Path, str]] = [
        (tr("模型和记录"), paths.data_dir(), "dir"),
        (tr("设置"), paths.config_dir(), "dir"),
        (tr("日志"), paths.state_dir(), "dir"),
    ]
    run = os.environ.get("XDG_RUNTIME_DIR", "")
    in_flatpak = flatpak.inside()
    if in_flatpak:
        root = flatpak.runtime_root()
        if root is not None:
            targets.append((tr("运行时"), root, "dir"))
        targets.append((tr("缓存"), flatpak.app_dir() / "cache", "dir"))
    else:
        if run and os.path.isabs(run):
            targets.append((tr("运行时"), Path(run) / APP, "dir"))
        targets.append((tr("菜单项"), _data_home() / "applications" / f"{APP}.desktop", "file"))
        targets.append((tr("图标"), _data_home() / "icons" / "hicolor" / "scalable" / "apps" / f"{APP}.svg", "file"))
    private_dirs = {flatpak.app_dir() / "cache", flatpak.app_dir() / ".runtime"} if in_flatpak else set()

    keep = protected(list(libraries))
    home = _real(Path.home())
    items = []
    for label, p, want in targets:
        if not p.is_absolute() or (p.name not in (APP, f"{APP}.desktop", f"{APP}.svg")
                                   and p not in private_dirs):
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            items.append(Item(label, p, "link", 0, tr("是一个链接，只删链接本身"), identity=(st.st_dev, st.st_ino)))
            continue
        if want == "dir" and not stat.S_ISDIR(st.st_mode):
            continue
        if want == "file" and not stat.S_ISREG(st.st_mode):
            continue
        item = Item(label, p, want, _size(p), identity=(st.st_dev, st.st_ino))
        if want == "file" and not (_ours_desktop(p) if p.suffix == ".desktop" else _ours_icon(p)):
            item.blocked = tr("不是 forest 装的，不删")
        real = _real(p)
        if real is None or real == Path("/") or real == home:
            item.blocked = tr("位置不对，不删")
        else:
            for k, why in keep:
                if _overlaps(real, k):
                    item.blocked = tr("和{why}重叠，不删", why=why)
                    break
        if want == "dir" and not item.blocked and _contains_notes(p):
            item.blocked = tr("可能包含笔记库或未能检查全部内容，不删")
        if want == "dir" and p == paths.data_dir() and not item.blocked:
            models = _size(paths.models_dir())
            if models:
                item.detail = tr("其中模型 {models}", models=_human(models))
        if want == "dir" and label == tr("运行时") and not item.blocked:
            item.detail = tr("模型的 socket 放在这里")
        items.append(item)
    return items


def remove(items: list[Item]) -> list[tuple[Item, str]]:
    """Remove the items that are not blocked.  Returns (item, error) for failures."""
    failed = []
    for it in items:
        if it.blocked:
            continue
        try:
            st = os.lstat(it.path)
        except FileNotFoundError:
            continue
        except OSError as e:
            failed.append((it, type(e).__name__))
            continue
        try:
            if it.identity != (st.st_dev, st.st_ino):
                failed.append((it, tr("确认后路径已改变，未删除")))
                continue
            if it.kind == "dir":
                if not stat.S_ISDIR(st.st_mode) or _contains_notes(it.path):
                    failed.append((it, tr("可能包含笔记库，未删除")))
                    continue
            if it.kind != "dir":
                os.unlink(it.path)
            else:
                shutil.rmtree(it.path)
        except OSError as e:
            failed.append((it, type(e).__name__))
    return failed


def human_size(n: int) -> str:
    return _human(n)


def program_notes() -> list[tuple[str, str]]:
    """What the dialog lists as kept, besides the notes library: the program
    itself and how to remove it."""
    if flatpak.inside():
        app = flatpak.app_id()
        return [(tr("程序"), tr("Flatpak 应用 {app}。退出后在软件中心里卸载，或在终端运行 flatpak uninstall --delete-data {app}", app=app)),
                (tr("访问授权"), tr("你给过的笔记库访问授权由 Flatpak 保存，要清掉的话运行 flatpak permission-reset {app}", app=app))]
    return [(tr("程序"), tr("{folder}\n不需要的话，退出后自己删掉这个文件夹", folder=REPO)),
            (tr("软件包"), tr("用 zypper 装的 PySide6、llama.cpp 等，要卸的话用 zypper 自己卸"))]


def done_message() -> str:
    if flatpak.inside():
        return (tr("forest 放的东西都删掉了。笔记库没有动。应用本身还在，可以在软件中心里卸载，或运行 flatpak uninstall --delete-data {app}。",
                   app=flatpak.app_id()))
    return tr("forest 放的东西都删掉了。笔记库没有动。程序文件夹 {folder} 还在，不需要的话自己删掉。", folder=REPO)
