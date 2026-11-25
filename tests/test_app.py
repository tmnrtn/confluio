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
        assert window.tabs.count() == 1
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
