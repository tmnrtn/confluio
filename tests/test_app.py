def test_main_window_loads_markdown(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from confluio.app import MainWindow

    doc = tmp_path / "guide.md"
    doc.write_text("# Setup guide\n\n```py\nprint(1)\n```\n\n![x](missing.png)\n")
    window = MainWindow()
    try:
        assert window.tabs.count() == 1
        window.open_markdown(doc)
        assert window.title.text() == "Setup guide"
        storage = window.storage.toPlainText()
        assert "<h1>" not in storage
        assert '<ac:parameter ac:name="language">python</ac:parameter>' in storage
        assert "Image not found" in window.log.toPlainText()

        # a title that no longer matches keeps the heading in the body
        window.title.setText("Other")
        window._refresh_storage()
        assert "<h1>Setup guide</h1>" in window.storage.toPlainText()

        window.space.addItem("ENG  Engineering", "ENG")
        window.space.setCurrentIndex(0)
        assert window._space_key() == "ENG"
        window.space.setEditText("OPS")
        assert window._space_key() == "OPS"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
