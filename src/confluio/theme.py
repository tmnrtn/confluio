"""The look: one palette per colour scheme and one stylesheet over Qt's Fusion
style, so confluio looks the same on Windows, macOS and Linux.

Widgets pick a look with dynamic properties rather than their own styles: a
button's "kind" (primary, secondary, ghost, link, nav, segment, chip), a
label's "role" (h1, h2, muted, error, …) or "badge" (new, neutral, success,
warning, danger), a frame's "card" or "row". Change one with set_prop, which
also re-applies the stylesheet to that widget.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

LIGHT = {
    "window": "#F4F5F7",
    "surface": "#FFFFFF",
    "surface_alt": "#F1F3F6",
    "divider": "#DFE2E7",
    "divider_soft": "#EBEDF1",
    "control_border": "#C5CAD3",
    "text": "#17202B",
    "text2": "#4A5563",
    "muted": "#5F6B7A",
    "accent": "#2A55D4",  # links and accent text
    "accent_bg": "#2A55D4",  # primary buttons
    "accent_hover": "#1F45B5",
    "on_accent": "#FFFFFF",
    "accent_tint": "#EAF0FD",
    "on_accent_tint": "#1F45B5",
    "selected": "#F7F9FF",
    "success": "#18794E",
    "success_tint": "#E7F5EE",
    "warning": "#8A5100",
    "warning_tint": "#FFF4DD",
    "danger": "#B42318",
    "danger_tint": "#FDECEA",
    "danger_row": "#FFFAFA",
    "neutral_tint": "#EEF0F4",
    "on_neutral_tint": "#3A4656",
    "disabled_bg": "#E3E6EB",
    "disabled_text": "#6B7480",
    "dropzone": "#B8C3DA",
    "shadow": "rgba(23,32,43,0.12)",
}

DARK = {
    "window": "#15181D",
    "surface": "#1E2228",
    "surface_alt": "#272C34",
    "divider": "#313740",
    "divider_soft": "#2A2F37",
    "control_border": "#48505B",
    "text": "#E6E9EE",
    "text2": "#B4BCC8",
    "muted": "#9AA3B0",
    "accent": "#8AA8FF",
    "accent_bg": "#3B64E0",
    "accent_hover": "#4C73EA",
    "on_accent": "#FFFFFF",
    "accent_tint": "#1F2E52",
    "on_accent_tint": "#B3C7FF",
    "selected": "#1C2540",
    "success": "#5CCB95",
    "success_tint": "#16352A",
    "warning": "#F0B45A",
    "warning_tint": "#3A2C12",
    "danger": "#FF8F85",
    "danger_tint": "#43201D",
    "danger_row": "#261C1D",
    "neutral_tint": "#2A3039",
    "on_neutral_tint": "#C5CCD6",
    "disabled_bg": "#2A2F37",
    "disabled_text": "#7D8693",
    "dropzone": "#46536E",
    "shadow": "rgba(0,0,0,0.4)",
}

_current = dict(LIGHT)
_assets: Path | None = None  # images the stylesheet draws (check marks, arrows)


def colors() -> dict[str, str]:
    """The colours in use now (light until apply() says otherwise)."""
    return _current


def color(role: str) -> str:
    return _current[role]


def is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    return hints is not None and hints.colorScheme() == Qt.ColorScheme.Dark


def mono_font(point_delta: float = -1) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    base = QApplication.font().pointSizeF()
    if base > 0:
        font.setPointSizeF(max(base + point_delta, 7))
    return font


def set_prop(widget: QWidget, name: str, value) -> None:
    """Set a styling property and re-apply the stylesheet to the widget."""
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def apply(app: QApplication, dark: bool | None = None) -> None:
    """Style the application for the system's colour scheme (or the one given)."""
    global _current
    if dark is None:
        dark = is_dark()
    _current = dict(DARK if dark else LIGHT)
    app.setStyle("Fusion")
    app.setPalette(palette(_current))
    app.setStyleSheet(stylesheet(_current, _write_assets(_current)))


