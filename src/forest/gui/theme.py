"""Look and feel: colour tokens, one style sheet, avatars.

The design language is calm and spacious: a tinted sidebar, white (or dark
grey) rounded cards on a soft background, a clear type scale and hairline
separators.  Light and dark follow the desktop's colour scheme, and the
accent colour is the desktop's own highlight colour.  No third-party
artwork is used.  Letters and digits use JetBrains Mono and Chinese uses
Source Han Sans (思源黑体); the system font covers everything else.  The
AppImage and the Flatpak ship both (SIL OFL); the AppImage loads them for
this process only.  Avatars are drawn, or are the person's own picture clipped to the
same circle.
"""

from __future__ import annotations

import re
import unicodedata
import zlib
from dataclasses import dataclass

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath,
    QPalette, QPixmap,
)
from PySide6.QtWidgets import QApplication, QStyleFactory, QWidget

from ..i18n import tr_noop
from ..settings import DEFAULT_CHINESE_FONT

DEFAULT_ACCENT = "#2f7de1"


@dataclass(frozen=True)
class Tokens:
    dark: bool
    window: str
    sidebar: str
    card: str
    field: str          # input background on hover / focus
    hairline: str
    border: str
    text: str
    secondary: str
    tertiary: str
    accent: str
    accent_text: str
    accent_soft: str
    danger: str
    warn_bg: str
    warn_text: str
    chip: str

    @property
    def focus_ring(self) -> str:
        """Keyboard focus: the accent, as macOS draws it.  On a control that is
        itself filled with the accent (a primary button) the ring is drawn in a
        darker or lighter accent so it still shows."""
        return self.accent

    @property
    def focus_on_accent(self) -> str:
        return _mix(self.accent, self.text, 0.55)

    @property
    def list_unfocused(self) -> str:
        """A selected list row while the list does not have keyboard focus:
        neutral grey, so the accent stays a sign of focus."""
        return _mix(self.sidebar, self.text, 0.13 if self.dark else 0.10)

    @property
    def selection(self) -> str:
        """Shared highlight for the active page and the selected contact."""
        return _mix(self.sidebar, self.accent, 0.24 if self.dark else 0.15)


def _mix(a: str, b: str, t: float) -> str:
    ca, cb = QColor(a), QColor(b)
    r = round(ca.red() + (cb.red() - ca.red()) * t)
    g = round(ca.green() + (cb.green() - ca.green()) * t)
    bl = round(ca.blue() + (cb.blue() - ca.blue()) * t)
    return QColor(r, g, bl).name()


def tokens(dark: bool, accent: str = DEFAULT_ACCENT) -> Tokens:
    # Keep accent labels readable on cards and primary buttons in both schemes.
    def luminance(hex_color):
        def linear(v):
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b, _ = QColor(hex_color).getRgbF()
        return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)

    target = "#ffffff" if dark else "#000000"
    for step in range(21):
        candidate = _mix(accent, target, step / 20)
        if (luminance(candidate) >= 0.48 if dark else luminance(candidate) <= 0.105):
            accent = candidate
            break
    if dark:
        return Tokens(
            dark=True, window="#1c1c1d", sidebar="#232324", card="#282829",
            field="#323233", hairline="#363637", border="#46464a",
            text="#f2f2f4", secondary="#b4b4b8", tertiary="#929296",
            accent=accent, accent_text="#101114", accent_soft=_mix("#282829", accent, 0.28),
            danger="#ff9189", warn_bg="#3a3020", warn_text="#f3cf8a", chip="#3a3a3e",
        )
    return Tokens(
        dark=False, window="#f6f6f8", sidebar="#ececf0", card="#ffffff",
        field="#f2f2f5", hairline="#e7e7ec", border="#d6d6dc",
        text="#1d1d1f", secondary="#59595e", tertiary="#75757a",
        accent=accent, accent_text="#ffffff", accent_soft=_mix("#ffffff", accent, 0.14),
        danger="#b62d25", warn_bg="#fff4dc", warn_text="#7a5310", chip="#eeeef2",
    )


# ------------------------------------------------------------- detection
def system_is_dark(app: QGuiApplication | None = None) -> bool:
    app = app or QGuiApplication.instance()
    try:
        scheme = app.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except AttributeError:
        pass
    return app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def system_accent(app: QGuiApplication | None = None) -> str:
    app = app or QGuiApplication.instance()
    c = app.palette().color(QPalette.ColorRole.Accent) if hasattr(QPalette.ColorRole, "Accent") \
        else app.palette().color(QPalette.ColorRole.Highlight)
    # Ignore greys and near-black/near-white highlights: they make poor accents.
    if c.hsvSaturation() < 60 or not 60 < c.value() <= 255:
        return DEFAULT_ACCENT
    return c.name()


GREEN = "#34a853"
GREEN_TEXT = "#1e7e34"
GREEN_TEXT_DARK = "#7ad48f"


# ------------------------------------------------------------------ font
# Chinese uses Source Han Sans (SIL OFL), shipped in the AppImage and the
# Flatpak; run from a checkout it is used when installed.  The first name is
# the bundled family; the others are the same design installed under
# another name.  Settings that still name another font fall back to it.
CHINESE_FONTS = {
    "sourcehan": (tr_noop("思源黑体"), ("Source Han Sans CN", "Source Han Sans SC", "Source Han Sans",
                             "Noto Sans CJK SC")),
}
# Kept per font so that a second Chinese font, if one is ever added, gets
# its own entry in Qt's fallback cache (keyed by the first family alone).
_STRATEGY = {"sourcehan": QFont.StyleStrategy.PreferQuality}
LATIN_FAMILIES = ("JetBrains Mono", "JetBrains Mono NL")
# Every value on the profile starts at the same x.  A text field draws its
# text VALUE_PAD px inside a 1 px (transparent) border, so anything else in
# the value column (chips, read-only values, the flat "add" buttons) keeps
# its text or its edge VALUE_INSET px in from the column.
VALUE_PAD = 8
VALUE_INSET = VALUE_PAD + 1


