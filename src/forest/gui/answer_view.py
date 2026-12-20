"""The 回答 box on the 助手 page: the model's answer as Markdown.

Model output is untrusted, so it goes through the same safe browser as the
note preview, with nothing to load from: no HTML (MarkdownNoHTML), every
image is blank (no file, data or remote URL is ever read), and a link opens
only after the usual confirmation, and only for http, https or mailto.

The box is as tall as its text and never scrolls by itself; the page
scrolls.  While an answer streams in, the pieces are gathered and drawn a
few times a second instead of once per token, and the box only grows, so
it neither jumps nor flashes.  Copying a selection gives plain text.
"""

from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import QEvent, QMimeData, QTimer, QUrl, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QPalette, QTextBlockFormat, QTextCharFormat, QTextCursor,
    QTextDocument, QTextFormat, QTextFrameFormat, QTextTable,
)
from PySide6.QtWidgets import QFrame, QSizePolicy

from ..i18n import tr
from .preview import SafeBrowser

# Redraw at most this often while the answer streams in (milliseconds).
STREAM_INTERVAL_MS = 80
KLIPPER_HINT = "x-kde-passwordManagerHint"
# GitHub's tables, lists and strikethrough, with any HTML shown as text.
MARKDOWN = (QTextDocument.MarkdownFeature.MarkdownNoHTML
            | QTextDocument.MarkdownFeature.MarkdownDialectGitHub)


class AnswerView(SafeBrowser):
    def __init__(self, parent=None, confirm: Callable[[str], bool] | None = None,
                 opener: Callable[[QUrl], object] | None = None):
        super().__init__(parent, confirm=confirm, opener=opener)
        self.setObjectName("AnswerText")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # Keyboard users reach the answer with Tab, select with Shift+arrows
        # and move between its links with Tab (HIG Accessibility: let people
        # use the keyboard alone).  It stays read-only.
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.TextSelectableByKeyboard
                                     | Qt.TextInteractionFlag.LinksAccessibleByMouse
                                     | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tr("回答"))
        # Optional display-only rewrite of the answer (the page turns cited
        # file names into people's names); markdown() keeps the model's text.
        self.rewrite: Callable[[str], str] | None = None
        self.viewport().setAutoFillBackground(False)
        self.document().setDocumentMargin(0)
        self.document().setIndentWidth(24)    # lists and quotes; Qt's 40 px is wide
        self._source = ""
        self._streaming = False
        self._shown = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(STREAM_INTERVAL_MS)
        self._timer.timeout.connect(self._render)
        self._render()

    # ------------------------------------------------------------ content
    def markdown(self) -> str:
        """The answer as the model wrote it."""
        return self._source

    def clear(self) -> None:
        self._timer.stop()
        self._source = ""
        self._streaming = False
        self._render()

    def set_markdown(self, text: str) -> None:
        """Show a whole answer at once."""
        self._timer.stop()
        self._source = text
        self._streaming = False
        self._render()

    def append(self, piece: str) -> None:
        """Add a streamed piece; it shows within STREAM_INTERVAL_MS."""
        self._source += piece
        self._streaming = True
        if not self._timer.isActive():
            self._timer.start()

    def finish(self) -> None:
        """The stream ended: draw what is left and fit the height exactly."""
        self._timer.stop()
        self._streaming = False
        self._render()

    def _render(self) -> None:
        if self._source != self._shown:
            self._shown = self._source
            self.blocked.clear()
            # The same document every time (a new one per redraw would pile
            # up); it has no base URL and SafeBrowser has no root, so every
            # image stays blank.
            text = self.rewrite(self._source) if self.rewrite else self._source
            self.document().setMarkdown(text, MARKDOWN)
            self._style()
        self._fit()

    def _style(self) -> None:
        """Qt's Markdown reader leaves paragraphs touching and draws tables
        in black; space the blocks, give code the app's own font (JetBrains
        Mono, then the Chinese font; the system's fixed-width font has no
        Chinese) on the input fields' soft fill, and draw tables and quotes
        in the page's own colours."""
        pal = self.palette()
        fill = pal.color(QPalette.ColorRole.AlternateBase)
        line = pal.color(QPalette.ColorRole.Midlight)
        quiet = QColor(pal.color(QPalette.ColorRole.Text))
        quiet.setAlphaF(0.72)
        fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        families = self.font().families() or [self.font().family()]
        gap = round(self.fontMetrics().height() * 0.55)
        doc = self.document()
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        block = doc.begin()
        while block.isValid():
            bfmt = block.blockFormat()
            fence = bfmt.hasProperty(QTextFormat.Property.BlockCodeFence)
            quote = bfmt.intProperty(QTextFormat.Property.BlockQuoteLevel) > 0
            in_table = QTextCursor(block).currentTable() is not None
            nxt = block.next()
            bf = QTextBlockFormat()
            if fence:
                bf.setBackground(fill)
                # one gap after the whole fenced block, none inside it
                last = not (nxt.isValid() and nxt.blockFormat().hasProperty(
                    QTextFormat.Property.BlockCodeFence))
                bf.setBottomMargin(gap if last else 0)
            elif in_table:
                pass
            elif block.textList() is not None:
                last = nxt.textList() is not block.textList()
                bf.setBottomMargin(gap if last else round(gap / 3))
            elif bfmt.headingLevel():
                bf.setTopMargin(gap if block.previous().isValid() else 0)
                bf.setBottomMargin(round(gap / 2))
            else:
                bf.setBottomMargin(gap)
            if not in_table:
                cur.setPosition(block.position())
                cur.mergeBlockFormat(bf)
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                code = fence or fmt.fontFixedPitch() or fixed in (fmt.fontFamilies() or [])
                if code or quote:
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    f = QTextCharFormat()
                    if code:
                        f.setFontFamilies(families)
                        f.setFontStyleHint(QFont.StyleHint.Monospace)
                        if not fence:
                            f.setBackground(fill)
                    if quote:
                        f.setForeground(quiet)
                    cur.mergeCharFormat(f)
                it += 1
            block = nxt
        for frame in doc.rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                tf = frame.format()
                tf.setBorder(1)
                tf.setBorderBrush(line)
                tf.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
                tf.setBorderCollapse(True)
                tf.setCellSpacing(0)
                tf.setCellPadding(5)
                tf.setBottomMargin(gap)
                frame.setFormat(tf)
        cur.endEditBlock()

    # ------------------------------------------------------------ height
    def _fit(self, grow_only: bool | None = None) -> None:
        doc = self.document()
        doc.setTextWidth(self.viewport().width())
        m = self.contentsMargins()
        need = math.ceil(doc.size().height()) + m.top() + m.bottom()
        if self._streaming if grow_only is None else grow_only:
            # Re-reading a half-written answer can make it a line shorter
            # for a moment (an open table or list); growing only keeps the
            # box and everything under it still.
            need = max(need, self.height())
        if need != self.height():
            self.setFixedHeight(need)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit(grow_only=False)      # a new width may need fewer lines

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.FontChange,
                            QEvent.Type.StyleChange):
            self._shown = None          # redraw with the new colours and font
            if hasattr(self, "_timer"):
                self._render()

    def wheelEvent(self, event) -> None:
        # The box never scrolls itself; let the page scroll.
        event.ignore()

    # ------------------------------------------------------------ copy
    def createMimeDataFromSelection(self) -> QMimeData:
        data = QMimeData()
        data.setText(self.textCursor().selection().toPlainText())
        data.setData(KLIPPER_HINT, b"secret")
        return data
