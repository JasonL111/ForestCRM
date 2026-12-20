"""Run under Xvfb and D-Bus with a disposable library and synthetic input."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from forest import contacts_import as ci
from forest.gnome.library import Adw, Gio, Gtk, LibraryFlow
from forest.gnome import transfers
from forest.i18n import tr
from forest.vault import body
from gnome_lifecycle_smoke import settle
from gnome_smoke import widget_descendants


def rows(root, title):
    return [r for r in widget_descendants(root) if isinstance(r, Adw.ActionRow) and r.get_title() == title]


def actions(row):
    button = next(b for b in widget_descendants(row) if isinstance(b, Gtk.MenuButton))
    return {b.get_label(): b for b in widget_descendants(button.get_popover().get_child())
            if isinstance(b, Gtk.Button)}


def verify(app, root):
    flow = LibraryFlow(app)
    session = flow.session
    session.create(root)
    lib = session._active()
    lib.set_retention(7)
    with patch("forest.vault.trash.time.time", return_value=1700000000):
        lib.trash(lib.create_person("expired", "Expired"))
    flow.opened()
    w = flow.window
    settle()
    dialog = w.get_visible_dialog()
    assert dialog.get_default_response() == "later" and "1" in dialog.get_body()
    dialog.emit("response", "delete")
    dialog.force_close()
    settle()
    assert not lib.trashed()
    assert not w.rows and not w.read_failed
    bad = lib.people_dir / "bad.md"
    bad.write_bytes(b"\xff")
    w.reload_contacts()
    assert w.read_failed and not w.rows and w.list_status.get_title() == tr("无法读取联系人")
    ada = lib.create_person("ada", "Ada", [("aliases", ["Bluebell"]), ("org", "First"),
                                           ("email", [f"{i}@example.org" for i in range(20)])])
    ada.set_body("ORIGINAL")
    lib.save(ada)
    w.reload_contacts()
    assert w.scan_warning.get_revealed() and len(w.rows) == 1
    bad.unlink()
    w.scan_warning.emit("button-clicked")
    assert not w.read_failed and not w.scan_warning.get_revealed()
    for word in ("Ada", "Bluebell", "First", "0@example.org", "original", "absent"):
        w.search.set_text(word)
        w._filter()
        assert w.rows[0].get_visible() == (word != "absent")
    w._open_today_contact("ada")
    settle()
    source = root / "contacts.csv"
    token = Gio.Cancellable()

    def merge(line):
        source.write_text("Name,Phone,Email\n" + line + "\n")
        _, entries, people = transfers.preview(lib, source, token)
        entries[0].action = ci.MERGE
        message = transfers.write_contacts(lib, entries, people, token, lambda *args: None)
        w.reload_contacts()
        return message

    merge("Ada,5551234,")
    draft = w.profile_editor.draft
    assert "5551234" in draft.fields["phone"]
    draft.fields["location"] = "Paris"
    w.profile_editor.changed()
    w._save()
    assert not w.pending and lib.reload(ada).field("location") == "Paris"
    before = ada.path.read_bytes()
    message = merge("Ada,,new@example.org")
    assert transfers.capacity_warning(["email"]) in message
    assert tr("新建 {created} 人，合并 {merged} 人，跳过 {skipped} 人。",
              created=0, merged=0, skipped=1) in message
    assert before == ada.path.read_bytes()

    bob = lib.create_person("bob", "Bob")
    for direction in (body.MINE, body.THEIRS):
        bob.add_task("Review", date.today(), direction)
    lib.save(bob)
    w.views.set_visible_child_name("today")
    settle()
    mine, theirs = rows(w.today_view.groups, "Review")
    assert Gtk.test_accessible_has_property(mine, Gtk.AccessibleProperty.LABEL)
    assert tr("我答应对方的") in mine.get_subtitle()
    assert tr("对方答应我的") in theirs.get_subtitle()
    actions(theirs)[tr("标记完成")].emit("clicked")
    settle()
    assert [t.done for t in lib.reload(bob).tasks()] == [False, True]
    remaining, = rows(w.today_view.groups, "Review")
    remaining.emit("activated")
    settle()
    assert w.key == "bob"
    bob.path.chmod(0o444)
    w.views.set_visible_child_name("today")
    settle()
    remaining, = rows(w.today_view.groups, "Review")
    assert list(actions(remaining)) == [tr("打开联系人")]
    remaining.emit("activated")
    settle()
    assert not w.can_edit_contact and not w.followups.get_sensitive()
    w.views.set_visible_child_name("today")
    renamed = bob.path.rename(lib.people_dir / "renamed.md")
    w._refresh_today()
    w._open_today_contact("renamed")
    assert w.key == "renamed"
    renamed.unlink()
    w.views.set_visible_child_name("today")
    assert w.key is None and "renamed" not in session._paths

    second = lib.create_person("second", "Ada", [("org", "Second")])
    w.views.set_visible_child_name("capture")
    view = w.capture_preview
    text = "Ada喜欢园艺。"
    raw = dict(op="interests", value="园艺", source=text)
    view.draft.get_buffer().set_text(text * 2)
    view.offer(text * 2, [("ada", raw)])
    assert not view.proposals and view.filing.needs_review
    view.draft.get_buffer().set_text(text)
    view.offer(text, [("ada", raw), ("second", raw)])
    settle()
    first_row, second_row = view.rows
    assert "First" in first_row.person_heading.get_text() and "ada.md" in first_row.person_heading.get_text()
    assert "Second" in second_row.person_heading.get_text() and "second.md" in second_row.person_heading.get_text()
    view.selected[1].set_active(True)
    view.confirm()
    assert lib.reload(ada).body == "ORIGINAL" and "园艺" in lib.reload(second).body
    w._lock(show_landing=False)
    assert not session._search and not session.scan_errors and not w.rows
    w.destroy()
    session.close()


if __name__ == "__main__":
    app = Adw.Application(application_id="io.github.jasonl111.Forest.Integrity",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register()
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    with TemporaryDirectory() as directory:
        verify(app, Path(directory))