def font_families(system_family: str, installed, chinese: str = DEFAULT_CHINESE_FONT) -> list[str]:
    """JetBrains Mono for letters and digits, then the chosen Chinese font,
    then the system font for anything both lack.  Qt falls back glyph by
    glyph along this list, and JetBrains Mono has no Chinese characters, so
    Chinese text comes from the Chinese font."""
    have = {f.casefold(): f for f in installed}
    chosen = []
    for f in LATIN_FAMILIES:
        if f.casefold() in have:
            chosen.append(have[f.casefold()])
            break
    _label, names = CHINESE_FONTS.get(chinese, CHINESE_FONTS[DEFAULT_CHINESE_FONT])
    for f in names:
        if f.casefold() in have:
            chosen.append(have[f.casefold()])
            break
    return chosen + [f for f in [system_family] if f and f not in chosen]


def load_bundled_fonts() -> list[str]:
    """Register the bundle's font files with Qt (this process only, nothing
    is installed).  Returns the families that were added."""
    from .. import bundle
    added: list[str] = []
    for f in bundle.font_files():
        fid = QFontDatabase.addApplicationFont(str(f))
        if fid >= 0:
            added += [n for n in QFontDatabase.applicationFontFamilies(fid) if n not in added]
    return added


def ui_font(base: QFont, chinese: str = DEFAULT_CHINESE_FONT) -> QFont:
    """``base`` (the system UI font) with JetBrains Mono and the chosen
    Chinese font in front when they are installed."""
    families = font_families(base.family(), QFontDatabase.families(), chinese)
    f = QFont(base)
    if families and families != base.families():
        f.setFamilies(families)
    f.setStyleStrategy(_STRATEGY.get(chinese, _STRATEGY[DEFAULT_CHINESE_FONT]))
    return f


# ----------------------------------------------------------------- apply
class Theme:
    """Applies tokens to the application and keeps following the system scheme."""

    def __init__(self, app: QApplication, chinese: str = DEFAULT_CHINESE_FONT):
        self.app = app
        load_bundled_fonts()
        self.accent = system_accent(app)
        if "Fusion" in QStyleFactory.keys():
            app.setStyle("Fusion")
        self.system_font = QFont(app.font())
        self.chinese = ""
        self.set_chinese(chinese)
        self.t = tokens(system_is_dark(app), self.accent)
        self.apply()
        from . import popups
        self.popups = popups.install(app)
        try:
            app.styleHints().colorSchemeChanged.connect(self._on_scheme)
        except AttributeError:
            pass

    def set_chinese(self, chinese: str) -> None:
        """Use another Chinese font (a key of CHINESE_FONTS) from now on.
        Widgets follow at once; drawn pixmaps are redrawn by their owners."""
        if chinese not in CHINESE_FONTS:
            chinese = DEFAULT_CHINESE_FONT
        if chinese == self.chinese:
            return
        self.chinese = chinese
        base = QFont(self.system_font)
        if base.pointSizeF() < 10.5:
            base.setPointSizeF(10.5)
        self.app.setFont(ui_font(base, chinese))
        if hasattr(self, "t"):
            self.apply()

    def _on_scheme(self, *_a) -> None:
        dark = system_is_dark(self.app)
        if dark != self.t.dark:
            self.t = tokens(dark, self.accent)
            self.apply()

    def apply(self) -> None:
        self.app.setPalette(palette(self.t))
        self.app.setStyleSheet(stylesheet(self.t, self.chinese, max(1.0, self.system_font.pointSizeF() / 10.5)))
        for w in self.app.topLevelWidgets():
            w.update()


def current() -> Tokens:
    app = QApplication.instance()
    th = getattr(app, "_forest_theme", None) if app else None
    if th is not None:
        return th.t
    return tokens(system_is_dark(app) if app else False)


def install(app: QApplication, chinese: str = DEFAULT_CHINESE_FONT) -> Theme:
    th = Theme(app, chinese)
    app._forest_theme = th
    return th


def palette(t: Tokens) -> QPalette:
    p = QPalette()
    R = QPalette.ColorRole
    p.setColor(R.Window, QColor(t.window))
    p.setColor(R.WindowText, QColor(t.text))
    p.setColor(R.Base, QColor(t.card))
    p.setColor(R.AlternateBase, QColor(t.field))
    p.setColor(R.Text, QColor(t.text))
    p.setColor(R.Button, QColor(t.card))
    p.setColor(R.ButtonText, QColor(t.text))
    p.setColor(R.Highlight, QColor(t.accent))
    p.setColor(R.HighlightedText, QColor(t.accent_text))
    p.setColor(R.ToolTipBase, QColor(t.card))
    p.setColor(R.ToolTipText, QColor(t.text))
    p.setColor(R.PlaceholderText, QColor(t.tertiary))
    p.setColor(R.Link, QColor(t.accent))
    p.setColor(R.Mid, QColor(t.border))
    p.setColor(R.Midlight, QColor(t.hairline))
    if hasattr(R, "Accent"):
        p.setColor(R.Accent, QColor(t.accent))
    for role in (R.WindowText, R.Text, R.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(t.tertiary))
    return p


