"""confluio desktop window."""

from __future__ import annotations

import html
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import __version__, credentials
from .client import ConfluenceClient, ConfluenceError, normalise_site, parse_page_id
from .convert import page_title, to_storage
from .importer import ImportResult, import_markdown, read_markdown

TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens"
MARKDOWN_SUFFIXES = (".md", ".markdown", ".mdown", ".mkd")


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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"confluio {__version__}")
        self.resize(900, 750)
        self.setAcceptDrops(True)
        self.settings = QSettings("confluio", "confluio")
        self.worker: Worker | None = None
        self.md_path: Path | None = None
        self.md_text = ""

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addWidget(self._connection_box())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._import_tab(), "Import Markdown")

        self.log = QTextBrowser(openExternalLinks=True)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.tabs)
        splitter.addWidget(self.log)
        splitter.setSizes([560, 120])
        layout.addWidget(splitter)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        self.setCentralWidget(central)

        self._load_settings()

    # --- connection -------------------------------------------------------

    def _connection_box(self) -> QGroupBox:
        box = QGroupBox("Confluence Cloud connection")
        form = QFormLayout(box)
        self.site = QLineEdit(placeholderText="your-company.atlassian.net")
        self.email = QLineEdit(placeholderText="you@example.com")
        self.token = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        token_row = QHBoxLayout()
        token_row.addWidget(self.token)
        get_token = QPushButton("Create a token…")
        get_token.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(TOKEN_URL)))
        token_row.addWidget(get_token)
        self.remember = QCheckBox("Remember token in the system keychain")
        self.test_btn = QPushButton("Test connection")
        self.test_btn.clicked.connect(self.test_connection)
        actions = QHBoxLayout()
        actions.addWidget(self.remember)
        actions.addStretch()
        actions.addWidget(self.test_btn)
        form.addRow("Site", self.site)
        form.addRow("Email", self.email)
        form.addRow("API token", token_row)
        form.addRow(actions)
        return box

    def _load_settings(self) -> None:
        self.site.setText(self.settings.value("site", ""))
        self.email.setText(self.settings.value("email", ""))
        self.space.setEditText(self.settings.value("space", ""))
        self.parent_page.setText(self.settings.value("parent", ""))
        remember = self.settings.value("remember", False, type=bool)
        self.remember.setChecked(remember)
        if remember and self.site.text() and self.email.text():
            self.token.setText(credentials.load_token(self._site(), self.email.text().strip()))

    def _save_settings(self) -> None:
        self.settings.setValue("site", self.site.text().strip())
        self.settings.setValue("email", self.email.text().strip())
        self.settings.setValue("space", self._space_key())
        self.settings.setValue("parent", self.parent_page.text().strip())
        self.settings.setValue("remember", self.remember.isChecked())
        site, email = self._site(), self.email.text().strip()
        if site and email:
            if self.remember.isChecked() and self.token.text():
                if not credentials.save_token(site, email, self.token.text()):
                    self._log("Couldn't save the token: no system keychain available")
            elif not self.remember.isChecked():
                credentials.forget_token(site, email)

    def _site(self) -> str:
        try:
            return normalise_site(self.site.text())
        except ValueError:
            return ""

    def _client(self) -> ConfluenceClient | None:
        site, email, token = self.site.text(), self.email.text().strip(), self.token.text()
        if not (site.strip() and email and token):
            QMessageBox.warning(self, "confluio", "Enter the site, email and API token first.")
            return None
        self._save_settings()
        return ConfluenceClient(site, email, token)

    def test_connection(self) -> None:
        client = self._client()
        if client:
            self._run(
                lambda _: client.myself(),
                lambda me: self._log(f"Connected to {client.base} as {me.get('displayName')}"),
            )

    # --- import -----------------------------------------------------------

    def _import_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        file_row = QHBoxLayout()
        self.md_path_edit = QLineEdit(
            readOnly=True, placeholderText="A Markdown file (or drop one on the window)"
        )
        browse = QPushButton("Open file…")
        browse.clicked.connect(self.choose_markdown)
        file_row.addWidget(self.md_path_edit)
        file_row.addWidget(browse)
        layout.addLayout(file_row)

        form = QFormLayout()
        self.title = QLineEdit()
        self.title.setToolTip(
            "Suggested from the file: front matter title, else a leading # heading,\n"
            "else the file name. A leading heading that matches is left out of the body."
        )
        self.title.textEdited.connect(self._refresh_storage)
        self.space = QComboBox(editable=True)
        self.space.setMinimumWidth(320)
        self.space.lineEdit().setPlaceholderText("Space key, e.g. ENG")
        self.load_spaces_btn = QPushButton("Load spaces")
        self.load_spaces_btn.setToolTip("List the spaces you can see on this site")
        self.load_spaces_btn.clicked.connect(self.load_spaces)
        space_row = QHBoxLayout()
        space_row.addWidget(self.space)
        space_row.addWidget(self.load_spaces_btn)
        space_row.addStretch()
        self.parent_page = QLineEdit(placeholderText="optional: a page URL or id")
        self.parent_page.setToolTip(
            "The new page goes under this one. Leave blank for the top of the space."
        )
        self.import_btn = QPushButton("Create page")
        self.import_btn.clicked.connect(self.run_import)
        form.addRow("Title", self.title)
        form.addRow("Space", space_row)
        form.addRow("Parent page", self.parent_page)
        form.addRow(self.import_btn)
        layout.addLayout(form)

        self.preview_tabs = QTabWidget()
        self.preview = QTextBrowser(openExternalLinks=True)
        self.storage = QPlainTextEdit(readOnly=True)
        self.storage.setToolTip("What gets sent to Confluence")
        self.preview_tabs.addTab(self.preview, "Preview")
        self.preview_tabs.addTab(self.storage, "Storage format")
        layout.addWidget(self.preview_tabs)
        return tab

    def choose_markdown(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Markdown", "", "Markdown (*.md *.markdown *.mdown *.mkd);;All files (*)"
        )
        if path:
            self.open_markdown(Path(path))

    def open_markdown(self, path: Path) -> None:
        try:
            text = read_markdown(path)
        except (OSError, UnicodeDecodeError) as e:
            QMessageBox.critical(self, "confluio", f"Couldn't read {path}:\n{e}")
            return
        self.md_path, self.md_text = path, text
        self.md_path_edit.setText(str(path))
        self.title.setText(page_title(text, path.stem))
        self.preview.setSearchPaths([str(path.parent)])  # so relative images show
        self.preview.setMarkdown(text)
        converted = self._refresh_storage()
        self._log(f"Loaded {path.name}")
        for warning in converted.warnings:
            self._log(f"Warning: {warning}")

    def _refresh_storage(self):
        if not self.md_path:
            return None
        converted = to_storage(self.md_text, self.md_path.parent, self.title.text())
        self.storage.setPlainText(converted.storage)
        return converted

    def _space_key(self) -> str:
        text = self.space.currentText().strip()
        index = self.space.findText(text)
        if index >= 0 and self.space.itemData(index):
            return self.space.itemData(index)
        return text.split()[0] if text else ""

    def load_spaces(self) -> None:
        client = self._client()
        if not client:
            return

        def loaded(spaces: list[dict]) -> None:
            current = self._space_key()
            self.space.clear()
            for s in sorted(spaces, key=lambda s: (s.get("name") or "").lower()):
                self.space.addItem(f"{s['key']}  {s.get('name', '')}", s["key"])
            index = self.space.findData(current)
            if index >= 0:
                self.space.setCurrentIndex(index)
            else:
                self.space.setEditText(current)
            self._log(f"Found {len(spaces)} spaces")

        self._run(lambda _: list(client.spaces()), loaded)

    def run_import(self) -> None:
        if not self.md_path:
            QMessageBox.warning(self, "confluio", "Open a Markdown file first.")
            return
        title, space_key = self.title.text().strip(), self._space_key()
        if not title or not space_key:
            QMessageBox.warning(self, "confluio", "Enter the page title and the space.")
            return
        try:
            parse_page_id(self.parent_page.text())
        except ValueError as e:
            QMessageBox.warning(self, "confluio", str(e))
            return
        client = self._client()
        if not client:
            return
        answer = QMessageBox.question(
            self, "confluio", f"Create the page '{title}' in space {space_key} on {client.base}?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        path, parent = self.md_path, self.parent_page.text()
        self._log(f"Creating '{title}' in {space_key}")
        self._run(
            lambda progress: import_markdown(client, path, space_key, title, parent, progress),
            self._show_import_result,
        )

    def _show_import_result(self, result: ImportResult) -> None:
        for warning in result.warnings:
            self._log(f"Warning: {warning}")
        images = f" with {result.attachments} images" if result.attachments else ""
        self._log_link(f"Created '{result.title}'{images}: ", result.url)

    # --- plumbing ---------------------------------------------------------

    def dragEnterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._dropped_markdown(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 (Qt override)
        path = self._dropped_markdown(event)
        if path:
            self.open_markdown(path)

    @staticmethod
    def _dropped_markdown(event) -> Path | None:
        for url in event.mimeData().urls():
            if url.isLocalFile() and url.toLocalFile().lower().endswith(MARKDOWN_SUFFIXES):
                return Path(url.toLocalFile())
        return None

    def _run(self, job, on_success) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.wait()
        self._set_busy(True)
        worker = self.worker = Worker(job, self)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(on_success)
        worker.failed.connect(lambda msg: self._log(f"Error: {msg}"))
        # only the latest job's end clears the busy state
        worker.finished.connect(lambda: self._set_busy(False) if self.worker is worker else None)
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total <= 0:
            self.progress.setRange(0, 0)  # unknown total: busy indicator
            return
        self.progress.setRange(0, max(total, done))
        self.progress.setValue(done)

    def _set_busy(self, busy: bool) -> None:
        for button in (self.test_btn, self.load_spaces_btn, self.import_btn):
            button.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.progress.setRange(0, 0)

    def _log(self, message: str) -> None:
        self.log.append(html.escape(message))

    def _log_link(self, message: str, url: str) -> None:
        link = html.escape(url, quote=True)
        self.log.append(f'{html.escape(message)}<a href="{link}">{html.escape(url)}</a>')

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._save_settings()
        if self.worker and self.worker.isRunning():
            self.worker.wait(5000)
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("confluio")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
