"""Where a person's own picture lives: ``people/avatars/<stem>.jpg``.

The note itself is not changed.  The file name ties the picture to the
note, so setting or removing a picture never touches unsaved edits, and a
library opened in another Markdown editor keeps its notes as they were.

The picture is always one written by forest: a small square JPEG made from
pixels only (see ``forest.gui.avatars``), never the file the user picked.
Reading is bounded and never follows links; a picture that is missing,
too large or not decodable just falls back to the drawn letter avatar.
"""
from __future__ import annotations

from pathlib import Path

AVATAR_DIR = "avatars"
SUFFIX = ".jpg"
MAX_AVATAR_BYTES = 512 * 1024        # forest writes ~20 KB; this only stops absurd files
JPEG_MAGIC = b"\xff\xd8\xff"


def file_name(stem: str) -> str:
    """``<stem>.jpg``, checked to be one safe path component."""
    name = stem + SUFFIX
    if (not stem or stem.startswith(".") or "/" in stem or "\\" in stem or "\0" in stem
            or len(name.encode("utf-8", "surrogateescape")) > 255):
        raise ValueError("unsafe avatar name")
    return name


def relative(stem: str, people: str = "people") -> Path:
    """The picture's path relative to the library root."""
    return Path(people, AVATAR_DIR, file_name(stem))


def check_data(data: bytes) -> None:
    if not data.startswith(JPEG_MAGIC) or len(data) > MAX_AVATAR_BYTES:
        raise ValueError("not a forest avatar")
