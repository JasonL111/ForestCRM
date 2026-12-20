"""Check GTK provenance and storage on a host without GTK or Adwaita."""
from pathlib import Path
import runpy

from forest import bundle

bundle.prepare_gtk()
from forest.gnome.library import Adw, GdkPixbuf
assert (bundle.ROOT / "gtk/share/locale/zh_CN/LC_MESSAGES/gtk40.mo").is_file()
assert (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 7)
assert GdkPixbuf.Pixbuf.new_from_file_at_scale(str(bundle.ROOT / "data/forest.svg"), 32, 32, True)
maps = Path("/proc/self/maps").read_text()
for lib in ("libgtk-4.so.1", "libadwaita-1.so.0", "libgirepository-1.0.so.1"):
    assert str(bundle.ROOT / "gtk/lib" / lib) in maps, lib
runpy.run_path("/library-test.py", run_name="__main__")
