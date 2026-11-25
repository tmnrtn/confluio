import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole run. Tests must delete their widgets
    (deleteLater + processEvents) so none outlive it: Qt objects torn down
    after the app at interpreter exit crash the process (seen as a Bus error
    on CI after every test had passed)."""
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app
    app.processEvents()
