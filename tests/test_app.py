import pytest


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    """A main window with its settings in tmp_path and no keychain."""
    from PySide6.QtCore import QSettings

    # QSettings(organization, application) uses the native format, so move both
    for kind in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        QSettings.setPath(kind, QSettings.Scope.UserScope, str(tmp_path))
    from confluio import credentials
    from confluio.app import MainWindow

    monkeypatch.setattr(credentials, "forget_token", lambda *a: None)
    monkeypatch.setattr(credentials, "save_token", lambda *a: True)
    window = MainWindow()
    yield window
    window.close()
    window.deleteLater()
    qapp.processEvents()


def connect_offline(window, monkeypatch, run=None):
    """Fill in a connection, and run jobs at once on this thread."""
    window.site.setText("acme.atlassian.net")
    window.email.setText("me@example.com")
    window.token.setText("secret")

    def run_now(job, on_success, on_failure=None, quiet=False):
        from confluio.client import ConfluenceError

        try:  # as Worker does
            value = job(lambda done, total: None)
        except (ConfluenceError, ValueError) as e:
            if on_failure is not None:
                on_failure(str(e))
            return
        on_success(value)

    monkeypatch.setattr(window, "_run", run or run_now)


def test_starts_on_the_connection_form_without_a_token(window):
    from confluio.app import CONNECT

    assert window.stack.currentIndex() == CONNECT
    assert window.footers.isHidden()
    assert window.chip.site.text() == "Not connected"
    window.sign_in()
    assert "Enter the site, email and token first" in window.connect_status.text()


def test_main_window_imports_several_files(window, tmp_path, monkeypatch):
    from confluio.importer import ImportResult

    guide = tmp_path / "guide.md"
    guide.write_text("# Setup guide\n\n```py\nprint(1)\n```\n\n![x](missing.png) [faq](faq.md)\n")
    faq = tmp_path / "faq.md"
    faq.write_text("Questions\n")
    assert not window.dropzone.isHidden()
    window.add_markdown([guide, faq, guide])  # a repeat is skipped
    assert window.dropzone.isHidden()
    assert [p.name for p in window.files] == ["faq.md", "guide.md"]  # sorted by name
    assert [t for _, t in window._titles()] == ["faq", "Setup guide"]
    assert window.import_btn.text() == "Create 2 pages…"
    assert window.nav_import.count_label.text() == "2"
    assert "Image not found" in window.log.toPlainText()
    assert "Image not found" in window.rows[guide].message.text()  # and on its row
    assert window.rows[faq].badge.text() == "New page"

    window._select(guide)
    assert not window.rows[guide].details.isHidden()
    assert window.rows[faq].details.isHidden()
    storage = window.storage.toPlainText()
    assert "<h1>" not in storage
    assert '<ac:parameter ac:name="language">python</ac:parameter>' in storage
    assert 'ri:content-title="faq"' in storage
    preview = window.preview.toPlainText()
    assert preview.startswith("Setup guide")
    assert preview.count("Setup guide") == 1

    # editing a title updates the preview: the heading stays, links follow
    window.rows[faq].set_title("FAQ")
    window.rows[guide].set_title("Other")
    storage = window.storage.toPlainText()
    assert "<h1>Setup guide</h1>" in storage
    assert 'ri:content-title="FAQ"' in storage
    assert window.preview.toPlainText().startswith("Other")
    assert window.rows[guide].title_label.text() == "Other"

    # nothing is sent without a space, and the footer says why
    connect_offline(window, monkeypatch)
    window.run_import()
    assert not window.confirming
    assert window.import_detail.text() == "Choose the space for the new pages."
    window.space.setEditText("ENG")
    assert window.import_summary.text() == "Create 2 pages in ENG"

    # the first press asks, in the footer; Back (or Escape) cancels
    window.run_import()
    assert window.confirming
    assert window.import_summary.text() == "Send 2 pages to acme.atlassian.net?"
    assert window.import_detail.text() == "FAQ and Other are created in ENG."
    assert window.import_btn.text() == "Send 2 pages"
    window._cancel_confirm()
    assert not window.confirming
    assert window.import_btn.text() == "Create 2 pages…"

    # after a run, only the failed file is left to create
    clash = "400 A page with this title already exists"
    window._show_import_results(
        [
            ImportResult(faq, "FAQ", page_id="1", url="https://x/1"),
            ImportResult(guide, "Other", error=clash, status=400),
        ]
    )
    assert window.rows[faq].badge.text() == "Created"
    assert window.rows[guide].badge.text() == "Not sent"
    assert window.rows[guide].message.text() == "A page with this title already exists"
    assert not window.rows[guide].fix_btn.isHidden()  # offer to update that page instead
    assert window.current == guide  # the failure is selected
    assert window._pending() == [(guide, "Other")]
    assert window.import_btn.text() == "Retry 1 page…"
    assert window.import_summary.text() == "1 of 2 pages sent."
    assert window.nav_import.count_label.text() == "1"

    window.clear_sent()
    assert window.files == [guide]

    window.space.addItem("ENG · Engineering", "ENG")
    window.space.setCurrentIndex(window.space.count() - 1)
    assert window._space_key() == "ENG"
    window.space.setEditText("OPS")
    assert window._space_key() == "OPS"

    window.remove_selected()
    assert window.files == []
    assert not window.dropzone.isHidden()
    assert window.import_btn.text() == "Create pages"
    assert not window.import_btn.isEnabled()


