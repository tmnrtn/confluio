"""confluio desktop window.

One window, two jobs (Import Markdown, Export pages), with the connection
in a chip in the header. Each view keeps its main action in a footer that
says what it will do; results and warnings show on the row they belong to,
and everything is also written to the Activity panel.
"""

from __future__ import annotations

import html
import re
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import (
    QObject,
    QRunnable,
    QSettings,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import __version__, credentials, icons, theme
from .client import ConfluenceClient, ConfluenceError, normalise_site, parse_page_id
from .convert import (
    MARKDOWN_SUFFIXES,
    PAGE_ID,
    VERSION,
    front_matter,
    page_title,
    split_front_matter,
    to_storage,
)
from .exporter import ExportResult, export_pages, safe_filename
from .importer import (
    ImportResult,
    check_targets,
    check_titles,
    exported_page,
    import_files,
    link_targets,
    read_markdown,
)
from .widgets import (
    ChoiceCard,
    ConnectionChip,
    CountButton,
    FileRow,
    PageRow,
    PasteLineEdit,
    Segmented,
    badge,
    button,
    card,
    divider,
    label,
    set_badge,
    set_tile,
    tile,
)

TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens"
HELP_URL = "https://github.com/tmnrtn/confluio#importing-markdown"
CONNECT, IMPORT, EXPORT = range(3)
IMPORT_MARKDOWN = "Import Markdown"
SEND_SHORTCUT = "Ctrl+Enter"  # runs the view's primary action


class Worker(QThread):
    """Run one blocking job off the UI thread. The job gets a progress(done,
    total) callback; total 0 means unknown."""

    progress = Signal(int, int)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, job: Callable[[Callable[[int, int], None]], Any], parent=None):
        super().__init__(parent)
        self._job = job

    def run(self) -> None:
        try:
            self.succeeded.emit(self._job(self.progress.emit))
        except (ConfluenceError, ValueError) as e:
            self.failed.emit(str(e))
        except Exception as e:  # surface anything else in the log, don't crash
            self.failed.emit(f"{type(e).__name__}: {e}")


class _LookupSignals(QObject):
    done = Signal(object, bool, object)  # key, succeeded, the value or the error


class _LookupJob(QRunnable):
    def __init__(self, key, fn: Callable[[], Any], signals: _LookupSignals):
        super().__init__()
        self.key, self.fn, self.signals = key, fn, signals

    def run(self) -> None:
        try:
            ok, value = True, self.fn()
        except Exception as e:
            ok, value = False, str(e)
        if shiboken6.isValid(self.signals):
            self.signals.done.emit(self.key, ok, value)


