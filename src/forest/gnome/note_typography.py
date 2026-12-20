"""Literal Notes reader with a small, non-interpreting typography layer."""
import re

from gi.repository import Gtk, Pango

_HEADING = re.compile(r"^ {0,3}(#{1,6})([ \t]+)\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)")


def _heading_style(style: str) -> tuple[Pango.Weight, float]:
    # A single selectable label cannot apply CSS classes to individual runs.
    # Read the theme's proportions, leaving font choice and scaling to GTK.
    body = Gtk.Label()
    sample = Gtk.Label(css_classes=[style])
    body_size = body.get_pango_context().get_font_description().get_size()
    font = sample.get_pango_context().get_font_description()
    return font.get_weight(), font.get_size() / body_size


def note_attributes(text: str) -> Pango.AttrList:
    """Style heading lines without changing source text or interpreting markup."""
    attrs = Pango.AttrList()
    attrs.insert(Pango.attr_line_height_new(1.16))
    styles = {}
    fence: tuple[str, int] | None = None
    offset = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        end = offset + len(body.encode("utf-8"))
        if marker := _FENCE.match(body):
            token, rest = marker.groups()
            if fence is None:
                fence = (token[0], len(token))
            elif token[0] == fence[0] and len(token) >= fence[1] and not rest.strip():
                fence = None
        elif fence is None and (heading := _HEADING.match(body)):
            # Zero-width glyphs hide the syntax, not the underlying characters.
            # A full Gtk.Label selection/copy still contains the original note.
            empty = Pango.Rectangle()
            prefix = Pango.attr_shape_new(empty, empty)
            prefix.start_index = offset
            prefix.end_index = offset + heading.end(2)  # Prefix is all ASCII.
            attrs.insert(prefix)
            style = {1: "title-3", 2: "title-4"}.get(len(heading[1]), "heading")
            if style not in styles:
                styles[style] = _heading_style(style)
            weight, scale = styles[style]
            for attr in (Pango.attr_weight_new(weight), Pango.attr_scale_new(scale)):
                attr.start_index, attr.end_index = offset, end
                attrs.insert(attr)
        offset += len(line.encode("utf-8"))
    return attrs
