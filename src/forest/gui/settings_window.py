"""The Settings window: 库 › 设置… (Ctrl+,).

HIG Settings (macOS): one separate window with a fixed toolbar of panes,
titled after the pane on show; changes apply at once, so there is no OK or
Cancel; it opens on the pane used last; minimize and maximize are off; Esc
and Ctrl+W close it.  It gathers what used to be spread over the 设置 menu,
a content page and dialogs:

- 通用 (General): 界面语言, and in the AppImage 应用菜单.
- 提醒 (Reminders): how many days ahead 「今天」 lists people.
- 本地模型 (Local Model): ``model_page.ModelPage`` as a pane.

``MainWindow.settings_window()`` makes it on first use and keeps it;
``open()`` shows the pane used last, ``open("model")`` a given pane.

``SettingsWindow(main_window, parent=None)`` reads and writes through the
main window: ``settings``, ``models``, ``_save_settings()``,
``action_ui_language(key)``,
``refresh_reminders()``, ``editor.refresh_promises()``, ``appimage`` and
``action_add_to_menu()``.  Nothing here touches the network or the notes.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (QColor, QIcon, QIconEngine, QKeySequence, QPainter,
                           QPainterPath, QPen, QPixmap, QShortcut)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QStackedWidget,
    QToolButton, QVBoxLayout, QWidget,
)

from .. import bundle
from .. import settings as settings_mod
from ..i18n import tr, tr_noop
from . import theme
from .editor import _Card, _label
from .model_page import ModelPage
from .widgets import ChevronCombo, Stepper

# (key, title, icon); the order of the toolbar.  Titles are window titles
# too, so Title Case in English.
PANES = (("general", tr_noop("通用"), "gear"),
         ("reminders", tr_noop("提醒"), "bell"),
         ("model", tr_noop("本地模型"), "chip"))
PANE_WIDTH = 640
DUE_MAX = 365


class _PaneIcon(QIconEngine):
    """A line icon for a pane button, drawn in the current palette so it
    follows light and dark appearance; the accent while its pane is shown."""

    def __init__(self, symbol: str):
        super().__init__()
        self.symbol = symbol

    def clone(self):
        return _PaneIcon(self.symbol)

    def paint(self, painter, rect, mode, state):
        t = theme.current()
        colour = QColor(t.accent if state == QIcon.State.On else t.secondary)
        if mode == QIcon.Mode.Disabled:
            colour = QColor(t.tertiary)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(colour, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        r = QRectF(rect)
        s = min(r.width(), r.height())
        c = r.center()
        if self.symbol == "gear":
            path = QPainterPath()
            teeth, outer, inner = 8, s * 0.40, s * 0.31
            for i in range(teeth * 4):
                a = (i / (teeth * 4)) * 2 * math.pi
                rad = outer if i % 4 in (1, 2) else inner
                p = QPointF(c.x() + rad * math.cos(a), c.y() + rad * math.sin(a))
                path.moveTo(p) if i == 0 else path.lineTo(p)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawEllipse(c, s * 0.12, s * 0.12)
        elif self.symbol == "bell":
            w, top, bottom = s * 0.30, c.y() - s * 0.30, c.y() + s * 0.20
            path = QPainterPath(QPointF(c.x() - w - s * 0.06, bottom))
            path.lineTo(c.x() - w, bottom - s * 0.08)
            path.lineTo(c.x() - w, c.y() - s * 0.05)
            path.cubicTo(c.x() - w, top - s * 0.02, c.x() + w, top - s * 0.02, c.x() + w, c.y() - s * 0.05)
            path.lineTo(c.x() + w, bottom - s * 0.08)
            path.lineTo(c.x() + w + s * 0.06, bottom)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawLine(QPointF(c.x(), top - s * 0.08), QPointF(c.x(), top - s * 0.01))
            painter.drawArc(QRectF(c.x() - s * 0.09, bottom - s * 0.06, s * 0.18, s * 0.18), 180 * 16, 180 * 16)
        else:   # chip: a processor with pins
            body = QRectF(c.x() - s * 0.26, c.y() - s * 0.26, s * 0.52, s * 0.52)
            painter.drawRoundedRect(body, s * 0.07, s * 0.07)
            painter.drawRoundedRect(body.adjusted(s * 0.13, s * 0.13, -s * 0.13, -s * 0.13), s * 0.03, s * 0.03)
            for k in (-0.12, 0.0, 0.12):
                x, y = c.x() + s * k, c.y() + s * k
                painter.drawLine(QPointF(x, body.top()), QPointF(x, body.top() - s * 0.10))
                painter.drawLine(QPointF(x, body.bottom()), QPointF(x, body.bottom() + s * 0.10))
                painter.drawLine(QPointF(body.left(), y), QPointF(body.left() - s * 0.10, y))
                painter.drawLine(QPointF(body.right(), y), QPointF(body.right() + s * 0.10, y))
        painter.restore()

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, size.width(), size.height()), mode, state)
        p.end()
        return pm


class _PaneButton(QToolButton):
    def __init__(self, key: str, title: str, symbol: str):
        super().__init__()
        self.key = key
        self.setObjectName("SettingsPaneButton")
        self.setText(title)
        self.setIcon(QIcon(_PaneIcon(symbol)))
        self.setIconSize(QSize(24, 24))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)


def _pane_column(*widgets: QWidget) -> QWidget:
    """A pane's content: cards and hints in one column, top-aligned."""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(28, 20, 28, 24)
    v.setSpacing(10)
    for x in widgets:
        v.addWidget(x)
    v.addStretch(1)
    return w


