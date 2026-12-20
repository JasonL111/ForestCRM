"""The 助手 page's 回答 box: Markdown from an untrusted model, streamed."""
from __future__ import annotations

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QFont, QGuiApplication, QTextDocument  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from forest.gui.answer_view import KLIPPER_HINT, AnswerView  # noqa: E402

ANSWER = """Hi **Wang Xiao**.

## Ideas

- a *coffee* set
- a book

| Gift | Price |
|---|---|
| coffee | 55 |

1. ask first
2. then pick

> no address in the notes

```
Happy New Year!
```
"""


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture()
def view(app):
    v = AnswerView()
    v.resize(480, 40)
    v.show()
    yield v
    v.close()
    v.deleteLater()


def test_markdown_is_formatted_not_raw(view):
    view.set_markdown(ANSWER)
    text = view.toPlainText()
    for raw in ("**", "## ", "|---|", "```", "> no"):
        assert raw not in text
    for shown in ("Wang Xiao", "Ideas", "coffee", "Gift", "no address", "Happy New Year!"):
        assert shown in text
    doc = view.document()
    assert doc.rootFrame().childFrames()            # the table is a real table
    heading = next(b for b in _blocks(doc) if b.text() == "Ideas")
    assert heading.blockFormat().headingLevel() == 2
    bold = next(f for f in _fragments(doc) if f.text() == "Wang Xiao")
    assert bold.charFormat().fontWeight() >= QFont.Weight.Bold
    assert view.markdown() == ANSWER                 # 复制 still gets what the model wrote


def test_code_uses_the_app_font(view):
    view.setFont(QFont(["JetBrains Mono", "Noto Sans CJK SC"]))
    view.set_markdown("say `hi 你好` then\n\n```\nprint(1)\n```\n")
    want = view.font().families()
    code = [f for f in _fragments(view.document()) if f.text() in ("hi 你好", "print(1)")]
    assert len(code) == 2
    for f in code:
        assert f.charFormat().fontFamilies() == want


def test_html_is_text_and_nothing_is_loaded(view):
    view.set_markdown('<b>bold?</b> <img src="file:///etc/passwd"> <script>x()</script>\n\n'
                      "![pic](https://example.com/track.png) ![local](file:///etc/hostname)"
                      " ![data](data:image/png;base64,iVBORw0KGgo=)\n")
    text = view.toPlainText()
    assert "<b>bold?</b>" in text and "<script>x()</script>" in text
    assert "<b>" not in view.toHtml() and "&lt;b&gt;" in view.toHtml()
    # Every image asks the view, and the view hands back a blank.
    assert sorted(view.blocked) == sorted(["https://example.com/track.png", "file:///etc/hostname",
                                           "data:image/png;base64,iVBORw0KGgo="])
    img = view.loadResource(QTextDocument.ResourceType.ImageResource, QUrl("file:///etc/hostname"))
    assert img.width() == 1 and img.height() == 1


def test_links_ask_first_and_only_web_or_mail(app):
    asked, opened = [], []
    v = AnswerView(confirm=lambda url: asked.append(url) or True, opener=opened.append)
    v.set_markdown("[a](https://example.com/x) <https://example.org> [m](mailto:a@example.com)")
    for url in ("javascript:alert(1)", "file:///etc/passwd", "forest:open", "https://user@example.com/"):
        v.anchorClicked.emit(QUrl(url))
    assert asked == [] and opened == []
    v.anchorClicked.emit(QUrl("https://example.com/x"))
    v.anchorClicked.emit(QUrl("mailto:a@example.com"))
    assert asked == ["https://example.com/x", "mailto:a@example.com"]
    assert len(opened) == 2
    no = AnswerView(opener=opened.append)              # no confirmation: never opens
    no.anchorClicked.emit(QUrl("https://example.com/x"))
    assert len(opened) == 2


def test_streaming_is_batched_and_only_grows(view, app, monkeypatch):
    renders = []
    real = view.document().setMarkdown
    monkeypatch.setattr(view.document(), "setMarkdown",
                        lambda *a: (renders.append(a[0]), real(*a))[1], raising=False)
    heights = []
    for i in range(0, len(ANSWER), 2):
        view.append(ANSWER[i:i + 2])
        QTest.qWait(3)
        heights.append(view.height())
    view.finish()
    pieces = len(range(0, len(ANSWER), 2))
    assert renders and len(renders) < pieces / 3    # a few redraws, not one per token
    assert renders[-1] == ANSWER
    assert all(b >= a for a, b in zip(heights, heights[1:]))   # never jumps back up
    assert view.height() >= view.document().size().height()


def test_box_is_exactly_as_tall_as_the_answer(view, app):
    view.set_markdown("one line")
    short = view.height()
    view.set_markdown("\n\n".join(f"paragraph {i}" for i in range(12)))
    tall = view.height()
    assert tall > short * 6
    assert abs(tall - view.document().size().height()) <= 1
    view.clear()
    assert view.toPlainText() == "" and view.height() <= short
    view.resize(240, view.height())                     # narrower: more lines
    view.set_markdown("word " * 60)
    narrow = view.height()
    view.resize(900, view.height())
    app.processEvents()
    assert view.height() < narrow


def test_copying_a_selection_gives_plain_text_marked_secret(view, app):
    view.set_markdown("**bold** and `code`")
    view.selectAll()
    view.copy()
    data = QGuiApplication.clipboard().mimeData()
    assert data.text() == "bold and code"
    assert not data.hasHtml()
    assert bytes(data.data(KLIPPER_HINT)) == b"secret"


def _blocks(doc):
    b = doc.begin()
    while b.isValid():
        yield b
        b = b.next()


def _fragments(doc):
    for b in _blocks(doc):
        it = b.begin()
        while not it.atEnd():
            yield it.fragment()
            it += 1