def _write_assets(c: dict[str, str]) -> Path:
    """Write the few images the stylesheet needs, in this scheme's colours,
    to a folder of our own (a stylesheet can only load images from files)."""
    global _assets
    if _assets is None:
        _assets = Path(tempfile.mkdtemp(prefix="confluio-"))
    images = {
        "check.svg": (c["on_accent"], '<path d="M20 6 9 17l-5-5"/>', 3),
        "check-disabled.svg": (c["disabled_text"], '<path d="M20 6 9 17l-5-5"/>', 3),
        "chevron.svg": (c["muted"], '<path d="m6 9 6 6 6-6"/>', 2),
    }
    for name, (colour, path, width) in images.items():
        (_assets / name).write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{colour}" stroke-width="{width}" stroke-linecap="round" '
            f'stroke-linejoin="round">{path}</svg>',
            encoding="utf-8",
        )
    return _assets


def palette(c: dict[str, str]) -> QPalette:
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: c["window"],
        QPalette.ColorRole.WindowText: c["text"],
        QPalette.ColorRole.Base: c["surface"],
        QPalette.ColorRole.AlternateBase: c["surface_alt"],
        QPalette.ColorRole.Text: c["text"],
        QPalette.ColorRole.PlaceholderText: c["muted"],
        QPalette.ColorRole.Button: c["surface"],
        QPalette.ColorRole.ButtonText: c["text"],
        QPalette.ColorRole.BrightText: c["on_accent"],
        QPalette.ColorRole.Highlight: c["accent_bg"],
        QPalette.ColorRole.HighlightedText: c["on_accent"],
        QPalette.ColorRole.Link: c["accent"],
        QPalette.ColorRole.LinkVisited: c["accent"],
        QPalette.ColorRole.ToolTipBase: c["text"],
        QPalette.ColorRole.ToolTipText: c["surface"],
        QPalette.ColorRole.Light: c["surface"],
        QPalette.ColorRole.Midlight: c["divider_soft"],
        QPalette.ColorRole.Mid: c["control_border"],
        QPalette.ColorRole.Dark: c["control_border"],
        QPalette.ColorRole.Shadow: c["divider"],
    }
    for role, value in roles.items():
        p.setColor(role, QColor(value))
    for role in (
        QPalette.ColorRole.Text,
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.ButtonText,
    ):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(c["disabled_text"]))
    return p