def _hint(text: str) -> QLabel:
    lab = _label(text, "Hint")
    lab.setWordWrap(True)
    lab.setContentsMargins(18, 0, 18, 0)
    return lab


def _left(w: QWidget) -> QWidget:
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(w)
    h.addStretch(1)
    return holder


class GeneralPane(QWidget):
    """界面语言 and, when run from an AppImage, 应用菜单."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.language = ChevronCombo()
        # Each language is named in itself, so it can be found in either UI.
        for key, label in (("", tr("跟随系统")), ("zh", "中文"), ("en", "English")):
            self.language.addItem(label, key)
        self.language.setMinimumWidth(180)
        self.language.activated.connect(self._language_chosen)
        card = _Card()
        card.add_row(tr("界面语言"), _left(self.language))
        # The row label sits on the holder, so name the control itself.
        self.language.setAccessibleName(tr("界面语言"))
        widgets: list[QWidget] = [card, _hint(tr("界面语言在 Forest 重新打开后生效。"))]

        # Only in the AppImage: an optional menu entry pointing at its file.
        self.menu_card = _Card()
        self.menu_state = _label("", "ReminderDetail")
        self.menu_state.setWordWrap(True)
        self.btn_menu = QPushButton(tr("添加到应用菜单"))
        self.btn_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_menu.clicked.connect(self._add_to_menu)
        row = QWidget()
        rh = QHBoxLayout(row)
        rh.setContentsMargins(0, 0, 0, 0)
        rh.setSpacing(12)
        rh.addWidget(self.menu_state, 1)
        rh.addWidget(self.btn_menu, 0, Qt.AlignmentFlag.AlignVCenter)
        self.menu_card.add_row(tr("应用菜单"), row)
        self.btn_menu.setAccessibleName(tr("添加到应用菜单"))
        self.menu_card.setVisible(self._image() is not None)
        widgets.append(self.menu_card)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_pane_column(*widgets))
        self.load()

    def _image(self):
        return getattr(self.main, "appimage", None)

    def load(self) -> None:
        s = self.main.settings
        self.language.setCurrentIndex(max(0, self.language.findData(s.ui_language)))
        image = self._image()
        self.menu_card.setVisible(image is not None)
        if image is not None:
            here = bundle.menu_state(image) == "this"
            self.menu_state.setText(tr("Forest 已在应用菜单的「办公」里。") if here
                                    else tr("在应用菜单里加一项，启动这个 AppImage。"))
            self.btn_menu.setVisible(not here)

    def _language_chosen(self, i: int) -> None:
        key = self.language.itemData(i)
        if key in settings_mod.UI_LANGUAGES and key != self.main.settings.ui_language:
            self.main.action_ui_language(key)
        if self.isVisible():
            self.load()

    def _add_to_menu(self) -> None:
        self.main.action_add_to_menu()
        self.load()


class RemindersPane(QWidget):
    """提前列出: applied at once, saved shortly after the last change."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.due = Stepper()
        self.due.setRange(1, DUE_MAX)
        self.due.setSuffix(tr(" 天"))
        self.due.setMinimumWidth(120)
        card = _Card()
        card.add_row(tr("提前列出"), _left(self.due))
        self.due.setAccessibleName(tr("提前列出"))
        self.due.setAccessibleDescription(tr("下次联系和待办截止日期在这么多天之内，就列在「即将到来」。联系频率在每个人的资料里设置。"))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.apply)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_pane_column(
            card,
            _hint(tr("下次联系和待办截止日期在这么多天之内，就列在「即将到来」。联系频率在每个人的资料里设置。")),
            _hint(tr("只影响「今天」里列出哪些人，不改任何文件。"))))
        self.load()
        self.due.valueChanged.connect(lambda _v: self._timer.start())

    def load(self) -> None:
        self.due.blockSignals(True)
        self.due.setValue(max(1, min(DUE_MAX, self.main.settings.due_days)))
        self.due.blockSignals(False)

    def apply(self) -> None:
        self._timer.stop()
        v = self.due.value()
        s = self.main.settings
        if v == s.due_days:
            return
        s.due_days = v
        self.main._save_settings()
        self.main.refresh_reminders()
        self.main.editor.refresh_promises()


