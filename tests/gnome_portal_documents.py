"""CI: real Flatpak Documents FUSE, synthetic grant. No file chooser claim."""
from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory

from gnome_portal_wayland import APP, fixture

# Fixture credentials arrive via stdin, never via an extra filesystem permission.
PROBE = "__name__ = 'fixture_only'\n" + Path(__file__).with_name("gnome_portal_grant.py").read_text() + '''
from forest.harden import disable_core_dumps
disable_core_dumps()
from forest.gnome.library import Adw, Gio, GLib
from forest.gnome.folder_picker import _document_mount, _validated_path
from unittest.mock import patch
import json

case, doc, marker, password = json.loads(input())
mount = _document_mount(Gio, GLib).resolve(strict=True)
selected = mount / doc / NAME
if case == "writable":
    app = Adw.Application(application_id="io.github.jasonl111.Forest",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    path = _validated_path(str(selected), mount)
    with fixture_session(mount, path, doc, marker, password) as session:
        exercise(app, session)
else:
    with patch.object(PrivateLibrary, "unlock") as unlock:
        try:
            path = _validated_path(str(selected), mount)
            with fixture_session(mount, path, doc, marker, password):
                raise AssertionError("Unexpected access")
        except OSError:
            pass
        unlock.assert_not_called()
print("Documents grant verified:", case)
'''


def run(case, folder, token, password):
    rights = {"readonly": ["--allow-read", "--forbid-write"],
              "writable": ["--allow-read", "--allow-write"],
              "revoked": ["--forbid-read", "--forbid-write"]}
    exported = subprocess.check_output(
        ["flatpak", "document-export", "--transient", "--app=" + APP, *rights[case], folder],
        text=True).strip()
    doc = Path(exported).parent.name
    assert doc and Path(exported).name == folder.name
    subprocess.run(["flatpak", "run", "--user", "--command=python3", "--env=PYTHONPATH=/app/lib/forest",
                    "--env=GSK_RENDERER=cairo", APP, "-P", "-B", "-c", PROBE],
                   input=json.dumps([case, doc, token, password]) + "\n",
                   text=True, timeout=90, check=True)
    return doc


with TemporaryDirectory(prefix="forest-ci-") as temp, fixture(Path(temp) / "qa") as args:
    grant = run("readonly", *args)
    assert run("writable", *args) == grant
    assert run("revoked", *args) == grant
print("Host independently reopened the saved library")