def stylesheet(t: Tokens, chinese: str = DEFAULT_CHINESE_FONT, scale: float = 1.0) -> str:
    css = f"""
QMainWindow, QDialog {{ background: {t.window}; }}
QToolTip {{ background: {t.card}; color: {t.text}; border: 1px solid {t.border};
            border-radius: 6px; padding: 4px 8px; }}

QMenuBar {{ background: {t.window}; color: {t.text}; border: none; padding: 2px 6px; }}
QMenuBar::item {{ padding: 4px 10px; border-radius: 6px; background: transparent; }}
QMenuBar::item:selected {{ background: {t.field}; }}
QMenu {{ background: {t.card}; color: {t.text}; border: 1px solid {t.border};
         border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 6px 22px 6px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {t.accent}; color: {t.accent_text}; }}
QMenu::item:disabled {{ color: {t.tertiary}; }}
QMenu::separator {{ height: 1px; background: {t.hairline}; margin: 5px 8px; }}
QStatusBar {{ background: {t.window}; color: {t.secondary}; border: none; }}
QStatusBar::item {{ border: none; }}
QSplitter::handle {{ background: {t.hairline}; }}
QSplitter::handle:horizontal {{ width: 1px; }}

/* sidebar */
#Sidebar {{ background: {t.sidebar}; }}
#SearchField {{ background: {t.field if t.dark else "#ffffff"}; border: 1px solid {t.hairline};
               border-radius: 9px; padding: 6px 10px; color: {t.text};
               selection-background-color: {t.accent}; }}
#SearchField:focus {{ border: 2px solid {t.accent}; padding: 5px 9px; }}
#TagFilter {{ background: transparent; border: none; color: {t.secondary};
             padding: 3px 6px; font-weight: 600; }}
#TagFilter:hover {{ color: {t.text}; }}
#TagFilter QAbstractItemView {{ background: {t.card}; color: {t.text}; border: 1px solid {t.border};
                               border-radius: 8px; padding: 4px; outline: 0;
                               selection-background-color: {t.accent}; selection-color: {t.accent_text}; }}
#PeopleList {{ background: transparent; border: none; }}
#SidebarFooter {{ color: {t.secondary}; font-size: 12px; }}
#SidebarTitle {{ color: {t.text}; font-size: 15px; font-weight: 700; }}
QPushButton#AddButton {{ background: transparent; border: none; color: {t.secondary};
                         font-size: 18px; padding: 0 6px; min-height: 0; border-radius: 6px; }}
QPushButton#AddButton:hover {{ background: {t.field if not t.dark else t.chip}; color: {t.text}; }}
QPushButton#NavRow {{ background: transparent; border: 1px solid transparent; border-radius: 9px; padding: 0;
                      min-height: 36px; text-align: left; }}
QPushButton#NavRow:hover {{ background: {_mix(t.sidebar, t.text, 0.06)}; }}
QPushButton#NavRow:checked {{ background: {t.selection}; }}
QPushButton#NavRow:focus {{ border: 2px solid {t.focus_ring}; }}
QPushButton#NavRow {{ border-width: 2px; }}
QPushButton#AddButton:focus {{ border: 2px solid {t.focus_ring}; padding: 0 4px; }}
#TagFilter:focus {{ border: 2px solid {t.focus_ring}; border-radius: 6px; padding: 1px 4px; }}
#NavText {{ color: {t.text}; font-weight: 400; background: transparent; }}
#NavText[on="true"] {{ color: {t.accent}; font-weight: 600; }}
#NavBadge {{ color: {t.secondary}; font-weight: 600; background: transparent; }}
#NavBadge[on="true"] {{ color: {t.text}; }}
#SectionLabel {{ color: {t.secondary}; font-size: 12px; font-weight: 600; letter-spacing: 0.5px; }}

/* content */
#Content {{ background: {t.window}; }}
#Card {{ background: {t.card}; border: 1px solid {t.hairline}; border-radius: 14px; }}
#CardTitle {{ color: {t.text}; font-size: 17px; font-weight: 600; }}
#Hairline {{ background: {t.hairline}; border: none; max-height: 1px; min-height: 1px; }}
#FieldLabel {{ color: {t.secondary}; font-size: 13px; }}
#FieldHint {{ color: {t.secondary}; }}
#Display {{ color: {t.text}; font-size: 26px; font-weight: 600; }}
#Subtitle {{ color: {t.secondary}; font-size: 14px; }}
#QuestionEdit {{ background: {t.field}; border: 1px solid transparent; border-radius: 10px;
                 padding: 6px 8px; color: {t.text}; font-size: 14px; }}
#QuestionEdit:focus {{ background: {t.card}; border: 2px solid {t.accent}; padding: 5px 7px; }}
#AnswerText {{ color: {t.text}; font-size: 14px; background: transparent; border: none;
               selection-background-color: {t.accent}; selection-color: {t.accent_text}; }}
#Card QComboBox {{ background: {t.field}; border: 1px solid transparent; border-radius: 7px;
                  padding: 4px 10px; color: {t.text}; }}
#Card QComboBox:hover {{ border: 1px solid {t.hairline}; }}
#Card QComboBox::drop-down {{ border: none; width: 22px; }}
#Card QComboBox QAbstractItemView {{ background: {t.card}; color: {t.text}; border: 1px solid {t.border};
                                    border-radius: 8px; padding: 4px; outline: 0;
                                    selection-background-color: {t.accent}; selection-color: {t.accent_text}; }}
#Hint {{ color: {t.secondary}; font-size: 12px; }}
#EmptyTitle {{ color: {t.secondary}; font-size: 20px; font-weight: 600; }}
#EmptyText {{ color: {t.secondary}; font-size: 13px; }}
#ReminderTitle {{ color: {t.text}; font-size: 14px; }}
#ReminderDetail {{ color: {t.secondary}; font-size: 12px; }}
#UninstallPath {{ color: {t.text}; font-size: 12px; }}
#Pill {{ border-radius: 10px; padding: 2px 9px; font-size: 12px; font-weight: 600;
         background: {t.chip}; color: {t.secondary}; }}
#Pill[tone="overdue"] {{ background: {_mix(t.card, t.danger, 0.16)}; color: {t.danger}; }}
#Pill[tone="today"] {{ background: {t.text}; color: {t.window}; }}
#Pill[tone="soon"] {{ background: transparent; color: {t.secondary}; }}
#Pill[tone="ready"] {{ background: {_mix(t.card, GREEN, 0.18)}; color: {GREEN_TEXT_DARK if t.dark else GREEN_TEXT}; }}
#Pill[tone="neutral"] {{ background: {t.chip}; color: {t.secondary}; }}
#StatusTitle {{ color: {t.text}; font-size: 17px; font-weight: 600; }}
#ThinProgress {{ background: {t.hairline}; border: none; border-radius: 2px; max-height: 4px; min-height: 4px; }}
#ThinProgress::chunk {{ background: {t.accent}; border-radius: 2px; }}
#Card QRadioButton, #Card QCheckBox {{ color: {t.text}; background: transparent; spacing: 9px; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 9px;
                           border: 1px solid {t.border}; background: {t.card}; }}
QRadioButton::indicator:checked {{ border: 5px solid {t.text}; background: {t.card}; width: 8px; height: 8px; }}
QRadioButton::indicator:disabled {{ background: {t.hairline}; }}
QRadioButton::indicator:checked:disabled {{ border-color: {_mix(t.card, t.text, 0.55)}; background: #ffffff; }}
QSpinBox {{ background: {t.field}; border: 1px solid transparent; border-radius: 7px;
            padding: 5px 24px 5px 8px; color: {t.text}; selection-background-color: {t.accent}; }}
QSpinBox:hover {{ border: 1px solid {t.hairline}; }}
QSpinBox:focus {{ background: {t.card}; border: 2px solid {t.focus_ring}; padding: 4px 23px 4px 7px; }}
QSpinBox:disabled {{ color: {t.tertiary}; }}
QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 20px; border: none;
                                             background: transparent; }}
QSpinBox::up-button {{ subcontrol-position: top right; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; }}
QSpinBox::up-arrow, QSpinBox::down-arrow {{ image: none; width: 0; height: 0; }}
#Verbatim {{ color: {t.tertiary}; font-style: italic; padding: 6px {VALUE_INSET}px; }}
#RemoveField {{ color: {t.tertiary}; background: transparent; border: none; font-size: 15px; padding: 0 6px; }}
#RemoveField:hover {{ color: {t.danger}; }}

#Card QLineEdit {{ background: transparent; border: 1px solid transparent; border-radius: 7px;
                   padding: 5px {VALUE_PAD}px; color: {t.text}; selection-background-color: {t.accent}; }}
#Card QLineEdit:hover {{ background: {t.field}; }}
#Card QLineEdit:focus {{ background: {t.card}; border: 2px solid {t.accent}; padding: 4px {VALUE_PAD - 1}px; }}
#Card QLineEdit:read-only {{ color: {t.secondary}; }}
#Card QLineEdit:read-only:hover {{ background: transparent; }}
#Card QLineEdit:read-only:focus {{ background: transparent; border: 1px solid transparent; padding: 5px {VALUE_PAD}px; }}
QLineEdit[invalid="true"], #Card QLineEdit[invalid="true"] {{ border: 2px solid {t.danger}; padding: 4px {VALUE_PAD - 1}px; }}
#Card QPushButton#AddField, #Card QPushButton#AddImportantDate {{ padding-left: {VALUE_INSET}px; padding-right: {VALUE_INSET}px; }}
#Card QLineEdit#LanguageEdit {{ background: {t.field}; padding: 4px 10px; }}
#Card QLineEdit#LanguageEdit:focus {{ background: {t.card}; padding: 3px 9px; }}
#Card QLineEdit#LanguageEdit[invalid="true"] {{ border: 2px solid {t.danger}; padding: 3px 9px; }}

QToolButton[chip] {{ background: {t.chip}; color: {t.text}; border: none; border-radius: 11px;
                     padding: 3px 10px; }}
QToolButton[chip]:hover {{ background: {t.accent_soft}; }}
QToolButton[chip]:disabled {{ color: {t.secondary}; }}
QToolButton#CalendarButton {{ background: transparent; border: 1px solid transparent; color: {t.text};
                              padding: 4px 6px; border-radius: 6px; }}
QToolButton#CalendarButton:hover {{ background: {t.field}; }}
QToolButton#CalendarButton:disabled {{ color: {t.tertiary}; }}

/* buttons */
QPushButton {{ background: {t.card}; color: {t.text}; border: 1px solid {t.border};
               border-radius: 8px; padding: 6px 14px; min-height: 18px; }}
QPushButton:hover {{ background: {t.field}; }}
QPushButton:pressed {{ background: {t.hairline}; }}
QPushButton:disabled {{ color: {t.tertiary}; border-color: {t.hairline}; }}
QPushButton[primary="true"] {{ background: {t.accent}; color: {t.accent_text}; border: 1px solid transparent;
                               font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: {_mix(t.accent, t.text, 0.10)}; }}
QPushButton[primary="true"]:disabled {{ background: {t.field}; border-color: {t.hairline};
                                        color: {t.tertiary}; }}
QPushButton[pill="true"] {{ border-radius: 15px; padding: 6px 16px; }}
QPushButton[danger="true"] {{ color: {t.danger}; }}
QPushButton[flat="true"] {{ background: transparent; border: 1px solid transparent; color: {t.text}; }}
QPushButton[flat="true"]:hover {{ background: {t.field}; }}
QPushButton[flat="true"][danger="true"] {{ color: {t.danger}; }}
QPushButton[flat="true"]:disabled, QPushButton[flat="true"][danger="true"]:disabled,
#CapturePage QPushButton[flat="true"]:disabled {{ color: {t.tertiary}; background: transparent; }}
QPushButton[danger="true"]:disabled {{ color: {t.tertiary}; }}

QPushButton[primary="true"]:pressed, #CapturePage QPushButton[primary="true"]:pressed {{
    background: {_mix(t.accent, t.text, 0.24)}; }}
QPushButton#PersonAvatar {{ background: transparent; padding: 0; border: 2px solid transparent; border-radius: 38px; }}
QPushButton#PersonAvatar:hover {{ border-color: {t.secondary}; }}
QPushButton#PersonAvatar:focus {{ border-color: {t.accent}; }}
/* segmented control */
#Segmented {{ background: {t.field if not t.dark else "#1f1f21"}; border-radius: 9px; }}
#Segmented QPushButton {{ background: transparent; border: none; border-radius: 7px;
                          padding: 5px 10px; color: {t.secondary}; font-weight: 400; }}
#Segmented QPushButton:checked {{ font-weight: 600; background: {t.card if not t.dark else t.chip}; color: {t.text};
                                  border: 1px solid {t.hairline}; }}

/* body */
#BodyEdit, #Preview {{ background: {t.card}; border: 1px solid {t.hairline}; border-radius: 14px;
                       color: {t.text}; selection-background-color: {t.accent};
                       selection-color: {t.accent_text}; }}
#PromiseText {{ color: {t.text}; font-size: 14px; padding: 1px 0; }}
#PromiseText[done="true"] {{ color: {t.tertiary}; text-decoration: line-through; }}
#ColumnHead {{ color: {t.tertiary}; font-size: 12px; }}
#ExchangeDate {{ color: {t.secondary}; font-size: 13px; }}
#ExchangeText {{ color: {t.text}; font-size: 14px; }}
#ExchangeMeta {{ color: {t.secondary}; font-size: 14px; }}
#PromiseNote {{ color: {t.secondary}; font-size: 12px; }}
#PromiseGroup {{ color: {t.text}; font-size: 14px; font-weight: 600; }}
QToolButton#RowMenu {{ background: transparent; border: none; border-radius: 6px; color: {t.secondary};
                       padding: 0 6px; font-size: 16px; }}
QToolButton#RowMenu:hover {{ background: {t.field}; color: {t.text}; }}
QToolButton#RowMenu::menu-indicator {{ image: none; width: 0; }}
QPushButton#RowAction {{ background: {t.accent_soft}; color: {t.accent}; border: 1px solid transparent;
                         border-radius: 12px; padding: 3px 12px; min-height: 18px; font-size: 13px;
                         font-weight: 600; }}
QPushButton#RowAction:hover {{ background: {_mix(t.accent_soft, t.accent, 0.08)}; }}
/* keyboard focus: a 2 px accent ring everywhere (HIG Focus and selection);
   padding drops by the extra border width so nothing moves */
QPushButton:focus, QPushButton[flat="true"]:focus {{ border: 2px solid {t.focus_ring}; padding: 5px 13px; }}
QPushButton[pill="true"]:focus {{ padding: 5px 15px; }}
QPushButton[primary="true"]:focus {{ border: 2px solid {t.focus_on_accent}; }}
QPushButton#RowAction:focus {{ border: 2px solid {t.focus_ring}; padding: 2px 11px; }}
QToolButton:focus {{ border: 2px solid {t.focus_ring}; }}
QToolButton[chip]:focus {{ padding: 1px 8px; }}
QToolButton#CalendarButton:focus {{ padding: 3px 5px; }}
QToolButton#RowMenu:focus {{ padding: 0 4px; }}
#Segmented QPushButton:focus {{ border: 2px solid {t.focus_ring}; padding: 3px 8px; }}
#Card QComboBox:focus {{ border: 2px solid {t.focus_ring}; padding: 3px 9px; }}
#BodyEdit:focus {{ border: 2px solid {t.focus_ring}; }}
#DialogCard QLineEdit:focus {{ border: 2px solid {t.focus_ring}; border-radius: 6px; padding: 5px 2px; }}
#RemoveField:focus {{ border: 2px solid {t.focus_ring}; border-radius: 6px; padding: 0 4px; }}
QRadioButton::indicator:focus {{ border: 2px solid {t.focus_ring}; width: 14px; height: 14px; }}
QRadioButton::indicator:checked:focus {{ border: 5px solid {t.focus_ring}; width: 8px; height: 8px; }}
QCheckBox::indicator:focus {{ border: 2px solid {t.focus_ring}; border-radius: 4px; }}
QLabel[tone="error"], #Hint[tone="error"] {{ color: {t.danger}; }}
#UndoBar {{ background: {t.chip}; border-radius: 10px; }}
#UndoText {{ color: {t.text}; background: transparent; }}
#Card QLineEdit#PromiseInput {{ background: {t.field}; padding: 5px 10px; }}
#Card QLineEdit#PromiseInput:focus {{ background: {t.card}; padding: 4px 9px; }}
#Card #PromiseDue QLineEdit {{ background: {t.field}; padding: 5px 10px; }}
#Card #PromiseDue QLineEdit:focus {{ background: {t.card}; padding: 4px 9px; }}
#Card #PromiseDue QLineEdit[invalid="true"] {{ padding: 4px 9px; }}

#Banner {{ background: {t.warn_bg}; color: {t.warn_text}; border-radius: 10px; padding: 9px 14px; }}
#Banner QLabel {{ color: {t.warn_text}; background: transparent; }}
#Banner QPushButton {{ background: transparent; border: 1px solid {t.warn_text}; color: {t.warn_text};
                      border-radius: 7px; padding: 3px 12px; }}
#SaveState {{ color: {t.secondary}; font-size: 12px; }}
#SaveState[dirty="true"] {{ color: {t.accent}; font-weight: 600; }}

/* dialogs */
#DialogTitle {{ color: {t.text}; font-size: 20px; font-weight: 600; }}
#DialogText {{ color: {t.secondary}; }}
#DialogError {{ color: {t.danger}; }}
#DialogCard {{ background: {t.card}; border: 1px solid {t.hairline}; border-radius: 14px; }}
#DialogCard QLineEdit {{ background: transparent; border: 1px solid transparent; padding: 6px 3px; color: {t.text};
                         selection-background-color: {t.accent}; }}
QTableWidget#ImportTable {{ background: {t.card}; border: 1px solid {t.hairline}; border-radius: 10px;
                            color: {t.text}; outline: 0; }}
QTableWidget#ImportTable::item {{ padding: 2px 6px; border-bottom: 1px solid {t.hairline}; }}
QTableWidget#ImportTable QHeaderView::section {{ background: {t.card}; color: {t.secondary}; border: none;
                                               border-bottom: 1px solid {t.hairline}; padding: 6px;
                                               font-size: 12px; font-weight: 600; }}
QTableWidget#ImportTable QLineEdit {{ background: {t.field}; color: {t.text}; border: 1px solid {t.accent};
                                     border-radius: 5px; padding: 1px 4px; }}
QTableWidget#ImportTable QComboBox {{ background: {t.field}; border: 1px solid transparent; border-radius: 7px;
                                     padding: 2px 26px 2px 8px; color: {t.text}; margin: 2px 4px; }}
QTableWidget#ImportTable QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox#ImportBulk {{ background: {t.field}; border: 1px solid transparent; border-radius: 7px;
                       padding: 4px 26px 4px 10px; color: {t.text}; }}
QComboBox#ImportBulk::drop-down {{ border: none; width: 22px; }}
QLabel#CaptureHeading {{ color: {t.text}; font-size: 23px; font-weight: 600; min-height: 36px; }}
#CapturePage QPushButton[flat="true"] {{ padding: 5px 7px; font-size: 13px; color: {t.secondary}; }}
#CapturePage QPushButton[flat="true"]:hover, #CapturePage QPushButton[flat="true"]:focus,
#CapturePage QPushButton[flat="true"]:checked {{ background: {t.field}; color: {t.text}; }}
#CapturePage #Card QLineEdit {{ background: {t.field}; font-size: 14px; }}
#CapturePage #Card QLineEdit:focus {{ border-color: {t.secondary}; }}
#CapturePage QPushButton[primary="true"] {{ border-radius: 17px; padding: 7px 21px; border: 1px solid transparent;
    background: {t.accent}; color: {t.accent_text}; }}
#CapturePage QPushButton[primary="true"]:hover {{ background: {_mix(t.accent, t.text, 0.10)}; }}
#CapturePage QPushButton[primary="true"]:focus {{ border: 2px solid {t.focus_on_accent}; padding: 6px 20px; }}
#CapturePage QPushButton[primary="true"]:disabled {{ background: {t.field}; color: {t.secondary}; }}
QLabel#CaptureStatus {{ color: {t.secondary}; font-size: 13px; }}
#CapturePage QPushButton#DictateButton, #CapturePage QPushButton#DictateCancel {{
    border-radius: 17px; padding: 7px 16px; }}
QLabel#RecordingDot {{ background: {t.danger}; border-radius: 4px; }}
QPlainTextEdit#CaptureInput, QPlainTextEdit#CaptureRefs {{
    background: {_mix(t.window, t.card, 0.7) if t.dark else t.card}; color: {t.text};
    border: 1px solid {t.hairline}; border-radius: 18px; padding: 20px; font-size: 16px;
    selection-background-color: {t.border}; selection-color: {t.text}; }}
QPlainTextEdit#CaptureInput:focus {{ border-color: {t.accent}; }}
QPlainTextEdit#CaptureRefs {{ font-size: 12px; padding: 9px; border-radius: 10px; }}
#CapturePage #Card QCheckBox#CaptureSection {{ font-size: 17px; font-weight: 600; color: {t.text};
                                               spacing: 9px; min-height: 26px; }}
#CapturePage #Card QLabel#FieldLabel {{ font-size: 13px; color: {t.secondary}; }}
#CapturePage #Card QLabel#CaptureWarning {{ font-weight: 600; color: {t.warn_text}; }}
#CapturePage #Card QLabel#CaptureValue {{ font-size: 14px; color: {t.text}; }}
#CapturePage #Card QLabel#CaptureEffect {{ font-size: 14px; color: {t.secondary}; }}
QPushButton#CaptureName {{ background: transparent; color: {t.text}; text-align: left;
                          font-size: 20px; font-weight: 600; border: none; padding: 5px 0; }}
QPushButton#CaptureName:hover {{ background: {t.field}; }}
QPlainTextEdit#DiffView {{ background: {t.card}; border: 1px solid {t.hairline}; border-radius: 10px;
                           color: {t.text}; font-family: monospace; }}
QCalendarWidget QWidget {{ alternate-background-color: {t.field}; }}
QCalendarWidget QToolButton {{ color: {t.text}; background: transparent; border: none;
                               padding: 4px 8px; border-radius: 6px; font-weight: 600; }}
QCalendarWidget QToolButton:hover {{ background: {t.field}; }}
QCalendarWidget #qt_calendar_navigationbar {{ background: {t.card}; }}
QCalendarWidget QAbstractItemView {{ background: {t.card}; color: {t.text};
                                     selection-background-color: {t.accent};
                                     selection-color: {t.accent_text}; border: none; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.border}; border-radius: 3px; min-height: 30px; margin: 0 2px; }}
QScrollBar::handle:vertical:hover {{ background: {t.tertiary}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t.border}; border-radius: 3px; min-width: 30px; margin: 2px 0; }}
QComboBox QAbstractItemView {{ background: {t.card}; color: {t.text}; border: 1px solid {t.border};
                              border-radius: 8px; padding: 4px; outline: 0;
                              selection-background-color: {t.accent}; selection-color: {t.accent_text}; }}
/* hig:dialogs */
/* end hig:dialogs */
/* hig:main-window */
/* sidebar: a focused, selected nav row is an accent highlight, like the
   contact list (HIG Focus and selection: "use a highlight in a list");
   without focus it is grey with the standard text colour, as a contact row
   is, and the semibold weight stays as a second cue (DEVELOPMENT.md) */
QPushButton#NavRow:checked {{ background: {t.list_unfocused}; }}
#NavText[on="true"] {{ color: {t.text}; }}
QPushButton#NavRow[strong="true"] {{ background: {t.accent}; border: 2px solid {t.accent}; }}
#NavText[strong="true"], #NavBadge[strong="true"] {{ color: {t.accent_text}; }}
/* unavailable items appear inactive (HIG Focus and selection) */
#NavText:disabled, #NavBadge:disabled {{ color: {t.tertiary}; }}
QPushButton#AddButton:disabled {{ color: {t.tertiary}; background: transparent; }}
#SearchField:disabled {{ color: {t.tertiary}; background: transparent; }}
/* the tag filter reads as a pop-up button: a field behind it on hover and
   focus, the caret next to its text (HIG Pop-up buttons) */
#TagFilter {{ border: 1px solid transparent; border-radius: 6px; padding: 2px 6px; }}
#TagFilter:hover {{ background: {t.field}; color: {t.text}; }}
/* the shared focus ring is 1 px wider than the resting border: take it off
   the padding so the text doesn't move when focus arrives */
#TagFilter:focus {{ background: {t.field}; color: {t.text}; padding: 1px 5px; }}
#TagFilter:disabled {{ color: {t.tertiary}; background: transparent; }}
#TagFilter::drop-down {{ border: none; width: 18px; }}
#NoMatch {{ color: {t.secondary}; font-size: 13px; background: transparent; }}
/* notices at the top of the content pane (HIG Sidebars, Feedback) */
#NoticeBar {{ background: {t.card}; border: 1px solid {t.hairline}; border-radius: 10px; }}
#NoticeBar[tone="warning"] {{ background: {t.warn_bg}; border: 1px solid transparent; }}
#NoticeText {{ color: {t.text}; background: transparent; font-size: 13px; }}
#NoticeBar[tone="warning"] #NoticeText {{ color: {t.warn_text}; }}
QPushButton#NoticeAction {{ background: transparent; border: 1px solid {t.border}; color: {t.text};
                            border-radius: 7px; padding: 3px 11px; min-height: 18px; font-size: 13px; }}
#NoticeBar[tone="warning"] QPushButton#NoticeAction {{ border-color: {t.warn_text}; color: {t.warn_text}; }}
QPushButton#NoticeAction:hover {{ background: {t.field}; }}
QPushButton#NoticeAction:focus {{ border: 2px solid {t.focus_ring}; padding: 2px 10px; }}
QPushButton#NoticeClose {{ background: transparent; border: 1px solid transparent; color: {t.secondary};
                           border-radius: 7px; padding: 0; min-width: 26px; min-height: 26px; font-size: 16px; }}
#NoticeBar[tone="warning"] QPushButton#NoticeClose {{ color: {t.warn_text}; }}
QPushButton#NoticeClose:hover {{ background: {t.field}; }}
QPushButton#NoticeClose:focus {{ border: 2px solid {t.focus_ring}; padding: 0; }}
/* welcome and empty-library pages (HIG Writing: blank screens) */
#EmptyTitle {{ color: {t.text}; }}
#EmptyNote {{ background: {t.warn_bg}; color: {t.warn_text}; border-radius: 8px; padding: 8px 12px;
              font-size: 13px; }}
#EmptyRecentTitle {{ color: {t.secondary}; font-size: 12px; font-weight: 600; }}
QPushButton#RecentRow {{ background: transparent; border: 2px solid transparent; border-radius: 8px;
                         padding: 0; text-align: left; min-width: 300px; }}
QPushButton#RecentRow:hover {{ background: {t.field}; }}
QPushButton#RecentRow:focus {{ border: 2px solid {t.focus_ring}; padding: 0; }}
#RecentName {{ color: {t.text}; font-size: 13px; font-weight: 600; background: transparent; }}
QPushButton#RecentRow #Hint {{ background: transparent; }}
/* end hig:main-window */
/* hig:today */
/* Today: section counts quieter than their heading (HIG Typography) */
#SectionCount {{ color: {t.secondary}; font-size: 17px; font-weight: 400; }}
/* rows: highlight under the pointer (HIG Lists and tables: feedback) */
#ReminderRow {{ background: transparent; border-radius: 8px; }}
#ReminderRow:hover {{ background: {t.field}; }}
#ReminderRow QToolButton#RowMenu:hover {{ background: {t.chip}; }}
/* row actions: quiet by default; the accent only for what is due now
   (HIG Buttons: one or two prominent buttons per view).  The dark tint is
   lighter so the accent label keeps 4.5:1 (HIG Accessibility). */
QPushButton#RowAction {{ background: {t.chip}; color: {t.text}; border: 1px solid transparent;
                         border-radius: 12px; padding: 3px 12px; min-height: 18px; font-size: 13px;
                         font-weight: 500; }}
QPushButton#RowAction:hover {{ background: {_mix(t.chip, t.text, 0.07)}; }}
QPushButton#RowAction[prominent="true"] {{ background: {_mix(t.card, t.accent, 0.16) if t.dark else t.accent_soft};
                                           color: {t.accent}; font-weight: 600; }}
QPushButton#RowAction[prominent="true"]:hover {{ background: {_mix(t.card, t.accent, 0.2) if t.dark else _mix(t.accent_soft, t.accent, 0.08)}; }}
/* (its focus ring is the shared one: QPushButton#RowAction:focus above) */
/* end hig:today */
/* hig:person */
/* person page: the avatar draws its own round ring (see editor._AvatarButton) */
QPushButton#PersonAvatar, QPushButton#PersonAvatar:hover, QPushButton#PersonAvatar:focus {{
    border: none; padding: 0; background: transparent; }}
/* the calendar button is a drawn icon now; keep it square */
QToolButton#CalendarButton {{ padding: 0; min-width: 26px; }}
/* ID rules outrank the shared QToolButton:focus, so these two name their
   ring themselves (HIG Focus and selection) */
QToolButton#CalendarButton:focus {{ border: 2px solid {t.focus_ring}; padding: 0; }}
QToolButton#RowMenu:focus {{ border: 2px solid {t.focus_ring}; padding: 0 4px; }}
/* end hig:person */
/* hig:settings-model */
/* Settings window (HIG Settings): the window colour, a fixed pane bar on
   top with the shown pane marked, a hairline under it */
#SettingsWindow {{ background: {t.window}; }}
#SettingsToolbar {{ background: {t.sidebar}; }}
#SettingsToolbarLine {{ background: {t.hairline}; }}
QToolButton#SettingsPaneButton {{ background: transparent; border: 2px solid transparent; border-radius: 8px;
    color: {t.secondary}; padding: 4px 10px; font-size: 12px; min-width: 64px; }}
QToolButton#SettingsPaneButton:hover {{ background: {t.field}; }}
QToolButton#SettingsPaneButton:checked {{ background: {t.chip}; color: {t.accent}; font-weight: 600; }}
QToolButton#SettingsPaneButton:focus {{ border: 2px solid {t.focus_ring}; }}
/* Local Model pane, Advanced Options: a disclosure triangle with its label */
QToolButton#Disclosure {{ background: transparent; border: 2px solid transparent; border-radius: 6px;
    color: {t.text}; font-weight: 600; padding: 2px 6px 2px 2px; }}
QToolButton#Disclosure:hover {{ background: {t.field}; }}
QToolButton#Disclosure:focus {{ border: 2px solid {t.focus_ring}; }}
/* a model row's error, next to the row it is about (HIG Feedback) */
#ReminderDetail[tone="error"] {{ color: {t.danger}; }}
/* end hig:settings-model */
/* hig:assistant-capture */
/* Assistant and Capture: failures in the error tone, not the status grey
   (HIG Feedback: show when a command can't be carried out) */
QLabel#CaptureStatus[tone="error"] {{ color: {t.danger}; }}
/* end hig:assistant-capture */
/* hig:import */
QTableWidget#ImportTable:focus {{ border: 2px solid {t.focus_ring}; }}
QTableWidget#ImportTable::item:selected {{ background: {t.selection}; color: {t.text}; }}
QTableWidget#ImportTable QComboBox:focus {{ border: 2px solid {t.focus_ring}; padding: 1px 25px 1px 7px; }}
QComboBox#ImportBulk:focus {{ border: 2px solid {t.focus_ring}; padding: 3px 25px 3px 9px; }}
#ImportStatus {{ color: {t.text}; }}
QProgressBar#ImportProgress {{ background: {t.field}; border: none; border-radius: 3px; }}
QProgressBar#ImportProgress::chunk {{ background: {t.accent}; border-radius: 3px; }}
/* end hig:import */
"""
    if scale != 1.0:
        # Explicit pixel sizes override QApplication's font. Adjust those
        # text sizes too, without resizing padding, borders or icons.
        return re.sub(r"(font-size: )(\d+)px", lambda m: f"{m[1]}{round(int(m[2]) * scale)}px", css)
    return css