class SettingsWindow(QWidget):
    """One Settings window for Forest (see the module docstring)."""

    def __init__(self, main_window, parent=None):
        super().__init__(parent if parent is not None else main_window)
        self.main = main_window
        # A window of its own (not a dialog): no minimize or maximize.
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.CustomizeWindowHint
                            | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setObjectName("SettingsWindow")

        # ---- toolbar of panes: fixed, always shows which pane is open
        self.toolbar = QFrame()
        self.toolbar.setObjectName("SettingsToolbar")
        tl = QHBoxLayout(self.toolbar)
        tl.setContentsMargins(12, 6, 12, 6)
        tl.setSpacing(4)
        tl.addStretch(1)
        # Not a Qt exclusive group: Tab stops at every pane button (HIG
        # Keyboards, Full Keyboard Access), and show_pane() keeps one checked.
        self.buttons: dict[str, _PaneButton] = {}
        for key, title, symbol in PANES:
            b = _PaneButton(key, tr(title), symbol)
            b.clicked.connect(lambda _=False, k=key: self.show_pane(k))
            self.buttons[key] = b
            tl.addWidget(b)
        tl.addStretch(1)

        self.general = GeneralPane(main_window)
        self.reminders = RemindersPane(main_window)
        self.model = ModelPage(main_window.models)
        # The model's own questions (download, trust, delete) come up over
        # this window while it is open, not behind it over the main window.
        ctl = main_window.models
        outer = ctl.parent_widget
        ctl.parent_widget = lambda: self if self.isVisible() else outer()
        self.panes: dict[str, QWidget] = {"general": self.general, "reminders": self.reminders,
                                          "model": self.model}
        self.stack = QStackedWidget()
        for key, _t, _s in PANES:
            self.stack.addWidget(self.panes[key])

        line = QFrame()
        line.setObjectName("SettingsToolbarLine")
        line.setFixedHeight(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.toolbar)
        lay.addWidget(line)
        lay.addWidget(self.stack, 1)

        # Esc and Ctrl+W close it; nothing is lost, every change is already in.
        keys = {QKeySequence("Esc"), QKeySequence("Ctrl+W"), *QKeySequence.keyBindings(QKeySequence.StandardKey.Close)}
        for key in keys:
            sc = QShortcut(key, self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(self.close)
        # Tab: the pane buttons, then the pane's own controls.
        order = [self.buttons[k] for k, _t, _s in PANES]
        for a, b in zip(order, order[1:]):
            QWidget.setTabOrder(a, b)

        # The pane shown last is kept for as long as Forest runs.
        self.pane = "general"
        self.show_pane(self.pane, focus=False)

    # ------------------------------------------------------------- panes
    def show_pane(self, key: str, focus: bool = True) -> None:
        if key not in self.panes:
            key = "general"
        self.pane = key
        for k, b in self.buttons.items():
            b.setChecked(k == key)
        pane = self.panes[key]
        self.stack.setCurrentWidget(pane)
        self.setWindowTitle(self.buttons[key].text())   # HIG: the title is the pane's
        if key == "general":
            self.general.load()
        elif key == "reminders":
            self.reminders.load()
        self._fit()
        if focus:
            self._focus_first(pane)

    def _focus_first(self, pane: QWidget) -> None:
        if key_widget := {"general": self.general.language, "reminders": self.reminders.due}.get(self.pane):
            key_widget.setFocus(Qt.FocusReason.TabFocusReason)
            return
        # 本地模型: the first control that can be used
        for w in (self.model.btn_start, self.model.btn_stop):
            if w.isVisibleTo(pane) and w.isEnabled():
                w.setFocus(Qt.FocusReason.TabFocusReason)
                return
        for row in self.model.rows.values():
            if row.radio.isEnabled():
                row.radio.setFocus(Qt.FocusReason.TabFocusReason)
                return

    def _fit(self) -> None:
        """The window takes the size of the pane on show (HIG: a settings
        window accommodates the current pane), within the screen."""
        avail = None
        screen = self.screen()
        if screen is not None:
            avail = screen.availableGeometry()
        if self.pane == "model":
            height = 760
        else:
            pane = self.panes[self.pane]
            pane.adjustSize()
            height = self.toolbar.sizeHint().height() + 1 + pane.sizeHint().height()
        width = PANE_WIDTH if self.pane != "model" else 720
        if avail is not None:
            height = min(height, int(avail.height() * 0.9))
            width = min(width, avail.width())
        self.setMinimumSize(min(width, 520), min(height, 300))
        self.resize(width, height)

    # ------------------------------------------------------------- window
    def open(self, pane: str | None = None) -> None:
        """Show the window on ``pane``, or on the pane shown last."""
        self.show_pane(pane or self.pane, focus=False)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()
        self._focus_first(self.panes[self.pane])

    def closeEvent(self, event) -> None:
        self.reminders.apply()      # a step still waiting to be applied
        super().closeEvent(event)
