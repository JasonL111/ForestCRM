"""Simulate only the grant mount, never claim a live desktop portal result."""
from pathlib import Path
from tempfile import TemporaryDirectory

from forest.gnome.library import Adw, Gio
from gnome_portal_grant import fixture_session, exercise
from gnome_portal_wayland import fixture

app = Adw.Application(application_id="io.github.jasonl111.Forest.GrantTest",
                      flags=Gio.ApplicationFlags.NON_UNIQUE)
assert app.register()
with TemporaryDirectory() as temp, fixture(Path(temp) / "grant") as (folder, token, password):
    with fixture_session(Path(temp), folder, "grant", token, password) as session:
        exercise(app, session)
print("Simulated directory grant passed. Real Wayland portal not exercised.")