def stylesheet(c: dict[str, str], assets: Path | None = None) -> str:
    def url(name: str) -> str:
        return f"url({(assets / name).as_posix()})" if assets else "none"

    badges = "".join(
        f"""
QLabel[badge="{name}"] {{
    background: {c[bg]}; color: {c[fg]};
    border-radius: 9px; padding: 2px 9px; font-size: 12px; font-weight: 600;
}}"""
        for name, bg, fg in (
            ("new", "accent_tint", "on_accent_tint"),
            ("neutral", "neutral_tint", "on_neutral_tint"),
            ("success", "success_tint", "success"),
            ("warning", "warning_tint", "warning"),
            ("danger", "danger_tint", "danger"),
        )
    )
    tiles = "".join(
        f'QLabel[tile="{name}"] {{ background: {c[bg]}; border-radius: 8px; }}\n'
        for name, bg in (
            ("neutral", "surface_alt"),
            ("accent", "accent_tint"),
            ("success", "success_tint"),
            ("warning", "warning_tint"),
            ("danger", "danger_tint"),
        )
    )
    return f"""
QMainWindow, QWidget#root, QWidget#view {{ background: {c["window"]}; }}
QToolTip {{
    background: {c["text"]}; color: {c["surface"]}; border: none; padding: 5px 8px;
    border-radius: 6px;
}}

QFrame#header, QFrame#footer {{ background: {c["surface"]}; border: none; }}
QFrame#header {{ border-bottom: 1px solid {c["divider"]}; }}
QFrame#footer {{ border-top: 1px solid {c["divider"]}; }}
QFrame#activity {{ background: {c["surface"]}; border-top: 1px solid {c["divider"]}; }}
QFrame[card="true"] {{
    background: {c["surface"]}; border: 1px solid {c["divider"]}; border-radius: 12px;
}}
QFrame[divider="true"] {{ background: {c["divider_soft"]}; border: none; }}
QFrame#dropzone {{
    background: {c["surface"]}; border: 2px dashed {c["dropzone"]}; border-radius: 14px;
}}
QFrame#dropzone[active="true"] {{
    background: {c["accent_tint"]}; border-color: {c["accent_bg"]};
}}
QFrame[segmented="true"] {{ background: {c["neutral_tint"]}; border-radius: 10px; }}

QFrame[row="true"] {{
    background: {c["surface"]}; border: none; border-bottom: 1px solid {c["divider_soft"]};
}}
QFrame[row="true"][state="selected"] {{
    background: {c["selected"]}; border: 1px solid {c["accent_bg"]};
}}
QFrame[row="true"][state="failed"] {{
    background: {c["danger_row"]}; border: 1px solid {c["danger"]};
}}
QFrame[choice="true"] {{
    background: {c["surface"]}; border: 1px solid {c["divider"]}; border-radius: 10px;
}}
QFrame[choice="true"][checked="true"] {{
    background: {c["selected"]}; border: 1px solid {c["accent_bg"]};
}}

QLabel {{ background: transparent; }}
QLabel[role="logo"] {{ font-size: 16px; font-weight: 700; }}
QLabel[role="h1"] {{ font-size: 21px; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="overline"] {{
    font-size: 12px; font-weight: 600; color: {c["muted"]}; letter-spacing: 1px;
}}
QLabel[role="strong"] {{ font-weight: 600; }}
QLabel[role="field"] {{ font-size: 12px; font-weight: 600; color: {c["text2"]}; }}
QLabel[role="secondary"] {{ color: {c["text2"]}; }}
QLabel[role="muted"] {{ color: {c["muted"]}; }}
QLabel[role="success"] {{ color: {c["success"]}; }}
QLabel[role="warning"] {{ color: {c["warning"]}; }}
QLabel[role="error"] {{ color: {c["danger"]}; }}
QLabel[role="logomark"] {{ background: {c["accent_bg"]}; border-radius: 7px; }}
QLabel[role="count"] {{
    background: {c["accent_tint"]}; color: {c["on_accent_tint"]}; border-radius: 9px;
    padding: 0 6px; font-size: 12px; font-weight: 600;
}}
QLabel[role="count"][tone="danger"] {{ background: {c["danger_tint"]}; color: {c["danger"]}; }}
QLabel[role="count"][tone="warning"] {{
    background: {c["warning_tint"]}; color: {c["warning"]};
}}
QLabel[role="dot"] {{ border-radius: 4px; background: {c["muted"]}; }}
QLabel[role="dot"][tone="success"] {{ background: {c["success"]}; }}
QLabel[role="dot"][tone="warning"] {{ background: {c["warning"]}; }}
QLabel[role="dot"][tone="danger"] {{ background: {c["danger"]}; }}
{badges}
{tiles}
QPushButton, QToolButton {{
    min-height: 34px; padding: 0 14px; border: 1px solid {c["control_border"]};
    border-radius: 8px; background: {c["surface"]}; color: {c["text"]};
}}
QPushButton:hover, QToolButton:hover {{ background: {c["surface_alt"]}; }}
QPushButton:focus, QToolButton:focus {{ border: 1px solid {c["accent_bg"]}; }}
QPushButton:disabled {{ color: {c["disabled_text"]}; border-color: {c["divider"]}; }}
QPushButton[kind="primary"] {{
    min-height: 38px; padding: 0 20px; border: 1px solid {c["accent_bg"]};
    background: {c["accent_bg"]}; color: {c["on_accent"]}; font-weight: 600;
}}
QPushButton[kind="primary"]:hover {{ background: {c["accent_hover"]}; }}
QPushButton[kind="primary"]:focus {{ border: 2px solid {c["text"]}; }}
QPushButton[kind="primary"]:disabled {{
    background: {c["disabled_bg"]}; border-color: {c["disabled_bg"]}; color: {c["disabled_text"]};
}}
QPushButton[kind="ghost"], QToolButton[kind="ghost"] {{
    border: 1px solid transparent; background: transparent; color: {c["text2"]};
}}
QPushButton[kind="ghost"]:hover, QToolButton[kind="ghost"]:hover {{
    background: {c["surface_alt"]}; color: {c["text"]};
}}
QPushButton[kind="ghost"]:focus, QToolButton[kind="ghost"]:focus {{
    border: 1px solid {c["accent_bg"]};
}}
QPushButton[kind="ghost"]:checked {{ background: {c["neutral_tint"]}; color: {c["text"]}; }}
QToolButton[kind="icon"] {{
    min-height: 30px; min-width: 30px; max-width: 30px; padding: 0;
    border: 1px solid transparent; background: transparent;
}}
QToolButton[kind="icon"]:hover {{ background: {c["surface_alt"]}; }}
QToolButton[kind="icon"]:focus {{ border: 1px solid {c["accent_bg"]}; }}
QPushButton[kind="link"] {{
    min-height: 0; padding: 2px 2px; border: 1px solid transparent; background: transparent;
    color: {c["accent"]}; font-weight: 500;
}}
QPushButton[kind="link"]:hover {{ background: transparent; text-decoration: underline; }}
QPushButton[kind="link"]:focus {{ border: 1px solid {c["accent_bg"]}; }}
QPushButton[kind="nav"], QPushButton[kind="segment"] {{
    min-height: 30px; padding: 0 14px; border: 1px solid transparent; border-radius: 8px;
    background: transparent; color: {c["text2"]};
}}
QPushButton[kind="segment"] {{ min-height: 28px; padding: 0 12px; border-radius: 7px; }}
QPushButton[kind="nav"]:hover, QPushButton[kind="segment"]:hover {{ color: {c["text"]}; }}
QPushButton[kind="nav"]:checked, QPushButton[kind="segment"]:checked {{
    background: {c["surface"]}; color: {c["text"]}; font-weight: 600;
    border: 1px solid {c["divider"]};
}}
QPushButton[kind="nav"]:focus, QPushButton[kind="segment"]:focus {{
    border: 1px solid {c["accent_bg"]};
}}
QPushButton[kind="chip"] {{
    min-height: 34px; padding: 0 12px; border-radius: 17px; border: 1px solid {c["divider"]};
    text-align: left;
}}

QLineEdit, QComboBox, QPlainTextEdit {{
    min-height: 34px; padding: 0 10px; border: 1px solid {c["control_border"]};
    border-radius: 8px; background: {c["surface"]}; color: {c["text"]};
    selection-background-color: {c["accent_bg"]}; selection-color: {c["on_accent"]};
}}
QPlainTextEdit {{ padding: 6px 8px; }}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {c["accent_bg"]}; }}
QLineEdit[invalid="true"] {{ border: 1px solid {c["danger"]}; }}
QLineEdit:read-only {{ background: {c["surface_alt"]}; }}
QComboBox QLineEdit {{
    border: none; padding: 0; min-height: 0; background: transparent;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: center right; width: 28px; border: none;
}}
QComboBox::down-arrow {{ image: {url("chevron.svg")}; width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{
    background: {c["surface"]}; border: 1px solid {c["divider"]};
    selection-background-color: {c["accent_tint"]}; selection-color: {c["text"]};
}}
QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px; height: 16px; border: 1px solid {c["control_border"]};
    background: {c["surface"]};
}}
QCheckBox::indicator {{ border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover,
QCheckBox::indicator:focus, QRadioButton::indicator:focus {{ border-color: {c["accent_bg"]}; }}
QCheckBox::indicator:checked {{
    background: {c["accent_bg"]}; border-color: {c["accent_bg"]}; image: {url("check.svg")};
}}
QRadioButton::indicator:checked {{
    width: 8px; height: 8px; border: 5px solid {c["accent_bg"]}; background: {c["surface"]};
}}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background: {c["disabled_bg"]}; border-color: {c["divider"]};
}}
QCheckBox::indicator:checked:disabled {{ image: {url("check-disabled.svg")}; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {c["disabled_text"]}; }}

QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
QScrollBar::handle {{ background: {c["control_border"]}; border-radius: 4px; }}
QScrollBar::handle:vertical {{ min-height: 32px; }}
QScrollBar::handle:horizontal {{ min-width: 32px; }}
QScrollBar::handle:hover {{ background: {c["muted"]}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget#scroll {{ background: transparent; }}
QTextBrowser#preview {{ border: none; background: {c["surface"]}; }}
QPlainTextEdit#storage {{
    border: none; border-radius: 0; background: {c["surface_alt"]}; color: {c["text"]};
}}
QTextBrowser#log {{ border: none; background: {c["surface"]}; }}
QSplitter::handle {{ background: transparent; }}
QProgressBar {{
    border: none; background: {c["neutral_tint"]}; border-radius: 3px;
    max-height: 6px; min-height: 6px;
}}
QProgressBar::chunk {{ background: {c["accent_bg"]}; border-radius: 3px; }}
"""