# --------------------------------------------------------------- avatars
_AVATAR_COLOURS = [
    ("#8fb8ff", "#4f7fe0"), ("#ffb38a", "#e8743b"), ("#9ad9a8", "#3f9d5a"),
    ("#c9a8ff", "#8a5ad6"), ("#ff9fb2", "#d9506d"), ("#8ed7d9", "#2f9aa0"),
    ("#ffd27a", "#d39a1f"), ("#a9b4f5", "#5f6fd9"), ("#a8c5a0", "#5e8a55"),
    ("#e6b3a3", "#b4685a"),
]


def _is_cjk(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F") and ch.isalpha()


def initials(name: str) -> str:
    name = name.strip()
    if not name:
        return "?"
    if _is_cjk(name[0]):
        return name[0]
    words = [w for w in name.replace("-", " ").split() if w[:1].isalnum()]
    if not words:
        return name[0].upper()
    if len(words) == 1:
        return words[0][0].upper()
    return (words[0][0] + words[-1][0]).upper()


def avatar_colours(key: str) -> tuple[str, str]:
    return _AVATAR_COLOURS[zlib.crc32(key.encode("utf-8")) % len(_AVATAR_COLOURS)]


def paint_avatar(p: QPainter, rect: QRectF, name: str, key: str, image: QImage | None = None) -> None:
    if image is not None and not image.isNull():
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addEllipse(rect)
        p.setClipPath(path)
        p.drawImage(rect, image)
        p.restore()
        return
    top, bottom = avatar_colours(key)
    g = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    g.setColorAt(0, QColor(top))
    g.setColorAt(1, QColor(bottom))
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addEllipse(rect)
    p.fillPath(path, g)
    f = QFont(p.font())
    text = initials(name)
    f.setPixelSize(max(9, int(rect.height() * (0.42 if len(text) == 1 else 0.36))))
    # Medium, not Bold: a bold CJK character fills the small circle and
    # looks heavy, while Medium stays clear in white on the gradient.
    f.setWeight(QFont.Weight.Medium)
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
    p.restore()


def avatar_pixmap(name: str, key: str, size: int, dpr: float = 2.0,
                  image: QImage | None = None) -> QPixmap:
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    paint_avatar(p, QRectF(0, 0, size, size), name, key, image)
    p.end()
    return pm


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()
