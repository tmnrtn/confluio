"""The building blocks of the window: labels and buttons in a theme role,
cards, segmented controls, and the rows of the file and page lists."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    if wrap:  # a wrapped label otherwise reports a one-line height in some layouts
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return widget


def button(text: str, kind: str = "secondary", icon: str | None = None) -> QPushButton:
    widget = QPushButton(text)
    widget.setProperty("kind", kind)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        role = {"primary": "on_accent", "link": "accent"}.get(kind, "text2")
        icons.set_icon(widget, icon, role)
    return widget


def icon_button(icon: str, name: str, role: str = "muted") -> QToolButton:
    """A small icon-only button; name is what screen readers say and the tooltip."""
    widget = QToolButton()
    widget.setProperty("kind", "icon")
    widget.setToolTip(name)
    widget.setAccessibleName(name)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    icons.set_icon(widget, icon, role, 16, 2)
    return widget


def card() -> QFrame:
    frame = QFrame()
    frame.setProperty("card", True)
    return frame


def divider() -> QFrame:
    line = QFrame()
    line.setProperty("divider", True)
    line.setFixedHeight(1)
    return line


def tile(icon: str, tone: str = "neutral", size: int = 32) -> QLabel:
    """An icon on a tinted square, as at the start of a list row."""
    widget = QLabel()
    widget.setFixedSize(size, size)
    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    set_tile(widget, icon, tone)
    return widget


TILE_ICON_ROLE = {
    "neutral": "text2",
    "accent": "on_accent_tint",
    "success": "success",
    "warning": "warning",
    "danger": "danger",
}


def set_tile(widget: QLabel, icon: str, tone: str) -> None:
    theme.set_prop(widget, "tile", tone)
    thick = 2.4 if icon in ("check", "x") else 1.8
    icons.set_icon(widget, icon, TILE_ICON_ROLE[tone], widget.width() // 2, thick)


def badge(text: str = "", kind: str = "neutral") -> QLabel:
    widget = QLabel(text)
    widget.setProperty("badge", kind)
    widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return widget


def set_badge(widget: QLabel, text: str, kind: str) -> None:
    widget.setText(text)
    widget.setVisible(bool(text))
    theme.set_prop(widget, "badge", kind)


def _transparent(widget: QWidget) -> QWidget:
    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return widget


def _bold_width(widget: QWidget, text: str) -> int:
    font = QFont(widget.font())
    font.setWeight(QFont.Weight.Bold)
    return QFontMetrics(font).horizontalAdvance(text)


class CountButton(QPushButton):
    """A button with an icon, a label and a count pill (hidden at 0): the
    header's tabs and Activity button."""

    def __init__(self, text: str, icon: str, kind: str = "nav"):
        super().__init__()
        self.setProperty("kind", kind)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._text = text
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 12, 0)
        row.setSpacing(8)
        self.icon_label = _transparent(QLabel())
        self.text_label = _transparent(label(text, "secondary"))
        self.count_label = _transparent(label("", "count"))
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_label.setMinimumWidth(20)
        self.count_label.setFixedHeight(18)
        self.count_label.hide()
        row.addWidget(self.icon_label)
        row.addWidget(self.text_label)
        row.addWidget(self.count_label)
        self._icon = icon
        self.toggled.connect(self._restyle)
        self._restyle()
        self.setAccessibleName(text)

    def _restyle(self) -> None:
        on = self.isChecked()
        theme.set_prop(self.text_label, "role", "strong" if on else "secondary")
        icons.set_icon(self.icon_label, self._icon, "text" if on else "text2")
        self._fit()

    def set_count(self, count: int, tone: str = "") -> None:
        self.count_label.setText(str(count))
        self.count_label.setVisible(count > 0)
        theme.set_prop(self.count_label, "tone", tone)
        self.setAccessibleName(f"{self._text}, {count}" if count else self._text)
        self._fit()

    def _fit(self) -> None:
        self.setMinimumWidth(self.layout().sizeHint().width())

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        hint = self.layout().sizeHint()
        return QSize(hint.width(), max(hint.height(), 32))


