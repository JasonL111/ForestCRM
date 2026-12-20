"""Put the forest bundle together and make the AppImage.

Runs inside the "assemble" stage of packaging/Dockerfile, with the official
python:3.13 image's /usr/local Python, which becomes the bundled one.  Inputs:
the forest sources (--work), llama-server, bwrap, fonts and the AppImage
runtime from the earlier stages (--parts), and the checked wheels (--wheels)
and Chinese fonts (--fonts).
Output in --out:

    forest-<version>-x86_64.AppImage         runtime + squashfs image
    forest-<version>-x86_64.AppImage.sha256
    BUNDLE.json                              versions and sources

Layout inside the image (the AppDir; mounted read-only while forest runs):

    AppRun                -> bin/forest
    forest.desktop        menu entry (AppImage convention, Exec=forest)
    forest.svg, .DirIcon  icon
    bin/forest            launcher (packaging/launcher.sh)
    src/forest/           the application, as in the repository
    data/                 icon and menu entry template
    python/               CPython 3.13 with PySide6, PyYAML, cryptography
    llama/                llama-server (Vulkan) and its ggml libraries
    libexec/bwrap         bubblewrap, used only when the system has none
    fonts/                JetBrains Mono, Source Han Sans CN (SIL OFL)
    licenses/             licences of everything above
    BUNDLE.json           what went in
    MANIFEST.sha256       SHA-256 of every file, for `sha256sum -c`
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

PY = "python3.13"
PREFIX = Path("/usr/local")

# Parts of the standard library forest never uses.
STDLIB_DROP = {
    "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "lib2to3",
    "site-packages", "__pycache__", "venv", "sqlite3", "curses", "dbm", "turtle.py",
    "__phello__", "doctest.py", "pydoc.py",
}
DYNLOAD_DROP = re.compile(
    r"^(_tkinter|_bz2|_sqlite3|_dbm|_gdbm|readline|_curses|_curses_panel|_test|_xxtest|xxlimited|"
    r"xxsubtype|_ctypes_test|_testcapi|_testinternalcapi|_testbuffer|_testimportmultiple|"
    r"_testmultiphase|_testclinic|_testsinglephase|_testexternalinspection)")

# PySide6: the three modules forest imports, and what Qt needs at run time.
PYSIDE_KEEP = {"__init__.py", "_config.py", "_git_pyside_version.py", "py.typed", "support",
               "QtCore.abi3.so", "QtGui.abi3.so", "QtWidgets.abi3.so", "QtDBus.abi3.so",
               "libpyside6.abi3.so.6.12", "Qt", "PySide6_Essentials.json"}
QT_PLUGINS_KEEP = {
    "platforms": {"libqwayland.so", "libqoffscreen.so", "libqminimal.so"},
    "platformthemes": {"libqxdgdesktopportal.so"},
    "platforminputcontexts": {"libcomposeplatforminputcontextplugin.so",
                              "libibusplatforminputcontextplugin.so"},
    "imageformats": {"libqsvg.so", "libqico.so", "libqjpeg.so", "libqgif.so"},
    "iconengines": {"libqsvgicon.so"},
    "wayland-decoration-client": None,
    "wayland-graphics-integration-client": None,
    "wayland-shell-integration": {"libxdg-shell.so"},
}

# Shared libraries the bundle expects the system to have.  Any other library
# an ELF file needs must be in the bundle, or the build fails.
SYSTEM_LIBS = re.compile(
    r"^(linux-vdso|ld-linux-x86-64|libc|libm|libdl|libpthread|librt|libutil|libresolv|"
    r"libstdc\+\+|libgcc_s|libz|libzstd|liblzma|libffi|libexpat|libuuid|libssl|libcrypto|"
    r"libGL|libEGL|libOpenGL|libGLX|libgbm|libdrm|libvulkan|libfontconfig|libfreetype|"
    r"libgirepository-1\.0|libglib-2\.0|libgobject-2\.0|libgio-2\.0|libX11|libX11-xcb|libXext|"
    r"libxcb[a-z0-9-]*|libxkbcommon|libxkbcommon-x11|libwayland-client|libwayland-cursor|"
    r"libwayland-egl|libSM|libICE|libdbus-1|libselinux|libcap|libmtdev|libpcre2-8)\.so")


def run(*cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def is_elf(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def needed(p: Path) -> list[str]:
    out = subprocess.run(["readelf", "-d", str(p)], capture_output=True, text=True).stdout
    return re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out)


# ------------------------------------------------------------------ python
def copy_python(stage: Path) -> Path:
    py = stage / "python"
    (py / "bin").mkdir(parents=True)
    (py / "lib").mkdir()
    shutil.copy2(PREFIX / "bin" / PY, py / "bin" / PY)
    shutil.copy2(PREFIX / "lib" / "libpython3.13.so.1.0", py / "lib")

    def ignore(d, names):
        drop = {n for n in names if n in STDLIB_DROP or n.endswith((".pyc", ".a", ".exe"))}
        if d.endswith("lib-dynload"):
            drop |= {n for n in names if DYNLOAD_DROP.match(n)}
        if Path(d).name.startswith("config-3.13"):
            drop |= set(names)
        return drop

    shutil.copytree(PREFIX / "lib" / PY, py / "lib" / PY, ignore=ignore, symlinks=True)
    run("patchelf", "--set-rpath", "$ORIGIN/../lib", py / "bin" / PY)
    run(py / "bin" / PY, "-I", "-c", "import ssl, ctypes, zlib, lzma, hashlib, json; print('python ok')")
    return py


def install_wheels(py: Path, wheels: Path) -> Path:
    site = py / "lib" / PY / "site-packages"
    site.mkdir()
    whls = sorted(wheels.glob("*.whl"))
    run(sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-index",
        "--no-deps", "--no-compile", "--no-cache-dir", "--target", site, *whls)
    shutil.rmtree(site / "bin", ignore_errors=True)
    for rec in site.glob("*.dist-info/RECORD"):
        rec.unlink()                       # lists build paths; nothing reads it here
    for d in site.glob("*.dist-info/direct_url.json"):
        d.unlink()
    return site


def prune_pyside(site: Path) -> None:
    ps = site / "PySide6"
    for p in ps.iterdir():
        if p.name not in PYSIDE_KEEP:
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    qt = ps / "Qt"
    for name in ("qml", "translations", "metatypes", "libexec", "resources"):
        shutil.rmtree(qt / name, ignore_errors=True)
    plugins = qt / "plugins"
    for d in list(plugins.iterdir()):
        keep = QT_PLUGINS_KEEP.get(d.name, set())
        if d.name not in QT_PLUGINS_KEEP:
            shutil.rmtree(d)
            continue
        if keep is not None:
            for f in d.iterdir():
                if f.name not in keep:
                    f.unlink()
    # keep only the Qt libraries something left over actually needs
    libdir = qt / "lib"
    libs = {p.name: p for p in libdir.iterdir()}
    roots = [p for p in ps.rglob("*") if p.is_file() and is_elf(p) and p.parent != libdir]
    want: set[str] = set()
    todo = [n for r in roots for n in needed(r)]
    while todo:
        n = todo.pop()
        if n in libs and n not in want:
            want.add(n)
            todo.extend(needed(libs[n]))
    for name, p in libs.items():
        if name not in want and (p.is_file() or p.is_symlink()):
            p.unlink()
    print("Qt libraries kept:", ", ".join(sorted(want)))


# ------------------------------------------------------------------- app
def copy_app(stage: Path, work: Path, site: Path) -> None:
    ign = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(work / "src" / "forest", stage / "src" / "forest", ignore=ign)
    shutil.copytree(work / "data", stage / "data", ignore=ign)
    (stage / "bin").mkdir()
    shutil.copy2(work / "packaging" / "launcher.sh", stage / "bin" / "forest")
    # AppDir conventions: AppRun, the menu entry and the icon at the top.
    (stage / "AppRun").symlink_to("bin/forest")
    entry = (work / "data" / "forest.desktop.in").read_text().replace("@FOREST_BIN@", "forest")
    (stage / "forest.desktop").write_text(entry)
    shutil.copy2(work / "data" / "forest.svg", stage / "forest.svg")
    (stage / ".DirIcon").symlink_to("forest.svg")
    # site-packages -> ../../../../src  (python/lib/python3.13/site-packages)
    (site / "forest.pth").write_text("../../../../src\n")


# Chinese font: the archive build.sh checked (packaging/sources.txt), and the
# weights forest uses from it.
SOURCE_HAN = ("SourceHanSansCN-Regular.otf", "SourceHanSansCN-Medium.otf", "SourceHanSansCN-Bold.otf")


def copy_chinese_fonts(stage: Path, fonts: Path) -> None:
    import zipfile
    out, lic = stage / "fonts", stage / "licenses"
    with zipfile.ZipFile(fonts / "19_SourceHanSansCN.zip") as z:
        for name in SOURCE_HAN:
            (out / name).write_bytes(z.read(f"SubsetOTF/CN/{name}"))
        (lic / "SourceHanSans.txt").write_bytes(z.read("LICENSE.txt"))


def check_version(stage: Path, version: str) -> None:
    """The file name, BUNDLE.json and forest.__version__ all name one version."""
    stamped = stage / "src" / "forest" / "_version.py"
    want = f'version = "{version}"'
    if not stamped.is_file() or want not in stamped.read_text().splitlines():
        raise SystemExit(f"src/forest/_version.py does not say {want}; run packaging/version.py stamp")


def copy_parts(stage: Path, parts: Path) -> None:
    shutil.copytree(parts / "llama", stage / "llama", symlinks=True)
    shutil.copytree(parts / "libexec", stage / "libexec")
    shutil.copytree(parts / "fonts", stage / "fonts")
    lic = stage / "licenses"
    lic.mkdir()
    shutil.move(stage / "llama" / "LICENSE", lic / "llama.cpp.txt")
    shutil.move(stage / "libexec" / "bwrap.copyright", lic / "bubblewrap.txt")
    shutil.move(stage / "fonts" / "JetBrainsMono.copyright", lic / "JetBrainsMono.txt")
    shutil.copy2(PREFIX / "lib" / PY / "LICENSE.txt", lic / "Python.txt")
    # the runtime at the start of the AppImage file (libfuse 3 is LGPL-2.1;
    # its source is Ubuntu's libfuse3 package, and the runtime's is in forest's repository)
    for f in sorted((parts / "runtime-licenses").iterdir()):
        shutil.copy2(f, lic / f"runtime-{f.name}")


def collect_licenses(stage: Path, site: Path) -> None:
    lic = stage / "licenses"
    for dist in sorted(site.glob("*.dist-info")):
        for f in sorted(dist.rglob("*")):
            if f.is_file() and re.search(r"(LICEN[CS]E|COPYING|NOTICE)", f.name, re.I):
                shutil.copy2(f, lic / f"{dist.name.split('-')[0]}-{f.name}")


# ---------------------------------------------------------------- checks
def check_deps(stage: Path) -> list[str]:
    """Every NEEDED library is either inside the bundle or a system one."""
    bundled = {p.name for p in stage.rglob("*.so*")}
    system: set[str] = set()
    missing = []
    for p in sorted(stage.rglob("*")):
        if not (p.is_file() and not p.is_symlink() and is_elf(p)):
            continue
        for n in needed(p):
            if n in bundled:
                continue
            if SYSTEM_LIBS.match(n):
                system.add(n)
            else:
                missing.append(f"{p.relative_to(stage)}: {n}")
    if missing:
        raise SystemExit("libraries neither bundled nor expected on the system:\n  "
                         + "\n  ".join(missing))
    return sorted(system)


def compile_all(stage: Path) -> None:
    py = stage / "python" / "bin" / PY
    run(py, "-I", "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash",
        stage / "python" / "lib" / PY, stage / "src")


def normalize(stage: Path, epoch: int) -> None:
    for p in sorted(stage.rglob("*"), reverse=True) + [stage]:
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode):
            os.utime(p, (epoch, epoch), follow_symlinks=False)
            continue
        if stat.S_ISDIR(st.st_mode):
            mode = 0o755
        elif st.st_mode & 0o111:
            mode = 0o755
        else:
            mode = 0o644
        os.chmod(p, mode)
        os.utime(p, (epoch, epoch))


def manifest(stage: Path) -> None:
    lines = []
    for p in sorted(stage.rglob("*")):
        if p.is_file() and not p.is_symlink() and p.name != "MANIFEST.sha256":
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append(f"{h}  {p.relative_to(stage)}")
    (stage / "MANIFEST.sha256").write_text("\n".join(lines) + "\n")


def pkg_versions(*files: Path) -> dict[str, str]:
    out = {}
    for f in files:
        for line in f.read_text().splitlines():
            if line.strip():
                k, v = line.split(" ", 1)
                out[k] = v
    return out


def sources(work: Path) -> list[dict]:
    out = []
    for line in (work / "packaging" / "sources.txt").read_text().splitlines() \
            if (work / "packaging" / "sources.txt").exists() else []:
        if line and not line.startswith("#"):
            sha, name, url = line.split()
            out.append({"file": name, "sha256": sha, "url": url})
    return out


# ------------------------------------------------------------------ main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--parts", type=Path, required=True)
    ap.add_argument("--wheels", type=Path, required=True)
    ap.add_argument("--fonts", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())

    top = Path("/stage")
    stage = top / "forest"
    shutil.rmtree(top, ignore_errors=True)
    stage.mkdir(parents=True)

    py = copy_python(stage)
    site = install_wheels(py, a.wheels)
    shutil.copytree("/gi/usr/lib/python3/dist-packages/gi", site / "gi")
    prune_pyside(site)
    # Qt needs GLib's separately packaged threading shim on minimal desktops.
    # Keep it on Qt's own RUNPATH, outside the GTK interpreter's RPATH.
    shutil.copy2(a.parts / "libgthread-2.0.so.0", site / "PySide6/Qt/lib")
    copy_app(stage, a.work, site)
    check_version(stage, a.version)
    copy_parts(stage, a.parts)
    copy_chinese_fonts(stage, a.fonts)
    # forest itself: AGPL-3.0-or-later
    shutil.copy2(a.work / "LICENSE", stage / "licenses" / "forest.txt")
    shutil.copytree(a.work / "LICENSES", stage / "licenses", dirs_exist_ok=True)
    shutil.copy2(a.work / "THIRD_PARTY.md", stage / "licenses")
    collect_licenses(stage, site)
    shutil.copy2("/gi/usr/share/doc/python3-gi/copyright", stage / "licenses/PyGObject.txt")
    # The GTK interpreter alone inherits the private dependency search path.
    # Qt, llama-server and programs launched via exec keep their original ABI.
    shutil.copytree(a.parts / "gtk", stage / "gtk")
    gtk_python = py / "bin" / "forest-gtk"
    shutil.copy2(py / "bin" / PY, gtk_python)
    run("patchelf", "--force-rpath", "--set-rpath", "$ORIGIN/../lib:$ORIGIN/../../gtk/lib", gtk_python)
    system_libs = check_deps(stage)
    run(py / "bin" / PY, "-I", "-c",
        "import PySide6.QtWidgets, yaml, cryptography.hazmat.primitives.kdf.argon2, forest.paths;"
        "assert '/PySide6/Qt/lib/libgthread-2.0.so.0' in open('/proc/self/maps').read();"
        "print('imports ok', PySide6.__version__)")
    compile_all(stage)

    info = {
        "name": "forest",
        "default_ui": "GNOME",
        "gtk_patch": "gtk/licenses/gtk-dmabuf.patch",
        "gtk_build_packages": pkg_versions(stage / "gtk/packages.txt"),
        "version": a.version,
        "license": "AGPL-3.0-or-later",
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch)),
        "python": subprocess.run([py / "bin" / PY, "-I", "-c", "import sys; print(sys.version.split()[0])"],
                                 capture_output=True, text=True, check=True).stdout.strip(),
        "llama_cpp_commit": "f5e6915c28f10330885fcb9243a93ae98d3115ab",
        "llama_server_backends": ["Vulkan", "CPU"],
        "format": "AppImage (type 2, forest runtime with static libfuse 3)",
        "sources": sources(a.work),
        "distribution_packages": pkg_versions(a.parts / "pkg-versions-ubuntu.txt",
                                               a.parts / "pkg-versions-runtime.txt",
                                               Path("/pkg-versions-assemble.txt")),
        "system_libraries": system_libs,
    }
    (stage / "BUNDLE.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    normalize(stage, epoch)
    manifest(stage)
    normalize(stage, epoch)

    a.out.mkdir(parents=True, exist_ok=True)
    name = f"forest-{a.version}-x86_64.AppImage"
    image = top / "image.squashfs"
    # Reproducible: owners and times fixed (mksquashfs takes the times from
    # SOURCE_DATE_EPOCH in the environment), files in sorted order, no xattrs.
    run("mksquashfs", stage, image, "-noappend", "-all-root", "-no-xattrs", "-no-progress",
        "-comp", "zstd", "-Xcompression-level", "19", "-b", "1M",
        env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)}, stdout=subprocess.DEVNULL)
    out = a.out / name
    with open(out, "wb") as f:
        f.write((a.parts / "runtime").read_bytes())
        f.write(image.read_bytes())
    os.chmod(out, 0o755)
    os.utime(out, (epoch, epoch))
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    (a.out / f"{name}.sha256").write_text(f"{digest}  {name}\n")
    shutil.copy2(stage / "BUNDLE.json", a.out / "BUNDLE.json")
    unpacked = sum(p.stat().st_size for p in stage.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"{name}: {out.stat().st_size / 1e6:.1f} MB (unpacked {unpacked / 1e6:.0f} MB) sha256 {digest}")


if __name__ == "__main__":
    main()
