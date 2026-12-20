"""The version comes from the git tag alone (packaging/version.py)."""
import importlib.util
import re
import subprocess
import sys
import tomllib
import xml.dom.minidom
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "version.py"
METAINFO = ROOT / "flatpak" / "io.github.jasonl111.Forest.metainfo.xml"

_spec = importlib.util.spec_from_file_location("forest_packaging_version", SCRIPT)
version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(version)

NO_ENV = {"PATH": "/usr/bin:/bin"}


def git(repo: Path, *args: str) -> str:
    env = {**NO_ENV, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_AUTHOR_DATE": "2026-12-13T12:00:00Z", "GIT_COMMITTER_DATE": "2026-12-13T12:00:00Z"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


@pytest.fixture(params=["sha1", "sha256"])
def repo(tmp_path, request):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", f"--object-format={request.param}")
    (r / "src" / "forest").mkdir(parents=True)
    git(r, "commit", "-q", "--allow-empty", "-m", "one")
    return r


@pytest.fixture(autouse=True)
def git_env(monkeypatch):
    # the describe() calls below must not read the developer's git config
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def test_no_tag_gives_commit(repo):
    sha = git(repo, "rev-parse", "--short=7", "HEAD")
    assert version.describe(repo, NO_ENV) == f"0.0.0-g{sha}"


def test_tag_on_commit_is_the_version(repo):
    git(repo, "tag", "v1.0.0")
    assert version.describe(repo, NO_ENV) == "1.0.0"
    git(repo, "tag", "-a", "-m", "rc", "v1.1.0-rc1")
    git(repo, "tag", "notaversion")
    assert version.describe(repo, NO_ENV) in {"1.0.0", "1.1.0-rc1"}


def test_commits_after_a_tag(repo):
    git(repo, "tag", "v1.0.0")
    git(repo, "commit", "-q", "--allow-empty", "-m", "two")
    sha = git(repo, "rev-parse", "--short=7", "HEAD")
    v = version.describe(repo, NO_ENV)
    assert v == f"1.0.0-1-g{sha}"
    assert version.VALID.match(v)


def test_github_tag_run_wins_over_git(repo):
    env = {**NO_ENV, "GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/tags/v2.0.0-rc2"}
    assert version.describe(repo, env) == "2.0.0-rc2"
    # a branch run falls back to git
    env["GITHUB_REF"] = "refs/heads/main"
    assert version.describe(repo, env).startswith("0.0.0-g")


def test_forest_version_env_wins(repo):
    assert version.describe(repo, {**NO_ENV, "FOREST_VERSION": "3.1.4"}) == "3.1.4"


@pytest.mark.parametrize("bad", ["v1.0.0", "1.0", "1.0.0+local", '1.0.0-"x"', "1.0.0-a b"])
def test_rejects_what_is_not_a_version(repo, bad):
    with pytest.raises(version.VersionError):
        version.describe(repo, {**NO_ENV, "FOREST_VERSION": bad})
    with pytest.raises(version.VersionError):
        version.describe(repo, {**NO_ENV, "GITHUB_ACTIONS": "true", "GITHUB_REF": f"refs/tags/v{bad}"})


def test_outside_git(tmp_path):
    assert version.describe(tmp_path, NO_ENV) == "0.0.0-dev"


def test_stamp_writes_module(repo):
    git(repo, "tag", "v1.0.0")
    assert version.stamp(repo, NO_ENV) == "1.0.0"
    path = repo / "src" / "forest" / "_version.py"
    ns = {}
    exec(path.read_text(), ns)
    assert (ns["version"], ns["date"]) == ("1.0.0", "2026-12-13")   # the commit's day
    assert version.read_stamp(path) == ("1.0.0", "2026-12-13")
    version.stamp(repo, {**NO_ENV, "SOURCE_DATE_EPOCH": "0"})
    assert version.read_stamp(path) == ("1.0.0", "1970-01-01")


def test_read_stamp(tmp_path):
    assert version.read_stamp(tmp_path / "missing.py") is None
    (tmp_path / "bad.py").write_text('version = "1.0"\ndate = "2026-12-13"\n')
    with pytest.raises(version.VersionError):
        version.read_stamp(tmp_path / "bad.py")


def test_metainfo_gets_this_release():
    text = METAINFO.read_text()
    out = version.add_release(text, "1.0.0", "2026-12-13")
    assert '<release type="stable" version="1.0.0" date="2026-12-13"/>' in out
    rels = xml.dom.minidom.parseString(out).getElementsByTagName("release")
    assert rels[0].getAttribute("version") == "1.0.0"          # newest first
    assert version.add_release(out, "1.0.0", "2027-01-01") == out  # already there
    pre = version.add_release(text, "1.1.0-rc1", "2027-01-01")
    assert '<release type="development" version="1.1.0-rc1" date="2027-01-01"/>' in pre


def test_metainfo_with_empty_releases():
    out = version.add_release("<component>\n  <releases/>\n</component>\n", "1.0.0", "2026-12-13")
    rels = xml.dom.minidom.parseString(out).getElementsByTagName("release")
    assert [r.getAttribute("version") for r in rels] == ["1.0.0"]
    with pytest.raises(version.VersionError):
        version.add_release("<component/>", "1.0.0", "2026-12-13")


def test_metainfo_command(tmp_path):
    out = tmp_path / "share" / "x.metainfo.xml"
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), "metainfo", str(METAINFO), str(out)],
                       capture_output=True, text=True, env={**NO_ENV, "FOREST_VERSION": "9.9.9"})
    # a stamped src/forest/_version.py (from a local build) takes precedence
    v = r.stdout.strip()
    assert r.returncode == 0 and version.VALID.match(v)
    assert f'version="{v}"' in out.read_text()


def test_no_version_written_by_hand():
    """The tag is the only place: nothing in the repository names a release version."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert "version" not in project and "version" in project["dynamic"]
    init = (ROOT / "src" / "forest" / "__init__.py").read_text()
    assert re.findall(r'__version__ = "([^"]*)"', init) == ["0.0.0-dev"]
    for wf in (ROOT / ".github" / "workflows").glob("*.yml"):
        assert "pyproject.toml" not in wf.read_text(), wf.name
    assert "pyproject.toml" not in (ROOT / "packaging" / "build.sh").read_text()
    manifest = (ROOT / "flatpak" / "io.github.jasonl111.Forest.yml").read_text()
    assert "packaging/version.py metainfo" in manifest
    assert "share/metainfo\n" not in manifest   # the file is not copied unstamped


def test_forest_version_attribute():
    import forest
    assert version.VALID.match(forest.__version__)