class Lookups(QObject):
    """Small background look-ups (a page's title, space and version) for the
    labels that confirm what a link points at. Cached per connection."""

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.signals = _LookupSignals(self)
        self.signals.done.connect(self._done)
        self.client: ConfluenceClient | None = None
        self.cache: dict = {}
        self.waiting: dict = {}

    def reset(self, client: ConfluenceClient | None) -> None:
        self.client = client
        self.cache.clear()
        self.waiting.clear()

    def page(self, page_id: str, callback: Callable[[bool, Any], None]) -> bool:
        """Look a page up; callback(ok, page or error) runs on the UI thread.
        False when there's no connection to ask."""
        client = self.client
        if client is None:
            return False
        key = (client.base, page_id)
        if key in self.cache:
            callback(*self.cache[key])
            return True
        self.waiting.setdefault(key, []).append(callback)
        if len(self.waiting[key]) == 1:
            self.pool.start(_LookupJob(key, lambda: client.page(page_id), self.signals))
        return True

    def _done(self, key, ok: bool, value) -> None:
        self.cache[key] = (ok, value)
        for callback in self.waiting.pop(key, []):
            callback(ok, value)

    def stop(self) -> None:
        self.pool.clear()
        self.pool.waitForDone(5000)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("confluio")
        self.resize(1180, 820)
        self.setMinimumSize(760, 560)
        self.setAcceptDrops(True)
        self.settings = QSettings("confluio", "confluio")
        self.worker: Worker | None = None
        self.files: list[Path] = []  # in list order
        self.texts: dict[Path, str] = {}
        self.rows: dict[Path, FileRow] = {}
        self.created: dict[Path, str] = {}  # page URL by file, once created or updated
        self.results: dict[Path, ImportResult] = {}  # each file's latest outcome
        self.sent_text: dict[Path, str] = {}  # each sent file as it was then
        self.current: Path | None = None  # the selected file
        self.export_rows: list[PageRow] = []
        self.spaces: dict[str, dict] = {}  # by id, once loaded
        self.connection = "none"  # none, connecting, connected, failed
        self.me = ""
        self.confirming = False
        self.import_problem = ""
        self.export_problem = ""
        self.unseen = 0  # warnings and errors logged while Activity was hidden
        self.unseen_tone = ""
        self.parent_title = ""
        self.lookups = Lookups(self)
        self._previous_view = IMPORT

        root = QWidget(objectName="root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        self.stack = QStackedWidget()
        self.stack.addWidget(self._connect_view())
        self.stack.addWidget(self._import_view())
        self.stack.addWidget(self._export_view())
        self.activity = self._activity_panel()
        self.body = QSplitter(Qt.Orientation.Vertical)
        self.body.addWidget(self.stack)
        self.body.addWidget(self.activity)
        self.body.setChildrenCollapsible(False)
        self.body.setStretchFactor(0, 1)
        self.body.setSizes([640, 170])
        layout.addWidget(self.body, 1)
        self.footers = QStackedWidget()
        self.footers.addWidget(self._import_footer())
        self.footers.addWidget(self._export_footer())
        self.footers.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.footers)
        self.setCentralWidget(root)

        self._warnings_timer = QTimer(self, singleShot=True, interval=300)
        self._warnings_timer.timeout.connect(self._refresh_warnings)
        self._parent_timer = QTimer(self, singleShot=True, interval=400)
        self._parent_timer.timeout.connect(self._resolve_parent)
        self._shortcuts()
        self._load_settings()
        self._show_preview(None)
        self._refresh_import()
        self._refresh_export()
        self._start()

    # --- header -----------------------------------------------------------

    def _header(self) -> QFrame:
        bar = QFrame(objectName="header")
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 10, 20, 10)
        row.setSpacing(12)
        mark = QLabel()
        mark.setProperty("role", "logomark")
        mark.setFixedSize(28, 28)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icons.set_icon(mark, "swap", "on_accent", 18, 2.2)
        mark.setToolTip(f"confluio {__version__}")
        row.addWidget(mark)
        row.addWidget(label("confluio", "logo"))
        row.addSpacing(8)

        nav = QFrame()
        nav.setProperty("segmented", True)
        nav_row = QHBoxLayout(nav)
        nav_row.setContentsMargins(3, 3, 3, 3)
        nav_row.setSpacing(2)
        self.nav_import = CountButton(IMPORT_MARKDOWN, "upload")
        self.nav_export = CountButton("Export pages", "download")
        self.nav = QButtonGroup(self)
        for i, nav_button in ((IMPORT, self.nav_import), (EXPORT, self.nav_export)):
            nav_button.setCheckable(True)
            self.nav.addButton(nav_button, i)
            nav_row.addWidget(nav_button)
        self.nav_import.setChecked(True)
        self.nav.idClicked.connect(self._show_view)
        row.addWidget(nav)
        row.addStretch()

        self.activity_btn = CountButton("Activity", "activity", "ghost")
        self.activity_btn.setCheckable(True)
        self.activity_btn.setToolTip("Show what confluio has done (Ctrl+L)")
        self.activity_btn.toggled.connect(self._show_activity)
        row.addWidget(self.activity_btn)
        self.chip = ConnectionChip()
        self.chip.clicked.connect(lambda: self._show_view(CONNECT))
        row.addWidget(self.chip)
        return bar

    def _show_view(self, view: int) -> None:
        if view == CONNECT and self.stack.currentIndex() != CONNECT:
            self._previous_view = self.stack.currentIndex()
            self.connect_cancel.setVisible(self.connection == "connected")
        self.stack.setCurrentIndex(view)
        self.footers.setVisible(view != CONNECT)
        if view != CONNECT:
            self.footers.setCurrentIndex(view - 1)
            self.nav.button(view).setChecked(True)
        else:
            (self.site if not self.site.text() else self.token).setFocus()

    def _shortcuts(self) -> None:
        bindings = [
            ("Ctrl+O", self.choose_markdown),
            ("Ctrl+Return", self._primary_action),
            (SEND_SHORTCUT, self._primary_action),
            ("Ctrl+1", lambda: self._show_view(IMPORT)),
            ("Ctrl+2", lambda: self._show_view(EXPORT)),
            ("Ctrl+L", self.activity_btn.toggle),
            ("Escape", self._cancel_confirm),
        ]
        for keys, slot in bindings:
            QShortcut(QKeySequence(keys), self, activated=slot)

    def _primary_action(self) -> None:
        view = self.stack.currentIndex()
        target = {CONNECT: self.connect_btn, IMPORT: self.import_btn, EXPORT: self.export_btn}
        if target[view].isEnabled() and target[view].isVisible():
            target[view].click()

    # --- connection -------------------------------------------------------

    def _connect_view(self) -> QWidget:
        scroll = QScrollArea(widgetResizable=True)
        view = QWidget(objectName="view")
        scroll.setWidget(view)
        outer = QHBoxLayout(view)
        outer.setContentsMargins(24, 48, 24, 24)
        outer.setSpacing(32)
        outer.addStretch()

        box = card()
        box.setMaximumWidth(520)
        box.setMinimumWidth(400)
        form = QVBoxLayout(box)
        form.setContentsMargins(32, 30, 32, 30)
        form.setSpacing(6)
        form.addWidget(label("Connect to Confluence Cloud", "h1"))
        form.addWidget(
            label(
                "With your email and an API token. The same token works for jirio.", "muted", True
            )
        )
        form.addSpacing(14)

        self.site = QLineEdit(placeholderText="your-company.atlassian.net")
        self.email = QLineEdit(placeholderText="you@example.com")
        self.token = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Paste your API token")
        self.token_eye = QAction(self)
        self.token_eye.setCheckable(True)
        self.token_eye.setToolTip("Show the token")
        self.token_eye.toggled.connect(self._show_token)
        self.token.addAction(self.token_eye, QLineEdit.ActionPosition.TrailingPosition)
        self._paint_token_eye()

        form.addWidget(self._field_label("Site", self.site))
        form.addWidget(self.site)
        form.addWidget(label("The address you open Confluence at. A page link works too.", "muted"))
        form.addSpacing(12)
        form.addWidget(self._field_label("Email", self.email))
        form.addWidget(self.email)
        form.addSpacing(12)
        token_head = QHBoxLayout()
        token_head.addWidget(self._field_label("API token", self.token))
        token_head.addStretch()
        create = button("Create a token", "link", "external")
        create.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        create.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(TOKEN_URL)))
        token_head.addWidget(create)
        form.addLayout(token_head)
        form.addWidget(self.token)
        form.addWidget(label("A password for apps. confluio sends it only to your site.", "muted"))
        form.addSpacing(14)
        self.remember = QCheckBox(f"Remember the token in {_keychain()}")
        form.addWidget(self.remember)
        remember_help = label(
            "Never in a settings file. Untick to paste it each time confluio opens.", "muted", True
        )
        remember_help.setContentsMargins(26, 0, 0, 0)
        form.addWidget(remember_help)
        form.addSpacing(14)
        self.connect_status = label("", "error", True)
        self.connect_status.hide()
        form.addWidget(self.connect_status)
        actions = QHBoxLayout()
        self.connect_cancel = button("Back", "secondary")
        self.connect_cancel.clicked.connect(lambda: self._show_view(self._previous_view))
        self.connect_cancel.hide()
        self.connect_btn = button("Connect", "primary")
        self.connect_btn.setMinimumHeight(42)
        self.connect_btn.clicked.connect(lambda: self.sign_in())
        actions.addWidget(self.connect_cancel)
        actions.addWidget(self.connect_btn, 1)
        form.addSpacing(4)
        form.addLayout(actions)
        for field in (self.site, self.email, self.token):
            field.returnPressed.connect(lambda: self.sign_in())
        outer.addWidget(box, 0, Qt.AlignmentFlag.AlignTop)

        aside = QVBoxLayout()
        aside.setSpacing(18)
        aside.addSpacing(8)
        aside.addWidget(label("ONCE YOU'RE CONNECTED", "overline"))
        for icon, tone, title, text in (
            (
                "upload",
                "accent",
                IMPORT_MARKDOWN,
                "One page per file, with its images, and links between files kept as links "
                "between pages.",
            ),
            (
                "refresh",
                "neutral",
                "Edit and send back",
                "Export pages as Markdown, edit them by hand or with an AI assistant, and "
                "update each page as a new version.",
            ),
            (
                "printer",
                "neutral",
                "Save as PDF",
                "To read, print or share, with images, panels, tables and code blocks.",
            ),
        ):
            item = QHBoxLayout()
            item.setSpacing(12)
            item.addWidget(tile(icon, tone, 36), 0, Qt.AlignmentFlag.AlignTop)
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(label(title, "strong"))
            words.addWidget(label(text, "secondary", True))
            item.addLayout(words, 1)
            aside.addLayout(item)
        aside.addStretch()
        side = QWidget()
        side.setLayout(aside)
        side.setMaximumWidth(340)
        side.setMinimumWidth(240)
        outer.addWidget(side, 0, Qt.AlignmentFlag.AlignTop)
        outer.addStretch()
        return scroll

    def _field_label(self, text: str, buddy: QWidget) -> QLabel:
        widget = label(text, "field")
        widget.setBuddy(buddy)
        buddy.setAccessibleName(text)
        return widget

    def _show_token(self, on: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
        self.token.setEchoMode(mode)
        self.token_eye.setToolTip("Hide the token" if on else "Show the token")
        self._paint_token_eye()

    def _paint_token_eye(self) -> None:
        name = "eye-off" if self.token_eye.isChecked() else "eye"
        self.token_eye.setIcon(icons.icon(name, theme.color("muted")))

    def _load_settings(self) -> None:
        self.site.setText(self.settings.value("site", ""))
        self.email.setText(self.settings.value("email", ""))
        self.space.setEditText(self.settings.value("space", ""))
        self.parent_page.setText(self.settings.value("parent", ""))
        self.export_folder.setText(self.settings.value("export_folder", ""))
        pdf = self.settings.value("export_format", "markdown") == "pdf"
        (self.pdf_choice if pdf else self.md_choice).radio.setChecked(True)
        remember = self.settings.value("remember", False, type=bool)
        self.remember.setChecked(remember)
        if remember and self.site.text() and self.email.text():
            self.token.setText(credentials.load_token(self._site(), self.email.text().strip()))
        if self.settings.value("activity", False, type=bool):
            self.activity_btn.setChecked(True)
        else:
            self.activity.hide()
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        split = self.settings.value("import_split")
        if split is not None:
            self.import_split.restoreState(split)

    def _save_settings(self) -> None:
        self.settings.setValue("site", self.site.text().strip())
        self.settings.setValue("email", self.email.text().strip())
        self.settings.setValue("space", self._space_key())
        self.settings.setValue("parent", self.parent_page.text().strip())
        self.settings.setValue("export_folder", self.export_folder.text().strip())
        self.settings.setValue("export_format", "pdf" if self._export_pdf() else "markdown")
        self.settings.setValue("remember", self.remember.isChecked())
        self.settings.setValue("activity", self.activity_btn.isChecked())
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("import_split", self.import_split.saveState())
        site, email = self._site(), self.email.text().strip()
        if site and email:
            if self.remember.isChecked() and self.token.text():
                if not credentials.save_token(site, email, self.token.text()):
                    self._log("Couldn't save the token: no system keychain available", "warn")
            elif not self.remember.isChecked():
                credentials.forget_token(site, email)

    def _site(self) -> str:
        try:
            return normalise_site(self.site.text())
        except ValueError:
            return ""

    def _host(self) -> str:
        return self._site().split("://", 1)[-1] or "Confluence"

    def _has_credentials(self) -> bool:
        return bool(self.site.text().strip() and self.email.text().strip() and self.token.text())

    def _client(self) -> ConfluenceClient | None:
        """A client for the connection as entered, or None (after showing the
        connection form) if it isn't complete."""
        if not self._has_credentials():
            self._show_view(CONNECT)
            self._connect_message("Enter the site, email and API token first.")
            return None
        return ConfluenceClient(self.site.text(), self.email.text().strip(), self.token.text())

    def _start(self) -> None:
        """Connect with the remembered details, or ask for them."""
        self._set_connection("none")
        if self._has_credentials():
            self._show_view(IMPORT)
            self.sign_in(quiet=True)
        else:
            self._show_view(CONNECT)

    def sign_in(self, quiet: bool = False) -> None:
        if not self._has_credentials():
            missing = [
                name
                for name, field in (
                    ("site", self.site),
                    ("email", self.email),
                    ("token", self.token),
                )
                if not field.text().strip()
            ]
            self._connect_message(f"Enter the {_join(missing)} first.")
            return
        try:
            client = ConfluenceClient(
                self.site.text(), self.email.text().strip(), self.token.text()
            )
        except ValueError as e:
            self._connect_message(str(e))
            return
        self._save_settings()
        self._set_connection("connecting")
        self.connect_status.hide()

        def connected(me: dict) -> None:
            self.me = me.get("displayName") or ""
            self.lookups.reset(ConfluenceClient(client.base, *client.session.auth))
            self._set_connection("connected")
            self._log(f"Connected to {client.base} as {self.me or 'you'}", "info")
            if self.stack.currentIndex() == CONNECT:
                self._show_view(self._previous_view)
            self.load_spaces()
            self._resolve_all()

        def failed(message: str) -> None:
            self._set_connection("failed")
            self._show_view(CONNECT)
            self._connect_message(message)

        self._run(lambda _: client.myself(), connected, failed, quiet=quiet)

    def test_connection(self) -> None:  # the old name, kept for callers
        self.sign_in()

    def _connect_message(self, message: str) -> None:
        self.connect_status.setText(message)
        self.connect_status.setVisible(bool(message))

    def _set_connection(self, state: str) -> None:
        self.connection = state
        host = self._host() if self._site() else ""
        if state == "connected":
            self.chip.set_state("success", host, self.me, "Connected. Change the connection")
        elif state == "connecting":
            self.chip.set_state("warning", "Connecting…", "", host)
        elif state == "failed":
            self.chip.set_state("danger", "Can't connect", "", "Check the connection")
        else:
            self.chip.set_state("", "Not connected", "", "Connect to Confluence")
            self.lookups.reset(None)
        self._refresh_import()
        self._refresh_export()

    # --- import -----------------------------------------------------------

    def _import_view(self) -> QWidget:
        view = QWidget(objectName="view")
        outer = QHBoxLayout(view)
        outer.setContentsMargins(20, 20, 20, 12)
        self.import_split = QSplitter(Qt.Orientation.Horizontal)
        self.import_split.setHandleWidth(20)
        self.import_split.setChildrenCollapsible(False)

        left = QScrollArea(widgetResizable=True)
        inner = QWidget(objectName="scroll")
        column = QVBoxLayout(inner)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(16)
        column.addWidget(self._dropzone())
        column.addWidget(self._files_card())
        column.addWidget(self._destination_card())
        column.addStretch()
        left.setWidget(inner)
        left.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.setMinimumWidth(420)
        self.import_split.addWidget(left)
        self.import_split.addWidget(self._preview_card())
        self.import_split.setStretchFactor(0, 3)
        self.import_split.setStretchFactor(1, 2)
        self.import_split.setSizes([660, 460])
        outer.addWidget(self.import_split)
        return view

    def _dropzone(self) -> QFrame:
        zone = self.dropzone = QFrame(objectName="dropzone")
        zone.setMinimumHeight(420)
        col = QVBoxLayout(zone)
        col.setContentsMargins(48, 40, 48, 40)
        col.setSpacing(12)
        col.addStretch()
        mark = tile("upload", "accent", 56)
        col.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)
        heading = label("Drop Markdown files here", "h1")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(heading)
        text = label(
            "Each file becomes a Confluence page. Drop several at once and links between "
            "them become links between their pages.",
            "secondary",
            True,
        )
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(text)
        choose = button("Choose files…", "primary")
        choose.clicked.connect(self.choose_markdown)
        col.addSpacing(6)
        col.addWidget(choose, 0, Qt.AlignmentFlag.AlignHCenter)
        note = label(
            "Exported a page earlier? Its file goes back to the page it came from, as a new "
            "version.",
            "muted",
            True,
        )
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addSpacing(14)
        col.addWidget(note)
        col.addStretch()
        return zone

    def _files_card(self) -> QFrame:
        box = self.files_card = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(16, 14, 16, 14)
        head.setSpacing(8)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.files_title = label("Files", "h2")
        self.files_title.setTextFormat(Qt.TextFormat.RichText)
        words.addWidget(self.files_title)
        words.addWidget(
            label(
                "One page per file, sent in this order. Drop more .md files anywhere in the "
                "window.",
                "muted",
                True,
            )
        )
        head.addLayout(words, 1)
        self.clear_sent_btn = button("Clear sent", "ghost")
        self.clear_sent_btn.setToolTip("Take the files already sent off the list")
        self.clear_sent_btn.clicked.connect(self.clear_sent)
        self.clear_btn = button("Clear all", "ghost")
        self.clear_btn.clicked.connect(self.clear_files)
        self.add_btn = button("Add files…", "secondary", "plus")
        self.add_btn.setToolTip("Add Markdown files (Ctrl+O)")
        self.add_btn.clicked.connect(self.choose_markdown)
        for widget in (self.clear_sent_btn, self.clear_btn, self.add_btn):
            head.addWidget(widget, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(head)
        col.addWidget(divider())
        rows = QWidget()
        self.rows_layout = QVBoxLayout(rows)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(0)
        col.addWidget(rows)
        return box

    def _destination_card(self) -> QFrame:
        box = self.dest_card = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(2)
        self.dest_title = label("Where the new pages go", "h2")
        col.addWidget(self.dest_title)
        col.addWidget(label("Pages that are updated stay where they are.", "muted"))
        col.addSpacing(12)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(5)
        self.space = QComboBox(editable=True)
        self.space.lineEdit().setPlaceholderText("Space key, e.g. ENG")
        self.space.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.space.setMinimumWidth(180)
        self.space.currentTextChanged.connect(self._on_destination_changed)
        self.load_spaces_btn = button("", "ghost", "refresh")
        self.load_spaces_btn.setToolTip("Load the spaces you can see")
        self.load_spaces_btn.setAccessibleName("Reload spaces")
        self.load_spaces_btn.clicked.connect(self.load_spaces)
        space_row = QHBoxLayout()
        space_row.setSpacing(6)
        space_row.addWidget(self.space, 1)
        space_row.addWidget(self.load_spaces_btn)
        self.parent_page = QLineEdit(placeholderText="A page link or id; blank for the top")
        self.parent_page.textChanged.connect(self._on_parent_changed)
        self.parent_status = label("", "muted", True)
        grid.addWidget(self._field_label("Space", self.space), 0, 0)
        under = self._field_label("Under page", self.parent_page)
        under.setText("Under page <span style='font-weight:400'>(optional)</span>")
        grid.addWidget(under, 0, 1)
        grid.addLayout(space_row, 1, 0)
        grid.addWidget(self.parent_page, 1, 1)
        self.space_status = label("", "muted", True)
        grid.addWidget(self.space_status, 2, 0)
        grid.addWidget(self.parent_status, 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        col.addLayout(grid)
        return box

    def _preview_card(self) -> QFrame:
        box = card()
        box.setMinimumWidth(300)
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(12, 10, 12, 10)
        self.preview_tabs = Segmented(["As it will look", "What gets sent"], "Show")
        self.preview_tabs.buttons[1].setToolTip(
            "The page in Confluence's storage format: exactly what is sent"
        )
        self.preview_tabs.changed.connect(lambda i: self.preview_pages.setCurrentIndex(i + 1))
        self.preview_heading = label("What comes across", "h2")
        self.preview_heading.setContentsMargins(8, 6, 0, 6)
        self.open_file_btn = button("Open file", "ghost", "external")
        self.open_file_btn.setToolTip("Open the file in the app you edit Markdown with")
        self.open_file_btn.clicked.connect(self._open_current_file)
        head.addWidget(self.preview_tabs)
        head.addWidget(self.preview_heading)
        head.addStretch()
        head.addWidget(self.open_file_btn)
        col.addLayout(head)
        col.addWidget(divider())

        self.preview_pages = QStackedWidget()
        self.preview_pages.addWidget(self._import_help())
        page = QWidget()
        page_col = QVBoxLayout(page)
        page_col.setContentsMargins(20, 16, 12, 0)
        page_col.setSpacing(4)
        self.preview_badge = badge()
        page_col.addWidget(self.preview_badge, 0, Qt.AlignmentFlag.AlignLeft)
        self.preview = QTextBrowser(objectName="preview", openExternalLinks=True)
        page_col.addWidget(self.preview, 1)
        self.preview_pages.addWidget(page)
        self.storage = QPlainTextEdit(objectName="storage", readOnly=True)
        self.storage.setFont(theme.mono_font())
        self.storage.setToolTip("What gets sent to Confluence")
        self.preview_pages.addWidget(self.storage)
        col.addWidget(self.preview_pages, 1)
        return box

    def _import_help(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(20, 16, 20, 20)
        col.setSpacing(10)
        for text in (
            "Headings, lists, tables, quotes, links and task lists",
            "Code blocks, with their language",
            "Images beside the file, uploaded as attachments",
            "A front matter title:, or the first heading, as the page title",
        ):
            col.addLayout(self._check_item("check", "success", text))
        col.addSpacing(6)
        col.addWidget(divider())
        col.addSpacing(6)
        col.addWidget(label("What doesn't", "h2"))
        for text in (
            "Raw HTML, which shows as text",
            "Folders: pages sit side by side under one parent",
        ):
            col.addLayout(self._check_item("minus", "muted", text))
        col.addStretch()
        more = button("Everything that converts", "link", "external")
        more.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        more.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(HELP_URL)))
        col.addWidget(more, 0, Qt.AlignmentFlag.AlignLeft)
        return page

    def _check_item(self, icon: str, role: str, text: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        mark = QLabel()
        icons.set_icon(mark, icon, role, 16, 2.4 if icon == "check" else 2)
        row.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(label(text, "secondary" if role == "muted" else None, True), 1)
        return row

    def _import_footer(self) -> QFrame:
        bar = QFrame(objectName="footer")
        row = QHBoxLayout(bar)
        row.setContentsMargins(24, 12, 24, 12)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.import_summary = label("", "strong", True)
        self.import_detail = label("", "muted", True)
        words.addStretch()
        words.addWidget(self.import_summary)
        words.addWidget(self.import_detail)
        words.addStretch()
        row.addLayout(words, 1)
        self.import_progress = QProgressBar(textVisible=False)
        self.import_progress.setFixedWidth(200)
        self.import_progress.hide()
        row.addWidget(self.import_progress)
        self.import_back = button("Back", "secondary")
        self.import_back.clicked.connect(self._cancel_confirm)
        self.import_back.hide()
        row.addWidget(self.import_back)
        self.import_btn = button("Create pages", "primary")
        self.import_btn.setToolTip(SEND_SHORTCUT)
        self.import_btn.clicked.connect(self.run_import)
        row.addWidget(self.import_btn)
        return bar

    def choose_markdown(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, IMPORT_MARKDOWN, "", "Markdown (*.md *.markdown *.mdown *.mkd);;All files (*)"
        )
        if paths:
            self._show_view(IMPORT)
            self.add_markdown([Path(p) for p in paths])

    def add_markdown(self, paths: list[Path]) -> None:
        """Add files to the list (skipping ones already there), suggesting a
        title for each, and select the first one added. Link warnings are
        logged now; a link to a file added later is converted anyway."""
        known = {p.resolve() for p in self.files}
        added = []
        for path in sorted(paths, key=lambda p: p.name.lower()):
            if path.resolve() in known:
                continue
            try:
                text = read_markdown(path)
            except (OSError, UnicodeDecodeError) as e:
                self._log(f"Couldn't read {path}: {e}", "error")
                continue
            known.add(path.resolve())
            self.files.append(path)
            self.texts[path] = text
            self._add_row(path, text)
            added.append(path)
        if not added:
            return
        self._log(f"{_count(len(self.files), 'file')} to import")
        warnings = self._refresh_warnings()
        for path in added:
            for warning in warnings.get(path, []):
                self._log(f"{path.name}: {warning}", "warn")
        self._select(added[0])
        self._refresh_import()

    def _add_row(self, path: Path, text: str) -> FileRow:
        row = FileRow(path, page_title(text, path.stem), exported_page(text))
        self._read_exported(row, text)
        row.selected.connect(lambda r: self._select(r.path))
        row.removed.connect(lambda r: self._remove([r.path]))
        row.moved.connect(self._move_selection)
        row.changed.connect(self._on_row_changed)
        row.target_edited.connect(self._on_target_edited)
        row.open_clicked.connect(lambda r: self._open_url(self.created.get(r.path, "")))
        row.fix_clicked.connect(self._use_existing_page)
        self.rows_layout.addWidget(row)
        self.rows[path] = row
        self._refresh_row(row)
        self._resolve_target(row)
        return row

    @staticmethod
    def _read_exported(row: FileRow, text: str) -> None:
        meta = front_matter(text)
        row.exported_id = meta.get(PAGE_ID, "")
        row.exported_version = meta.get(VERSION, "")

    def remove_selected(self) -> None:
        if self.current is not None:
            self._remove([self.current])

    def _remove(self, paths: list[Path]) -> None:
        if not paths:
            return
        index = self.files.index(paths[0]) if paths[0] in self.files else 0
        for path in paths:
            if path not in self.files:
                continue
            self.files.remove(path)
            for store in (self.texts, self.created, self.results, self.sent_text):
                store.pop(path, None)
            row = self.rows.pop(path)
            self.rows_layout.removeWidget(row)
            row.deleteLater()
        self._cancel_confirm()
        if self.current not in self.files:
            self._select(self.files[min(index, len(self.files) - 1)] if self.files else None)
        self._warnings_timer.start()
        self._refresh_import()

    def clear_files(self) -> None:
        self._remove(list(self.files))

    def clear_sent(self) -> None:
        self._remove([p for p in self.files if p in self.created])

    def _select(self, path: Path | None) -> None:
        if path is not None and path not in self.rows:
            return
        self.current = path
        for p, row in self.rows.items():
            row.set_selected(p == path)
        self._show_preview(path)

    def _move_selection(self, row: FileRow, delta: int) -> None:
        index = self.files.index(row.path) + delta
        if 0 <= index < len(self.files):
            target = self.rows[self.files[index]]
            target.setFocus(Qt.FocusReason.TabFocusReason)
            self._select(target.path)

    def _titles(self) -> list[tuple[Path, str]]:
        return [(p, self.rows[p].title()) for p in self.files]

    def _targets(self) -> dict[Path, str]:
        """The page each file updates, as typed (a URL or id; blank if the
        file is set to update a page but none is given yet)."""
        return {p: self.rows[p].target_edit.text().strip() for p in self.files if self._updates(p)}

    def _updates(self, path: Path) -> bool:
        return self.rows[path].is_existing()

    def _converted(self, path: Path):
        title = self.rows[path].title()
        return to_storage(self.texts[path], path.parent, title, link_targets(self._titles()))

    def _refresh_warnings(self) -> dict[Path, list[str]]:
        """Recheck every file's conversion warnings (links to other files
        depend on the whole list) and show them on the rows."""
        found = {}
        for path in self.files:
            try:
                found[path] = self._converted(path).warnings
            except ValueError as e:
                found[path] = [str(e)]
            self.rows[path].warnings = found[path]
            self._refresh_row(self.rows[path])
        return found

    def _show_preview(self, path: Path | None) -> None:
        showing = path is not None
        self.preview_tabs.setVisible(showing)
        self.open_file_btn.setVisible(showing)
        self.preview_heading.setVisible(not showing)
        if not showing:
            self.preview_pages.setCurrentIndex(0)
            self.preview.clear()
            self.storage.clear()
            return
        self.preview_pages.setCurrentIndex(self.preview_tabs.index() + 1)
        try:  # the file may have been edited since it was added
            self.texts[path] = read_markdown(path)
        except (OSError, UnicodeDecodeError):
            pass
        self._check_edited(path)
        row = self.rows[path]
        title = row.title().strip() or path.stem
        _, body = split_front_matter(self.texts[path])
        self.preview.setSearchPaths([str(path.parent)])  # so relative images show
        self.preview.setMarkdown(f"# {_md_escape(title)}\n\n{_without_heading(body, title)}")
        try:
            self.storage.setPlainText(self._converted(path).storage)
        except ValueError as e:
            self.storage.setPlainText(str(e))
        text, kind = self._preview_badge(path)
        set_badge(self.preview_badge, text, kind)

    def _preview_badge(self, path: Path) -> tuple[str, str]:
        row, result = self.rows[path], self.results.get(path)
        if path in self.created and result is not None:
            if result.updated:
                return f"Updated to version {result.version}", "success"
            return "Created", "success"
        if row.is_existing():
            if row.exported_version and self._target_is_export(row):
                return f"Becomes version {int(row.exported_version) + 1}, if unchanged", "neutral"
            return "Updates an existing page", "neutral"
        space = self._space_key()
        return (f"New page in {space}" if space else "New page"), "new"

    def _check_edited(self, path: Path) -> None:
        """A sent file edited since is ready to send again."""
        if path in self.created and path in self.sent_text:
            if self.texts.get(path) != self.sent_text[path]:
                self.created.pop(path)
                self.results.pop(path, None)
                self.sent_text.pop(path)
                self._read_exported(self.rows[path], self.texts[path])
                self._log(f"{path.name} changed since it was sent: ready to send again")
                self._refresh_row(self.rows[path])
                self._refresh_import()

    def _on_row_changed(self, row: FileRow) -> None:
        self._cancel_confirm()
        self.import_problem = ""
        if row.path == self.current:
            self._show_preview(row.path)
        self._refresh_row(row)
        self._warnings_timer.start()
        self._refresh_import()

    def _on_target_edited(self, row: FileRow) -> None:
        timer = getattr(row, "_lookup_timer", None)
        if timer is None:
            timer = row._lookup_timer = QTimer(row, singleShot=True, interval=400)
            timer.timeout.connect(lambda: self._resolve_target(row))
        self._show_target_status(row)
        timer.start()

    def _target_is_export(self, row: FileRow) -> bool:
        """Whether the row updates the very page its file was exported from."""
        try:
            return (
                bool(row.exported_id) and parse_page_id(row.target_edit.text()) == row.exported_id
            )
        except ValueError:
            return False

    def _show_target_status(self, row: FileRow) -> None:
        """What can be said about the page to update without asking Confluence."""
        text = row.target_edit.text().strip()
        exported = row.exported_version if self._target_is_export(row) else ""
        row.set_overwrite_version(exported if exported.isdigit() else "")
        if not text:
            row.set_resolved("Paste the link of the page this file should update.", "muted")
            return
        try:
            page_id = parse_page_id(text)
        except ValueError:
            row.set_resolved("That isn't a page link or id.", "error")
            return
        note = f", exported at version {exported}" if exported else ""
        row.set_resolved(f"Page {page_id}{note}. It stays where it is.", "muted")

    def _resolve_target(self, row: FileRow) -> None:
        if not shiboken6.isValid(row):
            return
        self._show_target_status(row)
        try:
            page_id = parse_page_id(row.target_edit.text())
        except ValueError:
            return
        if not page_id or not row.is_existing():
            return

        def found(ok: bool, page) -> None:
            if not shiboken6.isValid(row) or parse_page_id_safe(row.target_edit.text()) != page_id:
                return
            if not ok:
                row.set_resolved(f"Couldn't open this page: {html.escape(page)}", "error")
                return
            self._show_target_page(row, page)

        self.lookups.page(page_id, found)

    def _show_target_page(self, row: FileRow, page: dict) -> None:
        """Say which page a file will update, and whether it changed since
        the file was exported from it."""
        version = (page.get("version") or {}).get("number", "")
        space = self._space_name(page.get("spaceId"))
        where = f" in {html.escape(space)}" if space else ""
        title = html.escape(page.get("title", ""))
        exported = row.exported_version if self._target_is_export(row) else ""
        if exported.isdigit() and str(version) != exported:
            row.set_resolved(
                f"<b>{title}</b>{where} was edited in Confluence since you exported it "
                f"(version {exported}, now {version}).",
                "warning",
            )
        else:
            row.set_resolved(f"✓ <b>{title}</b>{where}, at version {version}.", "success")

    def _resolve_all(self) -> None:
        for row in self.rows.values():
            self._resolve_target(row)
        self._resolve_parent()
        for page_row in self.export_rows:
            self._resolve_export_row(page_row)

    def _refresh_row(self, row: FileRow) -> None:
        path, result = row.path, self.results.get(row.path)
        warnings = getattr(row, "warnings", [])
        warning = "; ".join(warnings)
        if path in self.created and result is not None:
            _show_sent(row, result, warning)
            return
        row.file_label.setText(
            path.name + (" · exported from Confluence" if row.exported_id else "")
        )
        row.open_btn.hide()
        if result is not None and result.error:
            error = re.sub(r"^\d{3} ", "", result.error)  # the status code says little here
            row.set_status("x", "danger", "Not sent", "danger", error, "error", failed=True)
            row.fix_btn.setVisible(_title_clash(result) and not row.is_existing())
            return
        row.fix_btn.hide()
        if row.is_existing():
            version = row.exported_version if self._target_is_export(row) else ""
            text = f"Updates v{version}" if version.isdigit() else "Updates a page"
            row.set_status("refresh", "neutral", text, "neutral", warning)
        else:
            row.set_status("file", "neutral", "New page", "new", warning)

    def _open_current_file(self) -> None:
        if self.current is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.current)))

    def _pending(self) -> list[tuple[Path, str]]:
        """Files not yet sent: a re-run after fixing a failure skips the rest."""
        return [(p, t) for p, t in self._titles() if p not in self.created]

    def _refresh_import(self) -> None:
        """Bring the list's header, the destination card, the footer and the
        tab's count up to date with the files and their settings."""
        if not hasattr(self, "import_btn"):
            return
        has_files = bool(self.files)
        self.dropzone.setVisible(not has_files)
        self.files_card.setVisible(has_files)
        pending = self._pending()
        updates = [p for p, _ in pending if self._updates(p)]
        creates = [p for p, _ in pending if not self._updates(p)]
        failed = [p for p, _ in pending if p in self.results and self.results[p].error]
        muted = theme.color("muted")
        self.files_title.setText(
            f"Files <span style='color:{muted}; font-weight:500'>{len(self.files)}</span>"
        )
        self.clear_sent_btn.setVisible(bool(self.created))
        self.clear_btn.setVisible(has_files)
        self.dest_card.setVisible(bool(creates))
        self.dest_title.setText(
            "Where the new page goes"
            if len(creates) == 1
            else f"Where the {len(creates)} new pages go"
        )
        self.nav_import.set_count(len(pending), "danger" if failed else "")

        if self.confirming:
            return
        self.import_back.hide()
        names = {p: t.strip() or p.stem for p, t in pending}
        if not pending:
            self._show_nothing_to_import()
            return
        self.import_btn.setEnabled(not self._busy())
        self.import_btn.setText(_import_action(len(pending), failed, creates, updates))

        if failed:
            sent = len(self.files) - len(pending)
            summary = f"{sent} of {_count(len(self.files), 'page')} sent."
            what = _join([names[p] for p in failed])
            detail = f"{what} {'was' if len(failed) == 1 else 'were'} not sent: fix and retry."
        else:
            summary = self._plan(creates, updates, names)
            detail = (
                f"On {self._host()}. You'll confirm before anything is sent."
                if self._has_credentials()
                else "Connect to Confluence to send them."
            )
        self._footer(self.import_summary, summary)
        if self.import_problem:
            self._footer(self.import_detail, self.import_problem, "error")
        else:
            self._footer(self.import_detail, detail)

    def _show_nothing_to_import(self) -> None:
        self.import_btn.setText("Create pages")
        self.import_btn.setEnabled(False)
        if self.files:
            self._footer(self.import_summary, f"All {_count(len(self.files), 'page')} sent.")
            self._footer(self.import_detail, "Add more files, or clear the sent ones.")
        else:
            self._footer(self.import_summary, "")
            self._footer(self.import_detail, "Add Markdown files to see what will be created.")

    def _plan(self, creates: list[Path], updates: list[Path], names: dict[Path, str]) -> str:
        parts = []
        if creates:
            space = self._space_key()
            where = f" in {space}" if space else ""
            parent = self.parent_page.text().strip()
            if parent and space:
                where += f" under {self.parent_title or 'the page given'}"
            parts.append(
                f"Create {names[creates[0]] if len(creates) == 1 else _count(len(creates), 'page')}"
                f"{where}"
            )
        if updates:
            what = names[updates[0]] if len(updates) == 1 else _count(len(updates), "page")
            parts.append(f"update {what}" if creates else f"Update {what}")
        return ", and ".join(parts)

    def _footer(self, widget: QLabel, text: str, role: str | None = None) -> None:
        widget.setText(text)
        widget.setVisible(bool(text))
        if role or widget is self.import_detail or widget is self.export_detail:
            theme.set_prop(widget, "role", role or "muted")

    def _space_key(self) -> str:
        text = self.space.currentText().strip()
        index = self.space.findText(text)
        if index >= 0 and self.space.itemData(index):
            return self.space.itemData(index)
        return text.split()[0] if text else ""

    def _space_name(self, space_id) -> str:
        space = self.spaces.get(str(space_id))
        return space.get("key", "") if space else ""

    def load_spaces(self) -> None:
        client = self._client()
        if not client:
            return
        self.space_status.setText("Loading spaces…")

        def loaded(spaces: list[dict]) -> None:
            current = self._space_key()
            self.spaces = {str(s.get("id")): s for s in spaces}
            self.space.blockSignals(True)
            self.space.clear()
            for s in sorted(spaces, key=lambda s: (s.get("name") or "").lower()):
                self.space.addItem(f"{s['key']} · {s.get('name', '')}", s["key"])
            index = self.space.findData(current)
            if index >= 0:
                self.space.setCurrentIndex(index)
            else:
                self.space.setEditText(current)
            self.space.blockSignals(False)
            self.space_status.setText(f"{_count(len(spaces), 'space')} you can see")
            self._refresh_import()
            self._resolve_all()

        def failed(message: str) -> None:
            self.space_status.setText("Couldn't load the spaces; type the key.")
            self._log(f"Couldn't load the spaces: {message}", "warn")

        self._run(lambda _: list(client.spaces()), loaded, failed, quiet=True)

    def _on_destination_changed(self) -> None:
        self._cancel_confirm()
        self.import_problem = ""
        if self.current is not None:
            set_badge(self.preview_badge, *self._preview_badge(self.current))
        self._refresh_import()

    def _on_parent_changed(self) -> None:
        self.parent_title = ""
        self._show_parent_status()
        self._parent_timer.start()
        self._on_destination_changed()

    def _show_parent_status(self) -> bool:
        """Say what can be said about the parent page offline; True if it's a page id."""
        text = self.parent_page.text().strip()
        theme.set_prop(self.parent_page, "invalid", False)
        if not text:
            self._status(self.parent_status, "At the top of the space.", "muted")
            return False
        try:
            page_id = parse_page_id(text)
        except ValueError:
            theme.set_prop(self.parent_page, "invalid", True)
            self._status(self.parent_status, "That isn't a page link or id.", "error")
            return False
        self._status(self.parent_status, f"Page {page_id}", "muted")
        return True

    def _resolve_parent(self) -> None:
        if not self._show_parent_status():
            return
        page_id = parse_page_id(self.parent_page.text())

        def found(ok: bool, page) -> None:
            if parse_page_id_safe(self.parent_page.text()) != page_id:
                return
            if not ok:
                self._status(self.parent_status, f"Couldn't open this page: {page}", "error")
                return
            self.parent_title = page.get("title", "")
            space = self._space_name(page.get("spaceId"))
            where = f" in {space}" if space else ""
            self._status(self.parent_status, f"✓ {self.parent_title}{where}", "success")
            if space and self._space_key() and space != self._space_key():
                self._status(
                    self.parent_status,
                    f"{self.parent_title} is in {space}, not {self._space_key()}.",
                    "error",
                )
            self._refresh_import()

        self.lookups.page(page_id, found)

    @staticmethod
    def _status(widget: QLabel, text: str, role: str) -> None:
        widget.setText(text)
        theme.set_prop(widget, "role", role)

    def _import_check(self) -> str:
        """Why the batch can't be sent as it stands, or ''."""
        files = self._pending()
        targets = self._targets()
        try:
            check_titles(files)
            for path, _ in files:
                if path in targets and not targets[path]:
                    return f"Paste the link of the page {path.name} should update."
            updates = check_targets(files, targets)
            parse_page_id(self.parent_page.text())
        except ValueError as e:
            return str(e)
        if len(updates) < len(files) and not self._space_key():
            return "Choose the space for the new pages."
        return ""

    def run_import(self) -> None:
        if self.confirming:
            self._send_import()
            return
        files = self._pending()
        if not files:
            return
        self.import_problem = self._import_check()
        if self.import_problem:
            self._refresh_import()
            if "space" in self.import_problem:
                self.space.setFocus()
            return
        if not self._client():
            return
        targets = self._targets()
        creates = [t.strip() for p, t in files if p not in targets]
        updates = [t.strip() for p, t in files if p in targets]
        sentences = []
        if creates:
            are = "is" if len(creates) == 1 else "are"
            sentences.append(f"{_join(creates)} {are} created in {self._space_key()}.")
        if updates:
            get = "gets" if len(updates) == 1 else "get"
            sentences.append(f"{_join(updates)} {get} a new version.")
        self.confirming = True
        self._footer(self.import_summary, f"Send {_count(len(files), 'page')} to {self._host()}?")
        self._footer(self.import_detail, " ".join(sentences))
        self.import_back.show()
        self.import_btn.setText(f"Send {_count(len(files), 'page')}")
        self.import_btn.setFocus()

    def _cancel_confirm(self) -> None:
        if self.confirming:
            self.confirming = False
            self._refresh_import()

    def _send_import(self) -> None:
        self.confirming = False
        files = self._pending()
        problem = self._import_check()
        client = self._client() if not problem else None
        if problem or client is None:
            self.import_problem = problem
            self._refresh_import()
            return
        targets = self._targets()
        overwrite = {p for p, _ in files if p in targets and self.rows[p].overwrite()}
        parent, pages = self.parent_page.text(), link_targets(self._titles())
        space_key = self._space_key()
        self._log(f"Sending {_count(len(files), 'page')} to {client.base}")
        self._run(
            lambda progress: import_files(
                client, files, space_key, parent, progress, pages, targets, overwrite
            ),
            self._show_import_results,
            lambda message: self._import_failed(message),
        )

    def _import_failed(self, message: str) -> None:
        self.import_problem = message
        self._refresh_import()

    def _show_import_results(self, results: list[ImportResult]) -> None:
        for result in results:
            path = result.path
            for warning in result.warnings:
                self._log(f"{path.name}: {warning}", "warn")
            self.results[path] = result
            if result.error:
                self._log(f"{path.name}: {result.error}", "error")
            else:
                self._record_sent(result)
            if path in self.rows:
                self.rows[path].warnings = result.warnings
                self._refresh_row(self.rows[path])
        sent = sum(1 for r in results if not r.error)
        if len(results) > 1:
            self._log(f"Sent {sent} of {_count(len(results), 'page')}")
        self.import_problem = ""
        failed = [r.path for r in results if r.error and r.path in self.rows]
        if failed:
            self._select(failed[0])
        elif self.current is not None:
            self._show_preview(self.current)
        self._refresh_import()

    def _record_sent(self, result: ImportResult) -> None:
        """Log a page that was sent, and reread its file."""
        path = result.path
        self.created[path] = result.url
        images = f" with {_count(result.attachments, 'image')}" if result.attachments else ""
        done = (
            f"Updated '{result.title}' to version {result.version}"
            if result.updated
            else f"Created '{result.title}'"
        )
        self._log(f"{done}{images}", "ok", result.url)
        try:  # its front matter now records the new version
            self.sent_text[path] = self.texts[path] = read_markdown(path)
        except (OSError, UnicodeDecodeError):
            pass
        if path in self.rows:
            self._read_exported(self.rows[path], self.texts.get(path, ""))

    def _use_existing_page(self, row: FileRow) -> None:
        """After 'a page with this title already exists': point the file at
        that page instead, so it becomes a new version of it."""
        client, space_key, title = self._client(), self._space_key(), row.title().strip()
        if client is None or not space_key:
            return

        def find(_):
            space = client.space_by_key(space_key)
            page = client.page_by_title(space["id"], title)
            return client.page_url(page) if page else ""

        def found(url: str) -> None:
            if not shiboken6.isValid(row):
                return
            if not url:
                self._log(f"No page called '{title}' in {space_key} after all", "warn")
                return
            self.results.pop(row.path, None)
            row.set_target(url)
            self._log(f"{row.path.name} will update the page '{title}' in {space_key}")
            self._refresh_row(row)
            self._refresh_import()

        self._run(find, found)

    # --- export -----------------------------------------------------------

    def _export_view(self) -> QWidget:
        scroll = QScrollArea(widgetResizable=True)
        view = QWidget(objectName="view")
        scroll.setWidget(view)
        outer = QHBoxLayout(view)
        outer.setContentsMargins(20, 20, 20, 12)
        outer.setSpacing(20)
        outer.addWidget(self._pages_card(), 3, Qt.AlignmentFlag.AlignTop)
        side = QVBoxLayout()
        side.setSpacing(16)
        side.addWidget(self._save_as_card())
        side.addWidget(self._save_to_card())
        side.addStretch()
        outer.addLayout(side, 2)
        return scroll

    def _pages_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QVBoxLayout()
        head.setContentsMargins(16, 14, 16, 14)
        head.setSpacing(2)
        title_row = QHBoxLayout()
        self.pages_title = label("Pages", "h2")
        self.pages_title.setTextFormat(Qt.TextFormat.RichText)
        title_row.addWidget(self.pages_title)
        title_row.addStretch()
        self.clear_pages_btn = button("Clear list", "ghost")
        self.clear_pages_btn.clicked.connect(self.clear_export_pages)
        title_row.addWidget(self.clear_pages_btn)
        head.addLayout(title_row)
        self.pages_hint = label("", "muted", True)
        head.addWidget(self.pages_hint)
        head.addSpacing(10)
        entry = QHBoxLayout()
        entry.setSpacing(8)
        self.page_input = PasteLineEdit()
        self.page_input.setPlaceholderText("Paste page links or ids. Several at once is fine.")
        self.page_input.setAccessibleName("Page link or id")
        self.page_input.submitted.connect(self.add_export_pages)
        add = button("Add", "secondary")
        add.clicked.connect(lambda: self.page_input.submitted.emit(self.page_input.text().split()))
        add.clicked.connect(self.page_input.clear)
        entry.addWidget(self.page_input, 1)
        entry.addWidget(add)
        head.addLayout(entry)
        col.addLayout(head)
        col.addWidget(divider())
        rows = QWidget()
        self.page_rows_layout = QVBoxLayout(rows)
        self.page_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.page_rows_layout.setSpacing(0)
        col.addWidget(rows)
        self.pages_empty = label("No pages yet. Paste a page's link above.", "muted")
        self.pages_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pages_empty.setContentsMargins(16, 28, 16, 28)
        col.addWidget(self.pages_empty)
        return box

    def _save_as_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(10)
        heading = label("Save as", "h2")
        col.addWidget(heading)
        self.export_to_import = QCheckBox("Put the files on Import, ready to send back")
        self.export_to_import.setChecked(True)
        self.md_choice = ChoiceCard(
            "Markdown",
            "To edit, by hand or with an AI assistant, then send back. Each file updates the "
            "page it came from.",
            self.export_to_import,
        )
        paper = "Letter" if _letter_paper() else "A4"
        self.pdf_choice = ChoiceCard(
            "PDF", f"To read, print or share. {paper}, with images, panels, tables and code blocks."
        )
        group = QButtonGroup(box)
        group.addButton(self.md_choice.radio)
        group.addButton(self.pdf_choice.radio)
        self.md_choice.radio.setChecked(True)
        self.md_choice.radio.toggled.connect(self._on_export_format)
        col.addWidget(self.md_choice)
        col.addWidget(self.pdf_choice)
        return box

    def _save_to_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(10)
        col.addWidget(label("Save to", "h2"))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.export_folder = QLineEdit(placeholderText="Choose a folder")
        self.export_folder.setAccessibleName("Folder")
        self.export_folder.textChanged.connect(self._refresh_export)
        browse = button("Choose…", "secondary", "folder")
        browse.clicked.connect(self.choose_export_folder)
        self.open_folder_btn = button("Open", "ghost")
        self.open_folder_btn.setToolTip("Open the folder")
        self.open_folder_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.export_folder.text()))
        )
        row.addWidget(self.export_folder, 1)
        row.addWidget(browse)
        row.addWidget(self.open_folder_btn)
        col.addLayout(row)
        self.export_replace = QCheckBox("Replace files already there")
        self.export_replace.toggled.connect(self._refresh_export)
        col.addWidget(self.export_replace)
        replace_help = label(
            "Off: a page whose file is already there is skipped, so edits you haven't sent "
            "back aren't lost.",
            "muted",
            True,
        )
        replace_help.setContentsMargins(26, 0, 0, 0)
        col.addWidget(replace_help)
        return box

    def _export_footer(self) -> QFrame:
        bar = QFrame(objectName="footer")
        row = QHBoxLayout(bar)
        row.setContentsMargins(24, 12, 24, 12)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.export_summary = label("", "strong", True)
        self.export_detail = label("", "muted", True)
        words.addStretch()
        words.addWidget(self.export_summary)
        words.addWidget(self.export_detail)
        words.addStretch()
        row.addLayout(words, 1)
        self.export_progress = QProgressBar(textVisible=False)
        self.export_progress.setFixedWidth(200)
        self.export_progress.hide()
        row.addWidget(self.export_progress)
        self.export_btn = button("Export", "primary")
        self.export_btn.setToolTip(SEND_SHORTCUT)
        self.export_btn.clicked.connect(self.run_export)
        row.addWidget(self.export_btn)
        return bar

    def _export_pdf(self) -> bool:
        return self.pdf_choice.radio.isChecked()

    def _on_export_format(self) -> None:
        self.export_to_import.setEnabled(not self._export_pdf())
        self.export_problem = ""
        self._refresh_export()

    def choose_export_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Save to", self.export_folder.text())
        if folder:
            self.export_folder.setText(folder)

    def add_export_pages(self, texts: list[str]) -> None:
        known = {r.text for r in self.export_rows} | {r.page_id for r in self.export_rows}
        for text in texts:
            text = text.strip()
            if not text or text in known:
                continue
            row = PageRow(text)
            try:
                row.page_id = parse_page_id(text)
            except ValueError:
                row.show_problem("Not a page link or id. It's left out.")
            if row.page_id in known:
                continue
            known |= {text, row.page_id}
            row.removed.connect(self._remove_export_row)
            row.moved.connect(self._move_export_selection)
            row.open_clicked.connect(
                lambda r: r.path and QDesktopServices.openUrl(QUrl.fromLocalFile(str(r.path)))
            )
            self.export_rows.append(row)
            self.page_rows_layout.addWidget(row)
            if row.page_id:
                self._resolve_export_row(row)
        self.export_problem = ""
        self._refresh_export()

    def _resolve_export_row(self, row: PageRow) -> None:
        if not row.page_id or row.path is not None:
            return
        row.show_page("", f"Page {row.page_id} · checked when you connect")

        def found(ok: bool, page) -> None:
            if not shiboken6.isValid(row):
                return
            if not ok:
                row.show_problem(
                    "Couldn't open this page. Check the link, and that you can see the page. "
                    "It's left out."
                )
            else:
                version = (page.get("version") or {}).get("number", "")
                space = self._space_name(page.get("spaceId"))
                meta = " · ".join(x for x in (space, f"version {version}" if version else "") if x)
                row.show_page(page.get("title", ""), meta)
            self._refresh_export()

        if self.lookups.client is not None:
            row.meta.setText("Checking…")
        self.lookups.page(row.page_id, found)

    def _remove_export_row(self, row: PageRow) -> None:
        if row in self.export_rows:
            index = self.export_rows.index(row)
            self.export_rows.remove(row)
            self.page_rows_layout.removeWidget(row)
            row.deleteLater()
            if self.export_rows:
                self.export_rows[min(index, len(self.export_rows) - 1)].setFocus()
        self._refresh_export()

    def _move_export_selection(self, row: PageRow, delta: int) -> None:
        index = self.export_rows.index(row) + delta
        if 0 <= index < len(self.export_rows):
            self.export_rows[index].setFocus()

    def clear_export_pages(self) -> None:
        for row in list(self.export_rows):
            self._remove_export_row(row)

    def _existing_file(self, row: PageRow) -> Path | None:
        """The file a page would be saved as, if it's already in the folder."""
        folder = self.export_folder.text().strip()
        if not folder or not row.title:
            return None
        suffix = ".pdf" if self._export_pdf() else ".md"
        path = Path(folder).expanduser() / f"{safe_filename(row.title) or row.page_id}{suffix}"
        return path if path.exists() else None

    def _export_plan(self) -> tuple[list[PageRow], list[PageRow], list[PageRow]]:
        """The rows to send, those skipped as their file is there, and those left out."""
        send, skipped, left_out = [], [], []
        for row in self.export_rows:
            if row.path is not None:
                continue
            if row.problem or not row.page_id:
                left_out.append(row)
            elif not self.export_replace.isChecked() and self._existing_file(row):
                skipped.append(row)
            else:
                send.append(row)
        return send, skipped, left_out

    def _refresh_export(self) -> None:
        if not hasattr(self, "export_btn"):
            return
        pdf = self._export_pdf()
        rows = self.export_rows
        muted = theme.color("muted")
        self.pages_title.setText(
            f"Pages <span style='color:{muted}; font-weight:500'>{len(rows)}</span>"
            if rows
            else "Pages"
        )
        self.pages_hint.setText(
            "Each one is checked as you add it."
            if self.connection == "connected"
            else "They're checked once you're connected."
        )
        self.pages_empty.setVisible(not rows)
        self.clear_pages_btn.setVisible(bool(rows))
        folder = self.export_folder.text().strip()
        self.open_folder_btn.setVisible(bool(folder) and Path(folder).expanduser().is_dir())
        send, skipped, left_out = self._export_plan()
        for row in rows:
            if row.path is not None:
                continue
            if row in skipped:
                set_badge(row.badge, "File already there", "warning")
            else:
                set_badge(row.badge, "", "neutral")

        n = len(send)
        self.export_btn.setText(_export_action(n, pdf))
        self.export_btn.setEnabled(bool(n) and not self._busy())
        self._footer(self.export_summary, _export_summary(send, skipped, folder, pdf))
        if self.export_problem:
            self._footer(self.export_detail, self.export_problem, "error")
        else:
            notes = _export_notes(bool(rows), n, skipped, left_out, folder)
            self._footer(self.export_detail, " ".join(notes))

    def run_export(self) -> None:
        send, _, _ = self._export_plan()
        folder = self.export_folder.text().strip()
        if not send:
            return
        if not folder:
            self.export_problem = "Choose the folder to save the files in."
            self._refresh_export()
            self.export_folder.setFocus()
            return
        client = self._client()
        if not client:
            return
        self.export_problem = ""
        replace, pdf = self.export_replace.isChecked(), self._export_pdf()
        pages = [r.text for r in send]
        self._log(
            f"Exporting {_count(len(pages), 'page')} as {'PDF' if pdf else 'Markdown'} to {folder}"
        )
        self._run(
            lambda progress: export_pages(
                client, pages, Path(folder).expanduser(), replace, progress, pdf
            ),
            self._show_export_results,
            self._export_failed,
        )

    def _export_failed(self, message: str) -> None:
        self.export_problem = message
        self._refresh_export()

    def _show_export_results(self, results: list[ExportResult]) -> None:
        saved = []
        rows = {r.text: r for r in self.export_rows if r.path is None}
        for result in results:
            name = f"'{result.title}'" if result.title else result.page
            row = rows.pop(result.page, None)
            if result.error:
                self._log(f"{name}: {result.error}", "error")
                if row is not None:
                    self._status(row.meta, result.error, "error")
                    set_tile(row.tile, "x", "danger")
                    set_badge(row.badge, "Not saved", "danger")
                continue
            self._record_saved(result, name, row)
            saved.append(result.path)
        if len(results) > 1:
            self._log(f"Exported {len(saved)} of {_count(len(results), 'page')}")
        markdown = [p for p in saved if p.suffix == ".md"]
        if markdown and self.export_to_import.isChecked():
            self._import_exported(markdown)
        self._refresh_export()

    def _record_saved(self, result: ExportResult, name: str, row: PageRow | None) -> None:
        """Log a page that was saved, and show it on its row."""
        for warning in result.warnings:
            self._log(f"{result.path.name}: {warning}", "warn")
        details = [_count(result.images, "image")] if result.images else []
        if result.raw:
            details.append(f"{result.raw} parts kept as Confluence markup")
        extra = f" ({', '.join(details)})" if details else ""
        self._log(f"Exported {name}{extra}", "ok", QUrl.fromLocalFile(str(result.path)).toString())
        if row is not None:
            row.path = result.path
            row.show_page(result.title, f"Saved as {result.path.name}{extra}")
            set_tile(row.tile, "check", "success")
            set_badge(row.badge, "Saved", "success")
            row.open_btn.show()

    def _import_exported(self, markdown: list[Path]) -> None:
        """Add freshly exported files to Import, ready to send back."""
        for path in markdown:  # a fresh export replaces the file's old row
            if path in self.files:
                self._remove([path])
        self.add_markdown(markdown)
        self._log(f"{_count(len(markdown), 'file')} ready to send back on Import")

    # --- activity ---------------------------------------------------------

    def _activity_panel(self) -> QFrame:
        panel = QFrame(objectName="activity")
        panel.setMinimumHeight(110)
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(24, 8, 16, 2)
        head.addWidget(label("Activity", "strong"))
        head.addStretch()
        copy = button("Copy", "ghost")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.log.toPlainText()))
        hide = button("Hide", "ghost")
        hide.clicked.connect(lambda: self.activity_btn.setChecked(False))
        head.addWidget(copy)
        head.addWidget(hide)
        col.addLayout(head)
        self.log = QTextBrowser(objectName="log")
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(QDesktopServices.openUrl)
        self.log.document().setDocumentMargin(4)
        self.log.setContentsMargins(20, 0, 0, 0)
        self.log.setViewportMargins(20, 0, 8, 8)
        col.addWidget(self.log)
        return panel

    def _show_activity(self, on: bool) -> None:
        self.activity.setVisible(on)
        if on:
            self.unseen, self.unseen_tone = 0, ""
            self.activity_btn.set_count(0)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _log(self, message: str, kind: str = "info", url: str = "") -> None:
        """Add a line to Activity. kind: info, ok, warn or error."""
        c = theme.colors()
        symbol, role = {
            "ok": ("✓", "success"),
            "warn": ("!", "warning"),
            "error": ("✕", "danger"),
        }.get(kind, ("•", "muted"))
        time = datetime.now().strftime("%H:%M:%S")
        line = (
            f'<span style="color:{c["muted"]}">{time}</span>&nbsp;&nbsp;'
            f'<b style="color:{c[role]}">{symbol}</b>&nbsp;&nbsp;{html.escape(message)}'
        )
        if url:
            link = html.escape(url, quote=True)
            line += f': <a href="{link}">{html.escape(url)}</a>'
        self.log.append(line)
        if kind in ("warn", "error") and not self.activity_btn.isChecked():
            self.unseen += 1
            if kind == "error" or not self.unseen_tone:
                self.unseen_tone = "danger" if kind == "error" else "warning"
            self.activity_btn.set_count(self.unseen, self.unseen_tone)

    def _log_link(self, message: str, url: str) -> None:  # the old name, kept for callers
        self._log(message.rstrip(": "), "ok", url)

    # --- plumbing ---------------------------------------------------------

    def dragEnterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._dropped_markdown(event):
            event.acceptProposedAction()
            if self.stack.currentIndex() != IMPORT and self._has_credentials():
                self._show_view(IMPORT)
            theme.set_prop(self.dropzone, "active", True)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        theme.set_prop(self.dropzone, "active", False)

    def dropEvent(self, event) -> None:  # noqa: N802 (Qt override)
        theme.set_prop(self.dropzone, "active", False)
        self._show_view(IMPORT)
        self.add_markdown(self._dropped_markdown(event))

    @staticmethod
    def _dropped_markdown(event) -> list[Path]:
        return [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile() and url.toLocalFile().lower().endswith(MARKDOWN_SUFFIXES)
        ]

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        """Coming back to the window: the selected file may have been edited."""
        super().changeEvent(event)
        if event.type() == event.Type.ActivationChange and self.isActiveWindow():
            if self.current is not None and self.current in self.rows:
                self._show_preview(self.current)

    def _busy(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _run(self, job, on_success, on_failure=None, quiet: bool = False) -> None:
        """Run a job off the UI thread. quiet: no progress bars or disabled
        buttons (for connecting and loading spaces)."""
        if self.worker and self.worker.isRunning():
            self.worker.wait()
        worker = self.worker = Worker(job, self)
        if not quiet:
            self._set_busy(True)
            worker.progress.connect(self._on_progress)
        worker.succeeded.connect(on_success)
        worker.failed.connect(lambda msg: self._log(f"Error: {msg}", "error"))
        if on_failure is not None:
            worker.failed.connect(on_failure)
        # only the latest job's end clears the busy state
        worker.finished.connect(lambda: self._set_busy(False) if self.worker is worker else None)
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        for bar in (self.import_progress, self.export_progress):
            if total <= 0:
                bar.setRange(0, 0)  # unknown total: busy indicator
            else:
                bar.setRange(0, max(total, done))
                bar.setValue(done)
        if total > 0:
            self._footer(self.import_detail, f"Sending… {done} of {total} steps")
            self._footer(self.export_detail, f"Working… {done} of {_count(total, 'page')}")

    def _set_busy(self, busy: bool) -> None:
        for widget in (self.connect_btn, self.load_spaces_btn):
            widget.setEnabled(not busy)
        for bar in (self.import_progress, self.export_progress):
            bar.setVisible(busy)
            bar.setRange(0, 0)
        if busy:
            self.import_btn.setEnabled(False)
            self.export_btn.setEnabled(False)
            self.import_back.hide()
        else:
            self._refresh_import()
            self._refresh_export()

    def refresh_theme(self) -> None:
        """Redraw what isn't styled by the stylesheet after the colour scheme changes."""
        icons.refresh()
        self._paint_token_eye()
        self._refresh_import()
        self._refresh_export()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._save_settings()
        if self.worker and self.worker.isRunning():
            self.worker.wait(5000)
        self.lookups.stop()
        super().closeEvent(event)


def parse_page_id_safe(text: str) -> str:
    try:
        return parse_page_id(text)
    except ValueError:
        return ""


def _export_action(n: int, pdf: bool) -> str:
    """The export button's text for n pages to save."""
    if not n:
        return "Export"
    return f"Save {_count(n, 'PDF')}" if pdf else f"Export {_count(n, 'page')}"


def _export_summary(send: list[PageRow], skipped: list[PageRow], folder: str, pdf: bool) -> str:
    n = len(send)
    if not n:
        return "Nothing to export: every file is already there." if skipped else ""
    where = _tilde(folder) if folder else "…"
    what = (send[0].title or send[0].text) if n == 1 else _count(n, "page")
    return f"Save {what} as PDF to {where}" if pdf else f"Export {what} as Markdown to {where}"


def _export_notes(
    has_rows: bool, n: int, skipped: list[PageRow], left_out: list[PageRow], folder: str
) -> list[str]:
    """What the export footer says about the pages beyond what's sent."""
    notes = []
    if skipped and n:
        names = _join([r.title for r in skipped])
        notes.append(f"{names} {'is' if len(skipped) == 1 else 'are'} skipped (already there).")
    elif skipped:
        notes.append("Tick Replace files already there to save them again.")
    if left_out:
        notes.append(f"{_count(len(left_out), 'link')} left out.")
    if not has_rows:
        notes.append("Add the pages to export.")
    elif n and not folder:
        notes.append("Choose a folder to save them in.")
    return notes


def _import_action(pending: int, failed: list, creates: list, updates: list) -> str:
    """The import button's text for the files still to send."""
    if failed and len(failed) == pending:
        return f"Retry {_count(len(failed), 'page')}…"
    if creates and updates:
        return f"Create {len(creates)}, update {len(updates)}…"
    if updates:
        return f"Update {_count(len(updates), 'page')}…"
    return f"Create {_count(len(creates), 'page')}…"


def _show_sent(row: FileRow, result: ImportResult, warning: str) -> None:
    """Show on a file's row that it was sent, and how."""
    images = f" with {_count(result.attachments, 'image')}" if result.attachments else ""
    done = f"Updated to v{result.version}" if result.updated else "Created"
    row.set_status("check", "success", done, "success", warning)
    row.file_label.setText(f"{row.path.name} · sent{images}")
    row.open_btn.setVisible(True)
    row.fix_btn.hide()


def _title_clash(result: ImportResult) -> bool:
    """Whether Confluence refused a new page because its title is taken."""
    text = result.error.lower()
    return not result.updated and result.status == 400 and "title" in text and "exist" in text


def _without_heading(body: str, title: str) -> str:
    """The body without a leading # heading that repeats the title (the
    preview shows the title itself, as Confluence does)."""
    match = re.match(r"\s*#[ \t]+(.+?)[ \t#]*(?:\r?\n|$)", body)
    if match and match.group(1).strip() == title.strip():
        return body[match.end() :]
    return body


def _md_escape(text: str) -> str:
    return re.sub(r"([\\`*_\[\]#<>])", r"\\\1", text)


def _count(n: int, noun: str) -> str:
    return f"1 {noun}" if n == 1 else f"{n} {noun}s"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    if len(items) <= 3:
        return ", ".join(items[:-1]) + " and " + items[-1]
    return f"{items[0]}, {items[1]} and {len(items) - 2} more"


def _tilde(folder: str) -> str:
    home = str(Path.home())
    return "~" + folder[len(home) :] if folder.startswith(home) else folder


def _keychain() -> str:
    if sys.platform == "darwin":
        return "Keychain"
    if sys.platform.startswith("win"):
        return "Windows Credential Manager"
    return "the system keyring"


def _letter_paper() -> bool:
    from PySide6.QtGui import QPageSize

    from .pdf import default_page_size

    return default_page_size() == QPageSize.PageSizeId.Letter


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("confluio")
    theme.apply(app)
    window = MainWindow()

    def scheme_changed() -> None:
        theme.apply(app)
        window.refresh_theme()

    app.styleHints().colorSchemeChanged.connect(scheme_changed)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