class ConnectionChip(QPushButton):
    """The header's connection status, which opens the connection form."""

    def __init__(self):
        super().__init__()
        self.setProperty("kind", "chip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 10, 0)
        row.setSpacing(8)
        self.dot = _transparent(label("", "dot"))
        self.dot.setFixedSize(8, 8)
        self.site = _transparent(label("", "strong"))
        self.who = _transparent(label("", "muted"))
        self.chevron = _transparent(QLabel())
        icons.set_icon(self.chevron, "chevron-down", "muted", 14, 2)
        for widget in (self.dot, self.site, self.who, self.chevron):
            row.addWidget(widget)

    def set_state(self, tone: str, site: str, who: str = "", tip: str = "") -> None:
        theme.set_prop(self.dot, "tone", tone)
        self.site.setText(site)
        self.who.setText(who)
        self.who.setVisible(bool(who))
        self.setToolTip(tip)
        self.setAccessibleName(f"Connection: {site} {who}. {tip}".strip())
        self.setMinimumWidth(self.layout().sizeHint().width())

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        hint = self.layout().sizeHint()
        return QSize(hint.width(), 34)


class Segmented(QFrame):
    """Two or more exclusive choices drawn as one control."""

    changed = Signal(int)

    def __init__(self, choices: list[str], name: str = ""):
        super().__init__()
        self.setProperty("segmented", True)
        self.setAccessibleName(name)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons: list[QPushButton] = []
        for i, text in enumerate(choices):
            choice = button(text, "segment")
            choice.setCheckable(True)
            choice.setMinimumWidth(_bold_width(choice, text) + 28)  # it's bold when checked
            self.group.addButton(choice, i)
            self.buttons.append(choice)
            row.addWidget(choice)
        self.buttons[0].setChecked(True)
        self.group.idToggled.connect(lambda i, on: on and self.changed.emit(i))

    def index(self) -> int:
        return self.group.checkedId()

    def set_index(self, index: int) -> None:
        self.buttons[index].setChecked(True)


class ChoiceCard(QFrame):
    """A radio button with a description under it, the whole card clickable;
    extra (such as a checkbox) shows inside it."""

    def __init__(self, title: str, description: str, extra: QWidget | None = None):
        super().__init__()
        self.setProperty("choice", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        grid = QGridLayout(self)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(4)
        self.radio = QRadioButton(title)
        font = self.radio.font()
        font.setWeight(font.Weight.DemiBold)
        self.radio.setFont(font)
        self.description = label(description, "secondary", wrap=True)
        self.description.setContentsMargins(26, 0, 0, 0)
        grid.addWidget(self.radio, 0, 0)
        grid.addWidget(self.description, 1, 0)
        if extra is not None:
            extra.setContentsMargins(26, 6, 0, 0)
            grid.addWidget(extra, 2, 0)
        self.radio.toggled.connect(lambda on: theme.set_prop(self, "checked", on))

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.radio.setChecked(True)
        self.radio.setFocus()
        super().mousePressEvent(event)


class PasteLineEdit(QLineEdit):
    """A line edit that takes several links at once: pasting text with line
    breaks, or pressing Enter, hands the words to `submitted`."""

    submitted = Signal(list)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.matches(QKeySequence.StandardKey.Paste):
            text = QGuiApplication.clipboard().text()
            if len(text.split()) > 1:
                self.submitted.emit(text.split())
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.text().strip():
                self.submitted.emit(self.text().split())
                self.clear()
            return
        super().keyPressEvent(event)


class SelectableRow(QFrame):
    """A list row that can be selected with the mouse or by Tab, moved
    between with the arrow keys, and removed with Delete."""

    selected = Signal(object)
    removed = Signal(object)
    moved = Signal(object, int)

    def __init__(self):
        super().__init__()
        self.setProperty("row", True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.selected.emit(self)
        super().mousePressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.selected.emit(self)
        super().focusInEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.moved.emit(self, -1 if key == Qt.Key.Key_Up else 1)
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.removed.emit(self)
        else:
            super().keyPressEvent(event)


class FileRow(SelectableRow):
    """One Markdown file on Import: its title and status, and when selected
    the fields that decide where it goes."""

    changed = Signal(object)  # the title, destination or overwrite choice changed
    target_edited = Signal(object)
    open_clicked = Signal(object)
    fix_clicked = Signal(object)

    def __init__(self, path: Path, title: str, target: str):
        super().__init__()
        self.path = path
        self.exported_id = ""  # the page it was exported from, from its front matter
        self.exported_version = ""
        self._overwrite_offered = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        top = QHBoxLayout()
        top.setContentsMargins(16, 12, 12, 12)
        top.setSpacing(12)
        self.tile = tile("file")
        top.addWidget(self.tile, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.title_label = label(title, "strong")
        self.file_label = label(path.name, "muted")
        self.file_label.setFont(theme.mono_font())
        self.file_label.setToolTip(str(path))
        self.message = label("", "warning", wrap=True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message.hide()
        text.addWidget(self.title_label)
        text.addWidget(self.file_label)
        text.addWidget(self.message)
        top.addLayout(text, 1)
        self.badge = badge()
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        self.open_btn = button("Open", "link", "external")
        self.open_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.open_btn.setToolTip("Open the page in Confluence")
        self.open_btn.clicked.connect(lambda: self.open_clicked.emit(self))
        self.open_btn.hide()
        top.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.remove_btn = icon_button("x", f"Remove {path.name} from the list")
        self.remove_btn.clicked.connect(lambda: self.removed.emit(self))
        top.addWidget(self.remove_btn, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top)

        self.details = QWidget()
        grid = QGridLayout(self.details)
        grid.setContentsMargins(60, 0, 16, 16)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(5)
        self.title_edit = QLineEdit(title)
        self.title_edit.setAccessibleName("Page title")
        self.dest = Segmented(["A new page", "An existing page"], "Send to")
        grid.addWidget(label("Page title", "field"), 0, 0)
        grid.addWidget(label("Send to", "field"), 0, 1)
        grid.addWidget(self.title_edit, 1, 0)
        grid.addWidget(self.dest, 1, 1)
        self.target_label = label("Page to update", "field")
        self.target_edit = QLineEdit(target)
        self.target_edit.setPlaceholderText("The page's link, or its id")
        self.target_edit.setAccessibleName("Page to update")
        self.resolved = label("", "muted", wrap=True)
        self.resolved.setTextFormat(Qt.TextFormat.RichText)
        grid.addWidget(self.target_label, 2, 0, 1, 2)
        grid.addWidget(self.target_edit, 3, 0, 1, 2)
        grid.addWidget(self.resolved, 4, 0, 1, 2)
        self.target_label.setContentsMargins(0, 8, 0, 0)

        self.overwrite_box = QWidget()
        ow_col = QVBoxLayout(self.overwrite_box)
        ow_col.setContentsMargins(0, 8, 0, 0)
        ow_col.setSpacing(6)
        ow = QHBoxLayout()
        ow.setSpacing(20)
        self.overwrite_label = label("", "secondary", True)
        ow_col.addWidget(self.overwrite_label)
        ow_col.addLayout(ow)
        self.keep_radio = QRadioButton("Stop, keep their edits")
        self.overwrite_radio = QRadioButton("Overwrite them")
        self.keep_radio.setChecked(True)
        group = QButtonGroup(self.overwrite_box)
        group.addButton(self.keep_radio)
        group.addButton(self.overwrite_radio)
        ow.addWidget(self.keep_radio)
        ow.addWidget(self.overwrite_radio)
        ow.addStretch()
        grid.addWidget(self.overwrite_box, 5, 0, 1, 2)

        self.fix_btn = button("Update the page with that title instead", "secondary")
        self.fix_btn.clicked.connect(lambda: self.fix_clicked.emit(self))
        self.fix_btn.hide()
        fix_row = QHBoxLayout()
        fix_row.setContentsMargins(0, 8, 0, 0)
        fix_row.addWidget(self.fix_btn)
        fix_row.addStretch()
        grid.addLayout(fix_row, 6, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        outer.addWidget(self.details)
        self.details.hide()

        self.dest.set_index(1 if target else 0)
        self._show_target()
        self.title_edit.textChanged.connect(self._title_changed)
        self.dest.changed.connect(self._dest_changed)
        self.target_edit.textChanged.connect(lambda: self._emit_target())
        self.overwrite_radio.toggled.connect(lambda: self.changed.emit(self))

    # --- what the row says -------------------------------------------------

    def title(self) -> str:
        return self.title_edit.text()

    def set_title(self, text: str) -> None:
        self.title_edit.setText(text)

    def is_existing(self) -> bool:
        return self.dest.index() == 1

    def target(self) -> str:
        """The page this file updates ('' for a new page)."""
        return self.target_edit.text().strip() if self.is_existing() else ""

    def set_target(self, text: str) -> None:
        self.target_edit.setText(text)
        self.dest.set_index(1 if text.strip() else 0)

    def overwrite(self) -> bool:
        return self.is_existing() and self._overwrite_offered and self.overwrite_radio.isChecked()

    # --- how it looks ------------------------------------------------------

    def set_selected(self, on: bool) -> None:
        self.details.setVisible(on)
        state = self.property("state")
        if state != "failed":
            theme.set_prop(self, "state", "selected" if on else "")

    def set_status(
        self,
        tile_icon: str,
        tone: str,
        badge_text: str,
        badge_kind: str,
        message: str = "",
        message_role: str = "warning",
        failed: bool = False,
    ) -> None:
        set_tile(self.tile, tile_icon, tone)
        set_badge(self.badge, badge_text, badge_kind)
        self.message.setText(message)
        self.message.setVisible(bool(message))
        theme.set_prop(self.message, "role", message_role)
        if failed:
            theme.set_prop(self, "state", "failed")
        elif self.property("state") == "failed":
            theme.set_prop(self, "state", "selected" if self.details.isVisible() else "")

    def set_overwrite_version(self, version: str) -> None:
        """Offer the overwrite choice, for a file exported at version (or
        hide it, with '')."""
        self._overwrite_offered = bool(version)
        self.overwrite_box.setVisible(bool(version))
        self.overwrite_label.setText(f"If it was edited in Confluence after version {version}:")

    def set_resolved(self, html: str, role: str = "muted") -> None:
        self.resolved.setText(html)
        self.resolved.setVisible(bool(html) and self.is_existing())
        theme.set_prop(self.resolved, "role", role)
        theme.set_prop(self.target_edit, "invalid", role == "error")

    def _title_changed(self, text: str) -> None:
        self.title_label.setText(text or self.path.stem)
        self.changed.emit(self)

    def _dest_changed(self) -> None:
        self._show_target()
        if self.is_existing():
            self.target_edit.setFocus()
        self._emit_target()

    def _show_target(self) -> None:
        on = self.is_existing()
        for widget in (self.target_label, self.target_edit, self.resolved):
            widget.setVisible(on)
        if not on:
            self.overwrite_box.hide()

    def _emit_target(self) -> None:
        self.changed.emit(self)
        self.target_edited.emit(self)


class PageRow(SelectableRow):
    """One page on Export: its link, then its title once looked up, and what
    happened when it was exported."""

    open_clicked = Signal(object)

    def __init__(self, text: str):
        super().__init__()
        self.text = text  # as pasted
        self.page_id = ""
        self.title = ""
        self.problem = ""  # why it can't be exported; it's left out
        self.path: Path | None = None  # once saved
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 12, 12, 12)
        row.setSpacing(12)
        self.tile = tile("page")
        row.addWidget(self.tile, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title_label = label(text, "strong", wrap=True)
        self.meta = label("", "muted", wrap=True)
        self.meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.title_label)
        col.addWidget(self.meta)
        row.addLayout(col, 1)
        self.badge = badge()
        self.badge.hide()
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        self.open_btn = button("Open", "link", "external")
        self.open_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.open_btn.clicked.connect(lambda: self.open_clicked.emit(self))
        self.open_btn.hide()
        row.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.remove_btn = icon_button("x", f"Remove {text}")
        self.remove_btn.clicked.connect(lambda: self.removed.emit(self))
        row.addWidget(self.remove_btn, 0, Qt.AlignmentFlag.AlignTop)

    def set_link_title(self, mono: bool) -> None:
        self.title_label.setFont(theme.mono_font(0) if mono else self.font())

    def show_page(self, title: str, meta: str) -> None:
        self.title = title
        self.problem = ""
        self.title_label.setText(title or self.text)
        self.set_link_title(not title)
        self.meta.setText(meta)
        theme.set_prop(self.meta, "role", "muted")
        set_tile(self.tile, "page", "neutral")

    def show_problem(self, message: str) -> None:
        self.problem = message
        self.title_label.setText(self.text)
        self.set_link_title(True)
        self.meta.setText(message)
        theme.set_prop(self.meta, "role", "error")
        set_tile(self.tile, "alert", "danger")
        theme.set_prop(self, "state", "failed")
