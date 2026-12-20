"""G13 checks shared by both native builds. Only the standard library is needed."""
import json
import re
import runpy
import struct
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "flatpak"
APP = "io.github.jasonl111.Forest.Preview"


def verify():
    manifest = json.loads((PACKAGE / f"{APP}.json").read_text())
    assert manifest["app-id"] == APP
    assert (manifest["runtime"], manifest["runtime-version"], manifest["sdk"]) == (
        "org.gnome.Platform", "50", "org.gnome.Sdk")
    qt = (PACKAGE / "io.github.jasonl111.Forest.yml").read_text()
    allowed = set(re.findall(r"^  - (--\S+)$", qt, re.MULTILINE))
    grants = set(manifest["finish-args"])
    assert grants == {"--socket=wayland",
                      "--device=dri", "--share=network", "--socket=pulseaudio"}
    assert grants == allowed
    assert set(manifest["// permissions"]) == grants
    assert all(reason.strip() for reason in manifest["// permissions"].values())
    policy = runpy.run_path(str(PACKAGE / "gnome-preview-wayland-qa.py"))
    expected = {"sockets": "socket", "devices": "device", "shared": "share"}
    assert grants == {f"--{expected[k]}={v}" for k, values in policy["EXPECTED_CONTEXT"].items()
                      for v in values}
    sample = "[Context]\nshared=network;\nsockets=wayland;pulseaudio;\ndevices=dri;"
    policy["check_permissions"](sample)
    for unsafe in (sample.replace("wayland;", "wayland;fallback-x11;"),
                   sample.replace("wayland;", "wayland;x11;"), sample + "\nfilesystems=home;",
                   sample.replace("pulseaudio;", ""), sample.replace("wayland;", "wayland;ssh-auth;")):
        try:
            policy["check_permissions"](unsafe)
        except policy["CheckFailed"]:
            continue
        raise AssertionError("Unexpected grant accepted")
    desktop = (PACKAGE / f"{APP}.desktop").read_text().splitlines()
    assert f"Exec={manifest['command']}" in desktop and f"Icon={APP}" in desktop
    info = ElementTree.parse(PACKAGE / f"{APP}.metainfo.xml")
    assert info.findtext("id") == APP and info.findtext("launchable") == APP + ".desktop"
    assert info.findtext("requires/display_length") == "360"
    assert info.find("screenshots/screenshot[@type='default']/image") is not None
    for image in info.findall("screenshots/screenshot/image"):
        assert image.text.startswith("https://raw.githubusercontent.com/JasonL111/ForestCRM/")
        data = (PACKAGE / "screenshots" / Path(image.text).name).read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack(">II", data[16:24]) == (int(image.get("width")), int(image.get("height")))
    for tag in ("developer/name", "branding/color", "releases/release/description/p",
                "recommends/display_length", "content_rating[@type='oars-1.1']"):
        assert info.find(tag) is not None, tag


if __name__ == "__main__":
    verify()
