#!/usr/bin/env python3
"""forest's version comes from its git tag, and only from there.

    packaging/version.py                 print the version
    packaging/version.py stamp           write src/forest/_version.py, print the version
    packaging/version.py metainfo IN OUT copy the AppStream file, adding this version's <release>

Where the version comes from, first match wins:

1. FOREST_VERSION in the environment (a build that already knows it);
2. GITHUB_REF of a tag run in GitHub Actions: refs/tags/v1.2.3 -> 1.2.3;
3. a v* tag on the checked-out commit: v1.2.3 -> 1.2.3;
4. the nearest v* tag before it, as git describe writes it: 1.2.3-4-gabc1234;
5. a checkout with no v* tag (CI clones shallow): 0.0.0-gabc1234;
6. no git at all: 0.0.0-dev.

The builds run `stamp` before they copy the source (packaging/build.sh for the
AppImage, the flatpak workflow before flatpak-builder), so the package never
needs git.  Inside the Flatpak build, `metainfo` reads that stamped file.

Only the standard library; runs on Python 3.8 and newer (the Flatpak SDK's).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "src" / "forest" / "_version.py"
# 1.2.3 or 1.2.3-<pre-release or describe suffix>; nothing XML or a file name would trip on
VALID = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$")
FALLBACK = "0.0.0-dev"


class VersionError(Exception):
    pass


def _check(version: str, source: str) -> str:
    if not VALID.match(version):
        raise VersionError(f"{source} gives {version!r}, not a version like 1.2.3 or 1.2.3-rc1")
    return version


def _git(root: Path, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                           timeout=30, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else None


def describe(root: Path = ROOT, env=None) -> str:
    env = os.environ if env is None else env
    given = env.get("FOREST_VERSION", "").strip()
    if given:
        return _check(given, "FOREST_VERSION")
    ref = env.get("GITHUB_REF", "")
    if env.get("GITHUB_ACTIONS") == "true" and ref.startswith("refs/tags/v"):
        return _check(ref[len("refs/tags/v"):], ref)
    if _git(root, "rev-parse", "--is-inside-work-tree") != "true":
        return FALLBACK
    tag = _git(root, "describe", "--tags", "--exact-match", "--match", "v[0-9]*", "HEAD")
    if tag:
        return _check(tag[1:], f"tag {tag}")
    near = _git(root, "describe", "--tags", "--long", "--abbrev=7", "--match", "v[0-9]*", "HEAD")
    if near:
        return _check(near[1:], "git describe")
    sha = _git(root, "rev-parse", "--short=7", "HEAD")
    return _check(f"0.0.0-g{sha}", "git rev-parse") if sha else FALLBACK


def release_date(root: Path = ROOT, env=None) -> str:
    """YYYY-MM-DD (UTC) of the build: SOURCE_DATE_EPOCH, else the commit's time, else now."""
    env = os.environ if env is None else env
    epoch = env.get("SOURCE_DATE_EPOCH", "").strip()
    if not epoch:
        epoch = _git(root, "log", "-1", "--format=%ct") or ""
    seconds = int(epoch) if epoch.isdigit() else int(time.time())
    return time.strftime("%Y-%m-%d", time.gmtime(seconds))


def module_text(version: str, date: str) -> str:
    return ("# Written by packaging/version.py stamp from the git tag.  Not in git;\n"
            "# do not edit: the next build writes it again.\n"
            f'version = "{version}"\n'
            f'date = "{date}"\n')


def stamp(root: Path = ROOT, env=None) -> str:
    version = describe(root, env)
    target = root / "src" / "forest" / "_version.py"
    target.write_text(module_text(version, release_date(root, env)), encoding="utf-8")
    return version


def read_stamp(path: Path = MODULE) -> tuple[str, str] | None:
    """The (version, date) a build stamped, or None when nothing was stamped."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    found = dict(re.findall(r'^(version|date) = "([^"]*)"$', text, re.M))
    if "version" not in found or not re.match(r"^\d{4}-\d{2}-\d{2}$", found.get("date", "")):
        raise VersionError(f"{path} was not written by packaging/version.py stamp")
    return _check(found["version"], str(path)), found["date"]


def add_release(metainfo: str, version: str, date: str) -> str:
    """Add <release> for this version at the top of <releases>, unless one is there."""
    _check(version, "the version")
    if re.search(r'<release\b[^>]*\bversion="%s"' % re.escape(version), metainfo):
        return metainfo
    kind = "development" if "-" in version else "stable"
    m = re.search(r"^([ \t]*)<releases>[ \t]*\n", metainfo, re.M)
    if m:
        indent = m.group(1) + "  "
        line = f'{indent}<release type="{kind}" version="{version}" date="{date}"/>\n'
        return metainfo[:m.end()] + line + metainfo[m.end():]
    m = re.search(r"^([ \t]*)<releases\s*/>", metainfo, re.M)
    if m:
        indent = m.group(1)
        block = (f'{indent}<releases>\n'
                 f'{indent}  <release type="{kind}" version="{version}" date="{date}"/>\n'
                 f'{indent}</releases>')
        return metainfo[:m.start()] + block + metainfo[m.end():]
    raise VersionError("the metainfo file has no <releases> element")


def main(argv: list[str]) -> int:
    try:
        if not argv:
            print(describe())
        elif argv == ["stamp"]:
            print(stamp())
        elif len(argv) == 3 and argv[0] == "metainfo":
            stamped = read_stamp()
            version, date = stamped if stamped else (describe(), release_date())
            out = add_release(Path(argv[1]).read_text(encoding="utf-8"), version, date)
            Path(argv[2]).parent.mkdir(parents=True, exist_ok=True)
            Path(argv[2]).write_text(out, encoding="utf-8")
            print(version)
        else:
            print(__doc__.strip(), file=sys.stderr)
            return 2
    except VersionError as e:
        print(f"version.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
