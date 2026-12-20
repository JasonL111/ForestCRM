"""Static checks for the GNOME tab icons (no GTK needed)."""

from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1] / "src/forest/gnome/icons"
ACTIONS = ROOT / "hicolor/scalable/actions"
TABS = ("contacts", "today", "assistant", "capture")
SVG = "{http://www.w3.org/2000/svg}"


def test_each_tab_has_exactly_one_icon():
    names = sorted(p.name for p in ACTIONS.glob("*.svg"))
    assert names == sorted(f"forest-preview-{tab}-symbolic.svg" for tab in TABS)


def test_icons_are_plain_16px_symbolic_svgs():
    for path in ACTIONS.glob("*.svg"):
        text = path.read_text(encoding="utf-8")
        root = ElementTree.fromstring(text)
        assert root.tag == f"{SVG}svg", path.name
        assert root.get("viewBox") == "0 0 16 16", path.name
        assert (root.get("width"), root.get("height")) == ("16", "16"), path.name
        tags = {el.tag for el in root.iter()}
        # Only plain shapes: no scripts, images, links, text or styles that
        # could load something or escape GTK's symbolic recoloring.
        assert tags <= {f"{SVG}svg", f"{SVG}g", f"{SVG}path"}, (path.name, tags)
        lowered = text.lower()
        for banned in ("href", "url(", "style", "<!doctype", "<!entity", "opacity"):
            assert banned not in lowered, (path.name, banned)
        fills = {el.get("fill") for el in root.iter() if el.get("fill")}
        assert fills == {"#2e3436"}, (path.name, fills)


def test_readme_records_source_and_license_for_every_icon():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for path in ACTIONS.glob("*.svg"):
        row = next((line for line in readme.splitlines() if f"`{path.name}`" in line), "")
        assert "Adwaita" in row and "LGPL-3.0" in row, path.name
