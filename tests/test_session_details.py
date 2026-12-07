from __future__ import annotations

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from maus.domain.session import Metadata
from maus.ui.session_details import SessionDetailsDialog


@pytest.fixture(scope='module', autouse=True)
def app() -> QApplication:
    application = QApplication.instance() or QApplication([])
    assert isinstance(application, QApplication)
    return application


def test_metadata_editor_preserves_exact_tags_and_author() -> None:
    metadata = Metadata(('a,b', ' padded ', 'line\nbreak'), 'before', 'author')
    dialog = SessionDetailsDialog(None, metadata)
    assert dialog.result_metadata() == metadata
    dialog.description_edit.setPlainText('after')
    dialog.tag_entry.setText('new tag')
    dialog.add_tag()
    dialog.tags_list.setCurrentRow(0)
    dialog.remove_selected_tags()
    assert dialog.result_metadata() == Metadata(
        (' padded ', 'line\nbreak', 'new tag'), 'after', 'author'
    )
    assert metadata.description == 'before'
    dialog.close()


def test_cancelled_dialog_never_changes_source_metadata() -> None:
    metadata = Metadata(('before',), 'description', 'author')
    dialog = SessionDetailsDialog(None, metadata)
    dialog.tags_list.item(0).setText('edited')
    dialog.reject()
    assert metadata.tags == ('before',)
    assert dialog.result() == 0


def test_enter_adds_tag_without_accepting_entire_dialog(app: QApplication) -> None:
    dialog = SessionDetailsDialog(None, Metadata((), '', 'author'))
    dialog.show()
    dialog.tag_entry.setFocus()
    QTest.keyClicks(dialog.tag_entry, 'new tag')
    QTest.keyClick(dialog.tag_entry, Qt.Key.Key_Return)
    app.processEvents()
    assert dialog.isVisible()
    assert dialog.result_metadata().tags == ('new tag',)
    dialog.reject()
