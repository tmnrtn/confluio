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
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import __version__, credentials
from .client import ConfluenceClient, ConfluenceError, normalise_site, parse_page_id
from .convert import MARKDOWN_SUFFIXES, page_title, to_storage
from .importer import ImportResult, check_titles, import_files, link_targets, read_markdown

TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens"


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
        self.resize(950, 820)
        self.setAcceptDrops(True)
        self.settings = QSettings("confluio", "confluio")
        self.worker: Worker | None = None
        self.files: list[Path] = []  # in table order
        self.texts: dict[Path, str] = {}
        self.created: dict[Path, str] = {}  # page URL by file, once created

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addWidget(self._connection_box())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._import_tab(), "Import Markdown")

        self.log = QTextBrowser(openExternalLinks=True)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.tabs)
        splitter.addWidget(self.log)
        splitter.setSizes([640, 120])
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

    FILE, TITLE, RESULT = range(3)

    def _import_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["File", "Page title", "Result"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.TITLE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.RESULT, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.setToolTip(
            "One page per file, created in this order. Double-click a title to edit it;\n"
            "double-click a created page's link to open it."
        )
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemDoubleClicked.connect(self._open_result)
        self.table.currentCellChanged.connect(lambda row, *_: self._show_preview(row))
        layout.addWidget(self.table)

        file_buttons = QHBoxLayout()
        add = QPushButton("Add files…")
        add.clicked.connect(self.choose_markdown)
        remove = QPushButton("Remove")
        remove.clicked.connect(self.remove_selected)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.clear_files)
        file_buttons.addWidget(add)
        file_buttons.addWidget(remove)
        file_buttons.addWidget(clear)
        file_buttons.addStretch()
        file_buttons.addWidget(QLabel("or drop Markdown files on the window"))
        layout.addLayout(file_buttons)

        form = QFormLayout()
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
            "The new pages go under this one. Leave blank for the top of the space."
        )
        self.import_btn = QPushButton()
        self.import_btn.clicked.connect(self.run_import)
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
        self._update_import_button()
        return tab

    def choose_markdown(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import Markdown", "", "Markdown (*.md *.markdown *.mdown *.mkd);;All files (*)"
        )
        self.add_markdown([Path(p) for p in paths])

    def add_markdown(self, paths: list[Path]) -> None:
        """Add files to the list (skipping ones already there), suggesting a
        title for each, and preview the first one added. Link warnings are
        logged now; a link to a file added later is converted anyway."""
        known = {p.resolve() for p in self.files}
        first_new = None
        self.table.blockSignals(True)  # itemChanged would treat each fill as an edit
        for path in sorted(paths, key=lambda p: p.name.lower()):
            if path.resolve() in known:
                continue
            try:
                text = read_markdown(path)
            except (OSError, UnicodeDecodeError) as e:
                self._log(f"Couldn't read {path}: {e}")
                continue
            known.add(path.resolve())
            self.files.append(path)
            self.texts[path] = text
            row = self.table.rowCount()
            self.table.insertRow(row)
            name = QTableWidgetItem(path.name)
            name.setToolTip(str(path))
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            result = QTableWidgetItem("")
            result.setFlags(result.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, self.FILE, name)
            self.table.setItem(row, self.TITLE, QTableWidgetItem(page_title(text, path.stem)))
            self.table.setItem(row, self.RESULT, result)
            first_new = row if first_new is None else first_new
        self.table.blockSignals(False)
        self.table.resizeColumnToContents(self.FILE)
        self._update_import_button()
        if first_new is not None:
            self._log(f"{len(self.files)} files to import")
            self.table.setCurrentCell(first_new, self.TITLE)
            self._show_preview(first_new)
            for row in range(first_new, len(self.files)):
                for warning in self._converted(row).warnings:
                    self._log(f"Warning ({self.files[row].name}): {warning}")

    def remove_selected(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            path = self.files.pop(row)
            self.texts.pop(path, None)
            self.created.pop(path, None)
            self.table.removeRow(row)
        self._update_import_button()
        self._show_preview(self.table.currentRow())

    def clear_files(self) -> None:
        self.files.clear()
        self.texts.clear()
        self.created.clear()
        self.table.setRowCount(0)
        self._update_import_button()
        self._show_preview(-1)

    def _titles(self) -> list[tuple[Path, str]]:
        return [(p, self.table.item(i, self.TITLE).text()) for i, p in enumerate(self.files)]

    def _converted(self, row: int):
        path = self.files[row]
        title = self.table.item(row, self.TITLE).text()
        return to_storage(self.texts[path], path.parent, title, link_targets(self._titles()))

    def _show_preview(self, row: int) -> None:
        if not 0 <= row < len(self.files):
            self.preview.clear()
            self.storage.clear()
            return
        path = self.files[row]
        self.preview.setSearchPaths([str(path.parent)])  # so relative images show
        self.preview.setMarkdown(self.texts[path])
        self.storage.setPlainText(self._converted(row).storage)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == self.TITLE and item.row() == self.table.currentRow():
            self._show_preview(item.row())

    def _open_result(self, item: QTableWidgetItem) -> None:
        url = self.created.get(self.files[item.row()])
        if item.column() == self.RESULT and url:
            QDesktopServices.openUrl(QUrl(url))

    def _pending(self) -> list[tuple[Path, str]]:
        """Files not yet created: a re-run after fixing a failure skips the rest."""
        return [(p, t) for p, t in self._titles() if p not in self.created]

    def _update_import_button(self) -> None:
        n = len(self._pending())
        self.import_btn.setText("Create page" if n <= 1 else f"Create {n} pages")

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
        files = self._pending()
        if not files:
            message = "Every page in the list has been created." if self.files else ""
            QMessageBox.warning(self, "confluio", message or "Add some Markdown files first.")
            return
        space_key = self._space_key()
        if not space_key:
            QMessageBox.warning(self, "confluio", "Enter the space.")
            return
        try:
            check_titles(files)
            parse_page_id(self.parent_page.text())
        except ValueError as e:
            QMessageBox.warning(self, "confluio", str(e))
            return
        client = self._client()
        if not client:
            return
        what = f"the page '{files[0][1].strip()}'" if len(files) == 1 else f"{len(files)} pages"
        answer = QMessageBox.question(
            self, "confluio", f"Create {what} in space {space_key} on {client.base}?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        parent, pages = self.parent_page.text(), link_targets(self._titles())
        self._log(f"Creating {what} in {space_key}")
        self._run(
            lambda progress: import_files(client, files, space_key, parent, progress, pages),
            self._show_import_results,
        )

    def _show_import_results(self, results: list[ImportResult]) -> None:
        rows = {p: i for i, p in enumerate(self.files)}
        for result in results:
            for warning in result.warnings:
                self._log(f"Warning ({result.path.name}): {warning}")
            row = rows.get(result.path)
            if result.error:
                self._log(f"{result.path.name}: {result.error}")
                text = f"failed: {result.error}"
            else:
                self.created[result.path] = result.url
                images = f" with {result.attachments} images" if result.attachments else ""
                self._log_link(f"Created '{result.title}'{images}: ", result.url)
                text = result.url
            if row is not None:
                item = self.table.item(row, self.RESULT)
                item.setText(text)
                item.setToolTip(text)
        created = sum(1 for r in results if not r.error)
        if len(results) > 1:
            self._log(f"Created {created} of {len(results)} pages")
        self._update_import_button()

    # --- plumbing ---------------------------------------------------------

    def dragEnterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._dropped_markdown(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.add_markdown(self._dropped_markdown(event))

    @staticmethod
    def _dropped_markdown(event) -> list[Path]:
        return [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile() and url.toLocalFile().lower().endswith(MARKDOWN_SUFFIXES)
        ]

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
