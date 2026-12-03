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
from .exporter import ExportResult, export_pages
from .importer import (
    ImportResult,
    check_targets,
    check_titles,
    exported_page,
    import_files,
    link_targets,
    read_markdown,
)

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
        self.created: dict[Path, str] = {}  # page URL by file, once created or updated

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addWidget(self._connection_box())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._import_tab(), "Import Markdown")
        self.tabs.addTab(self._export_tab(), "Export pages")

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
        self.export_folder.setText(self.settings.value("export_folder", ""))
        index = self.export_format.findData(self.settings.value("export_format", "markdown"))
        self.export_format.setCurrentIndex(max(index, 0))
        remember = self.settings.value("remember", False, type=bool)
        self.remember.setChecked(remember)
        if remember and self.site.text() and self.email.text():
            self.token.setText(credentials.load_token(self._site(), self.email.text().strip()))

    def _save_settings(self) -> None:
        self.settings.setValue("site", self.site.text().strip())
        self.settings.setValue("email", self.email.text().strip())
        self.settings.setValue("space", self._space_key())
        self.settings.setValue("parent", self.parent_page.text().strip())
        self.settings.setValue("export_folder", self.export_folder.text().strip())
        self.settings.setValue("export_format", self.export_format.currentData())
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

    FILE, TITLE, PAGE, RESULT = range(4)

    def _import_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["File", "Page title", "Update page", "Result"])
        self.table.horizontalHeaderItem(self.PAGE).setToolTip(
            "Blank: create a new page. A page URL or id: replace that page's content.\n"
            "Filled in for files exported from Confluence."
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.TITLE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.PAGE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.RESULT, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.setToolTip(
            "One page per file, sent in this order. Double-click a title to edit it;\n"
            "double-click Update page to paste the URL of a page the file should replace;\n"
            "double-click a sent page's link to open it."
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
        self.overwrite = QCheckBox("Overwrite changes made in Confluence since a file was exported")
        self.overwrite.setToolTip(
            "Off: a page edited in Confluence after you exported it is left alone,\n"
            "so those edits aren't lost. Export it again and redo yours instead."
        )
        self.import_btn = QPushButton()
        self.import_btn.clicked.connect(self.run_import)
        form.addRow("Space", space_row)
        form.addRow("Parent page", self.parent_page)
        form.addRow(self.overwrite)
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
            self.table.setItem(row, self.PAGE, QTableWidgetItem(exported_page(text)))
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

    def _targets(self) -> dict[Path, str]:
        """The page each file replaces, if any (a URL or id)."""
        targets = {
            p: self.table.item(i, self.PAGE).text().strip() for i, p in enumerate(self.files)
        }
        return {p: t for p, t in targets.items() if t}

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
        try:  # the file may have been edited since it was added
            self.texts[path] = read_markdown(path)
        except (OSError, UnicodeDecodeError):
            pass
        self.preview.setSearchPaths([str(path.parent)])  # so relative images show
        self.preview.setMarkdown(self.texts[path])
        self.storage.setPlainText(self._converted(row).storage)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == self.TITLE and item.row() == self.table.currentRow():
            self._show_preview(item.row())
        if item.column() == self.PAGE:
            self._update_import_button()

    def _open_result(self, item: QTableWidgetItem) -> None:
        url = self.created.get(self.files[item.row()])
        if item.column() == self.RESULT and url:
            QDesktopServices.openUrl(QUrl(url))

    def _pending(self) -> list[tuple[Path, str]]:
        """Files not yet created: a re-run after fixing a failure skips the rest."""
        return [(p, t) for p, t in self._titles() if p not in self.created]

    def _update_import_button(self) -> None:
        pending, targets = self._pending(), self._targets()
        updates = sum(1 for p, _ in pending if p in targets)
        creates = len(pending) - updates
        if not updates:
            self.import_btn.setText("Create page" if creates <= 1 else f"Create {creates} pages")
        elif not creates:
            self.import_btn.setText("Update page" if updates == 1 else f"Update {updates} pages")
        else:
            self.import_btn.setText(f"Create {_pages(creates)}, update {_pages(updates)}")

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
        targets = self._targets()
        try:
            check_titles(files)
            updates = check_targets(files, targets)
            parse_page_id(self.parent_page.text())
        except ValueError as e:
            QMessageBox.warning(self, "confluio", str(e))
            return
        creates = [title.strip() for path, title in files if path not in updates]
        space_key = self._space_key()
        if creates and not space_key:
            QMessageBox.warning(self, "confluio", "Enter the space for the new pages.")
            return
        client = self._client()
        if not client:
            return
        actions = []
        if creates:
            what = f"the page '{creates[0]}'" if len(creates) == 1 else _pages(len(creates))
            actions.append(f"create {what} in space {space_key}")
        if updates:
            titles = [title.strip() for path, title in files if path in updates]
            what = f"the page '{titles[0]}'" if len(titles) == 1 else _pages(len(titles))
            actions.append(f"replace the content of {what}")
        summary = " and ".join(actions)
        answer = QMessageBox.question(
            self, "confluio", f"{summary[0].upper()}{summary[1:]} on {client.base}?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        parent, pages = self.parent_page.text(), link_targets(self._titles())
        overwrite = self.overwrite.isChecked()
        self._log(f"Going to {summary}")
        self._run(
            lambda progress: import_files(
                client, files, space_key, parent, progress, pages, targets, overwrite
            ),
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
                done = (
                    f"Updated '{result.title}' to version {result.version}"
                    if (result.updated)
                    else f"Created '{result.title}'"
                )
                self._log_link(f"{done}{images}: ", result.url)
                text = result.url
            if row is not None:
                item = self.table.item(row, self.RESULT)
                item.setText(text)
                item.setToolTip(text)
        sent = sum(1 for r in results if not r.error)
        if len(results) > 1:
            self._log(f"Sent {sent} of {len(results)} pages")
        self._update_import_button()

    # --- export -----------------------------------------------------------

    def _export_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "Save pages as <b>Markdown</b>, to edit them (by hand or with an AI assistant) and "
            "send them back from <b>Import Markdown</b>, where each file updates the page it "
            "came from. What Markdown can't express is kept as <code>{=confluence}</code> "
            "markup; leave it as it is. Or as <b>PDF</b>, to read, print or share."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.export_pages = QPlainTextEdit()
        self.export_pages.setPlaceholderText("Page URLs or ids, one per line")
        self.export_pages.setMaximumHeight(120)
        form.addRow("Pages", self.export_pages)
        self.export_folder = QLineEdit(placeholderText="Folder to save the files in")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.choose_export_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.export_folder)
        folder_row.addWidget(browse)
        form.addRow("Folder", folder_row)
        self.export_format = QComboBox()
        self.export_format.addItem("Markdown, to edit and send back", "markdown")
        self.export_format.addItem("PDF, to read, print or share", "pdf")
        self.export_format.currentIndexChanged.connect(self._on_export_format)
        form.addRow("Save as", self.export_format)
        self.export_replace = QCheckBox("Replace files already in the folder")
        self.export_replace.setToolTip(
            "Off: a page whose file is already there is skipped, so edits you haven't\n"
            "sent back yet aren't lost."
        )
        self.export_to_import = QCheckBox("Add the files to Import Markdown, ready to send back")
        self.export_to_import.setChecked(True)
        form.addRow(self.export_replace)
        form.addRow(self.export_to_import)
        self.export_btn = QPushButton("Export")
        self.export_btn.clicked.connect(self.run_export)
        form.addRow(self.export_btn)
        layout.addLayout(form)
        layout.addStretch()
        return tab

    def _export_pdf(self) -> bool:
        return self.export_format.currentData() == "pdf"

    def _on_export_format(self) -> None:
        self.export_to_import.setEnabled(not self._export_pdf())

    def choose_export_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Export to", self.export_folder.text())
        if folder:
            self.export_folder.setText(folder)

    def run_export(self) -> None:
        pages = [line.strip() for line in self.export_pages.toPlainText().splitlines()]
        pages = [p for p in pages if p]
        folder = self.export_folder.text().strip()
        if not pages:
            QMessageBox.warning(self, "confluio", "Enter the URL of a page to export.")
            return
        if not folder:
            QMessageBox.warning(self, "confluio", "Choose the folder to export to.")
            return
        try:
            for page in pages:
                parse_page_id(page)
        except ValueError as e:
            QMessageBox.warning(self, "confluio", str(e))
            return
        client = self._client()
        if not client:
            return
        replace, pdf = self.export_replace.isChecked(), self._export_pdf()
        self._log(f"Exporting {_pages(len(pages))} as {'PDF' if pdf else 'Markdown'} to {folder}")
        self._run(
            lambda progress: export_pages(client, pages, Path(folder), replace, progress, pdf),
            self._show_export_results,
        )

    def _show_export_results(self, results: list[ExportResult]) -> None:
        saved = []
        for result in results:
            name = f"'{result.title}'" if result.title else result.page
            if result.error:
                self._log(f"{name}: {result.error}")
                continue
            for warning in result.warnings:
                self._log(f"Warning ({result.path.name}): {warning}")
            details = [f"{result.images} images"] if result.images else []
            if result.raw:
                details.append(f"{result.raw} parts kept as Confluence markup")
            extra = f" ({', '.join(details)})" if details else ""
            self._log_link(
                f"Exported {name}{extra}: ", QUrl.fromLocalFile(str(result.path)).toString()
            )
            saved.append(result.path)
        if len(results) > 1:
            self._log(f"Exported {len(saved)} of {len(results)} pages")
        markdown = [p for p in saved if p.suffix == ".md"]
        if markdown and self.export_to_import.isChecked():
            for path in markdown:  # a fresh export replaces the file's old row
                if path in self.files:
                    row = self.files.index(path)
                    self.files.pop(row)
                    self.created.pop(path, None)
                    self.table.removeRow(row)
            self.add_markdown(markdown)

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
        for button in (self.test_btn, self.load_spaces_btn, self.import_btn, self.export_btn):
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


def _pages(n: int) -> str:
    return "1 page" if n == 1 else f"{n} pages"


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("confluio")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
