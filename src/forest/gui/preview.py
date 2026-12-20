"""Markdown with bounded local raster images and confirmed external links."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices, QImage, QTextDocument
from PySide6.QtWidgets import QTextBrowser

from ..vault.files import read_file
from .avatars import decode


class SafeBrowser(QTextBrowser):
    def __init__(self, parent=None, confirm: Callable[[str], bool] | None = None,
                 opener: Callable[[QUrl], object] | None = None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self._confirm = confirm or (lambda url: False)
        self._opener = opener or QDesktopServices.openUrl
        self._root = None
        self.asset_reader = None
        self.blocked: list[str] = []
        self.anchorClicked.connect(self._on_anchor)

    def show_markdown(self, text: str, base_dir: Path | None, *, root: Path | None = None) -> None:
        self.blocked.clear()
        self._root = root or base_dir
        # Documents cache resources. Never carry them across libraries.
        doc = QTextDocument(self)
        # Keep the margin the page set, so the text doesn't touch the card's
        # edge (HIG Layout: content keeps its margins).
        doc.setDocumentMargin(self.document().documentMargin())
        self.setDocument(doc)
        if base_dir is not None:
            doc.setBaseUrl(QUrl.fromLocalFile(str(base_dir) + "/"))
        doc.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownNoHTML |
                         QTextDocument.MarkdownFeature.MarkdownDialectGitHub)

    def loadResource(self, rtype: int, url: QUrl):
        if rtype == QTextDocument.ResourceType.ImageResource and self._root is not None:
            target = self.document().baseUrl().resolved(url)
            if target.isLocalFile() and not target.authority():
                try:
                    rel = Path(target.toLocalFile()).relative_to(self._root)
                    data = (self.asset_reader(rel, 8 * 1024 * 1024) if self.asset_reader
                            else read_file(self._root, rel, 8 * 1024 * 1024))
                    image = decode(data, 12_000_000)
                    if image is not None:
                        return image
                except (OSError, ValueError):
                    pass
        self.blocked.append(url.toString()[:256])
        # None lets Qt try its own file/data URL loader.
        blank = QImage(1, 1, QImage.Format.Format_ARGB32)
        blank.fill(Qt.GlobalColor.transparent)
        return blank

    def _on_anchor(self, url: QUrl) -> None:
        if not url.isValid() or url.userInfo():
            return
        if url.scheme() in ("https", "http"):
            if not url.host():
                return
        elif url.scheme() != "mailto" or url.authority() or not url.path():
            return
        target = bytes(url.toEncoded()).decode("ascii")
        if self._confirm(target):
            self._opener(url)