def test_exported_files_are_ready_to_update(window, tmp_path):
    from confluio.exporter import ExportResult
    from confluio.importer import ImportResult

    url = "https://acme.atlassian.net/wiki/spaces/ENG/pages/42/Plan"
    plan = tmp_path / "Plan.md"
    plan.write_text(
        f"---\ntitle: Plan\nconfluence_page_id: 42\nconfluence_version: 7\n"
        f"confluence_url: {url}\n---\nx\n"
    )
    new = tmp_path / "new.md"
    new.write_text("# New\n")
    window._show_export_results(
        [ExportResult("42", "Plan", plan, raw=2), ExportResult("9", error="404 Not found")]
    )
    log = window.log.toPlainText()
    assert "Exported 'Plan' (2 parts kept as Confluence markup)" in log
    assert "9: 404 Not found" in log
    assert window.files == [plan]
    row = window.rows[plan]
    assert row.is_existing()
    assert row.target() == url
    assert row.badge.text() == "Updates v7"
    assert window.import_btn.text() == "Update 1 page…"
    assert window.import_summary.text() == "Update Plan"
    assert window.dest_card.isHidden()  # nothing new to place

    # updating the page it was exported from offers to overwrite edits made since
    window._show_target_status(row)
    assert "after version 7" in row.overwrite_label.text()
    assert not row.overwrite()
    row.overwrite_radio.setChecked(True)
    assert row.overwrite()

    window.add_markdown([new])
    assert window.import_btn.text() == "Create 1, update 1…"
    assert not window.dest_card.isHidden()
    assert window.dest_title.text() == "Where the new page goes"
    assert window.files == [plan, new]
    window.rows[new].set_target("123")
    assert window.import_btn.text() == "Update 2 pages…"
    window.rows[new].set_target("not a page")
    assert window._import_check() == "Not a page id or page URL: not a page"
    window.rows[new].set_target("123")

    plan.write_text("---\ntitle: Plan\n---\nedited on disk\n")
    window._select(plan)
    assert "edited on disk" in window.storage.toPlainText()

    window._show_import_results(
        [ImportResult(plan, "Plan", page_id="42", url=url, updated=True, version=8)]
    )
    assert "Updated 'Plan' to version 8" in window.log.toPlainText()
    assert window.rows[plan].badge.text() == "Updated to v8"
    assert window.import_btn.text() == "Update 1 page…"  # new.md, into page 123
    window.rows[new].set_target("")
    assert window.import_btn.text() == "Create 1 page…"

    # a sent file edited again is ready to send again
    plan.write_text("---\ntitle: Plan\n---\nedited again\n")
    window._select(plan)
    assert plan not in window.created
    assert window.rows[plan].badge.text() == "Updates a page"

    # exporting again replaces the row, ready to send again
    window._show_export_results([ExportResult("42", "Plan", plan)])
    assert window.files == [new, plan]
    assert window._pending() == [(new, "New"), (plan, "Plan")]

    # a PDF is only logged: there's nothing to send back
    window.pdf_choice.radio.setChecked(True)
    assert window._export_pdf()
    assert not window.export_to_import.isEnabled()
    pdf = tmp_path / "Plan.pdf"
    window._show_export_results([ExportResult("42", "Plan", pdf, images=1)])
    assert "Exported 'Plan' (1 image)" in window.log.toPlainText()
    assert window.files == [new, plan]
    window._save_settings()
    assert window.settings.value("export_format") == "pdf"


def test_each_file_chooses_whether_to_overwrite(window, tmp_path, monkeypatch):
    from confluio import app
    from confluio.importer import ImportResult

    def exported(name, page_id):
        path = tmp_path / f"{name}.md"
        path.write_text(
            f"---\ntitle: {name}\nconfluence_page_id: {page_id}\nconfluence_version: 3\n---\nx\n"
        )
        return path

    keep, overwrite = exported("Keep", "1"), exported("Overwrite", "2")
    window.add_markdown([keep, overwrite])
    window.rows[overwrite].set_overwrite_version("3")
    window.rows[overwrite].overwrite_radio.setChecked(True)
    window.rows[keep].set_overwrite_version("3")

    sent = {}

    def import_files(client, files, space, parent, progress, pages, targets, allowed):
        sent.update(files=files, targets=targets, overwrite=allowed)
        return [
            ImportResult(path, title, page_id=targets[path], url="u", updated=True, version=4)
            for path, title in files
        ]

    monkeypatch.setattr(app, "import_files", import_files)
    connect_offline(window, monkeypatch)
    window.run_import()  # asks
    assert window.import_detail.text() == "Keep and Overwrite get a new version."
    window.run_import()  # sends
    assert sent["overwrite"] == {overwrite}
    assert sent["targets"] == {keep: "1", overwrite: "2"}
    assert window._pending() == []
    assert window.import_summary.text() == "All 2 pages sent."


