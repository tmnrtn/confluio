def test_main_window_imports_several_files(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from confluio.app import MainWindow
    from confluio.importer import ImportResult

    guide = tmp_path / "guide.md"
    guide.write_text("# Setup guide\n\n```py\nprint(1)\n```\n\n![x](missing.png) [faq](faq.md)\n")
    faq = tmp_path / "faq.md"
    faq.write_text("Questions\n")
    window = MainWindow()
    try:
        assert window.tabs.count() == 2
        window.add_markdown([guide, faq, guide])  # a repeat is skipped
        assert [p.name for p in window.files] == ["faq.md", "guide.md"]  # sorted by name
        assert [t for _, t in window._titles()] == ["faq", "Setup guide"]
        assert window.import_btn.text() == "Create 2 pages"
        assert "Image not found" in window.log.toPlainText()

        window.table.setCurrentCell(1, window.TITLE)
        storage = window.storage.toPlainText()
        assert "<h1>" not in storage
        assert '<ac:parameter ac:name="language">python</ac:parameter>' in storage
        assert 'ri:content-title="faq"' in storage

        # editing a title updates the preview: the heading stays, links follow
        window.table.item(0, window.TITLE).setText("FAQ")
        window.table.item(1, window.TITLE).setText("Other")
        storage = window.storage.toPlainText()
        assert "<h1>Setup guide</h1>" in storage
        assert 'ri:content-title="FAQ"' in storage

        # after a run, only the failed file is left to create
        window._show_import_results(
            [
                ImportResult(faq, "FAQ", page_id="1", url="https://x/1"),
                ImportResult(guide, "Other", error="400 exists"),
            ]
        )
        assert window.table.item(0, window.RESULT).text() == "https://x/1"
        assert window.table.item(1, window.RESULT).text() == "failed: 400 exists"
        assert window._pending() == [(guide, "Other")]
        assert window.import_btn.text() == "Create page"

        window.table.selectRow(0)
        window.remove_selected()
        assert window.files == [guide]

        window.space.addItem("ENG  Engineering", "ENG")
        window.space.setCurrentIndex(0)
        assert window._space_key() == "ENG"
        window.space.setEditText("OPS")
        assert window._space_key() == "OPS"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_exported_files_are_ready_to_update(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from confluio.app import MainWindow
    from confluio.exporter import ExportResult
    from confluio.importer import ImportResult

    url = "https://acme.atlassian.net/wiki/spaces/ENG/pages/42/Plan"
    plan = tmp_path / "Plan.md"
    plan.write_text(f"---\ntitle: Plan\nconfluence_page_id: 42\nconfluence_url: {url}\n---\nx\n")
    new = tmp_path / "new.md"
    new.write_text("# New\n")
    window = MainWindow()
    try:
        window._show_export_results(
            [ExportResult("42", "Plan", plan, raw=2), ExportResult("9", error="404 Not found")]
        )
        log = window.log.toPlainText()
        assert "Exported 'Plan' (2 parts kept as Confluence markup)" in log
        assert "9: 404 Not found" in log
        assert window.files == [plan]
        assert window.table.item(0, window.PAGE).text() == url
        assert window.import_btn.text() == "Update page"

        window.add_markdown([new])
        assert window.import_btn.text() == "Create 1 page, update 1 page"
        assert window.files == [plan, new]
        window.table.item(1, window.PAGE).setText("123")
        assert window.import_btn.text() == "Update 2 pages"

        plan.write_text("---\ntitle: Plan\n---\nedited on disk\n")
        window.table.setCurrentCell(0, window.TITLE)
        assert "edited on disk" in window.storage.toPlainText()

        window._show_import_results(
            [ImportResult(plan, "Plan", page_id="42", url=url, updated=True, version=8)]
        )
        assert "Updated 'Plan' to version 8" in window.log.toPlainText()
        assert window.import_btn.text() == "Update page"  # new.md, into page 123
        window.table.item(1, window.PAGE).setText("")
        assert window.import_btn.text() == "Create page"

        # exporting again replaces the row, ready to send again
        window._show_export_results([ExportResult("42", "Plan", plan)])
        assert window.files == [new, plan]
        assert window._pending() == [(new, "New"), (plan, "Plan")]

        # a PDF is only logged: there's nothing to send back
        window.export_format.setCurrentIndex(window.export_format.findData("pdf"))
        assert window._export_pdf()
        assert not window.export_to_import.isEnabled()
        pdf = tmp_path / "Plan.pdf"
        window._show_export_results([ExportResult("42", "Plan", pdf, images=1)])
        assert "Exported 'Plan' (1 images)" in window.log.toPlainText()
        assert window.files == [new, plan]
        window._save_settings()
        assert window.settings.value("export_format") == "pdf"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