def test_export_checks_the_pages_before_sending(window, tmp_path, monkeypatch):
    from confluio import app
    from confluio.exporter import ExportResult

    link = "https://acme.atlassian.net/wiki/spaces/ENG/pages/42/Plan"
    window.add_export_pages([link, "nonsense", "42"])  # 42 is the same page again
    assert [r.text for r in window.export_rows] == [link, "nonsense"]
    assert "Not a page link or id" in window.export_rows[1].meta.text()
    assert window.export_btn.text() == "Export 1 page"
    assert "1 link left out." in window.export_detail.text()
    assert "Choose a folder to save them in." in window.export_detail.text()

    window.pdf_choice.radio.setChecked(True)
    assert window.export_btn.text() == "Save 1 PDF"
    window.md_choice.radio.setChecked(True)

    # a page whose file is already in the folder is skipped, unless replacing
    window.export_folder.setText(str(tmp_path))
    window.export_rows[0].show_page("Plan", "ENG · version 7")
    (tmp_path / "Plan.md").write_text("mine\n")
    window._refresh_export()
    assert window.export_rows[0].badge.text() == "File already there"
    assert not window.export_btn.isEnabled()
    window.export_replace.setChecked(True)
    assert window.export_btn.text() == "Export 1 page"
    assert window.export_summary.text().startswith("Export Plan as Markdown to ")

    asked = {}

    def export_pages(client, pages, folder, replace, progress, pdf):
        asked.update(pages=pages, replace=replace, pdf=pdf)
        return [ExportResult(link, "Plan", tmp_path / "Plan.md")]

    monkeypatch.setattr(app, "export_pages", export_pages)
    connect_offline(window, monkeypatch)
    window.export_to_import.setChecked(False)
    window.run_export()
    assert asked == {"pages": [link], "replace": True, "pdf": False}
    assert window.export_rows[0].badge.text() == "Saved"
    assert window.files == []  # not added to Import, as asked
    assert window.export_btn.text() == "Export"
    assert not window.export_btn.isEnabled()

    window.clear_export_pages()
    assert window.export_rows == []
    assert not window.pages_empty.isHidden()


def test_activity_counts_problems_while_hidden(window):
    assert window.activity.isHidden()
    window._log("All fine")
    window._log("Something isn't right", "warn")
    window._log("Something failed", "error")
    assert window.activity_btn.count_label.text() == "2"
    assert window.activity_btn.count_label.property("tone") == "danger"
    window.activity_btn.setChecked(True)
    assert not window.activity.isHidden()
    assert window.activity_btn.count_label.isHidden()
    text = window.log.toPlainText()
    assert "Something isn't right" in text
    assert "&#x27;" not in text  # escaped only once


def test_signing_in_shows_who_and_loads_the_spaces(window, monkeypatch):
    from confluio import app
    from confluio.client import ConfluenceError

    spaces = [{"id": "1", "key": "OPS", "name": "Operations"}, {"id": "2", "key": "ENG"}]
    monkeypatch.setattr(app.ConfluenceClient, "myself", lambda self: {"displayName": "Tom"})
    monkeypatch.setattr(app.ConfluenceClient, "spaces", lambda self: iter(spaces))
    connect_offline(window, monkeypatch)
    window.space.setEditText("ENG")
    window.sign_in()
    assert window.connection == "connected"
    assert (window.chip.site.text(), window.chip.who.text()) == ("acme.atlassian.net", "Tom")
    assert window.stack.currentIndex() == app.IMPORT
    assert [window.space.itemText(i) for i in range(2)] == ["ENG · ", "OPS · Operations"]
    assert window._space_key() == "ENG"  # kept

    def refuse(self):
        raise ConfluenceError("Authentication failed: check the email and API token", 401)

    monkeypatch.setattr(app.ConfluenceClient, "myself", refuse)
    window.sign_in()
    assert window.connection == "failed"
    assert window.stack.currentIndex() == app.CONNECT
    assert window.connect_status.text().startswith("Authentication failed")


def test_a_title_clash_can_update_that_page_instead(window, tmp_path, monkeypatch):
    from confluio import app
    from confluio.importer import ImportResult

    path = tmp_path / "plan.md"
    path.write_text("# Plan\n")
    window.add_markdown([path])
    window.space.setEditText("ENG")
    window._show_import_results(
        [ImportResult(path, "Plan", error="400 Title already exists", status=400)]
    )
    row = window.rows[path]
    assert not row.fix_btn.isHidden()
    monkeypatch.setattr(app.ConfluenceClient, "space_by_key", lambda self, key: {"id": "7"})
    monkeypatch.setattr(
        app.ConfluenceClient, "page_by_title", lambda self, space, title: {"id": "5"}
    )
    monkeypatch.setattr(app.ConfluenceClient, "page_url", lambda self, page: "https://p/5")
    connect_offline(window, monkeypatch)
    row.fix_btn.click()
    assert row.is_existing()
    assert row.target() == "https://p/5"
    assert row.badge.text() == "Updates a page"
    assert window.import_btn.text() == "Update 1 page…"
