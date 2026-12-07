"""Qt merge and metadata controls commit reviewed edits through the real controller."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog

from maus.application.controller import DesktopController
from maus.application.storage import save_session
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.app import DesktopApplication
from maus.ui.merge import MergeDialog
from maus.ui.session_details import SessionDetailsDialog


@pytest.fixture(scope='module')
def qapp() -> QApplication:
    current = QApplication.instance()
    return current if isinstance(current, QApplication) else QApplication([])


def session(prefix: str, start: int, end: int) -> MausDataMap:
    return MausDataMap(
        Header('1.0', 'today', 100, (100, 100)),
        (
            Event(prefix + '1', start, Grid(0.2, 0.3), Action('click', 'left', ())),
            Event(prefix + '2', end, Grid(0.4, 0.5), Action('release', 'left', ())),
        ),
        Metadata(('spaces, commas ',), 'Original notes', 'Original author'),
    )


def test_merge_alignment_policy_commit_is_one_undoable_change(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, incoming = session('base', 10, 90), session('new', 0, 30)
    source = tmp_path / 'incoming.maus'
    save_session(source, incoming)
    controller = DesktopController(None, (), tmp_path / 'recovery')
    controller.editor.load(base)
    controller.select(('base1',))
    desktop = DesktopApplication(controller)
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(source), ''))

    def review() -> None:
        dialog = qapp.activeModalWidget()
        assert isinstance(dialog, MergeDialog)
        assert dialog.target_anchor.text() == '10'
        dialog.alignment.setCurrentIndex(2)
        dialog.policy.setCurrentIndex(2)
        dialog.accept()

    QTimer.singleShot(0, review)
    desktop.merge()
    assert len(controller.editor.session.events) == 2
    assert controller.editor.session.events[0].id == 'new1'
    assert controller.editor.session.events[0].time == 11  # collision +1 ms is explicit
    assert 'prefer-latest' in controller.editor.session.metadata.description
    assert source.read_bytes()
    controller.edit(controller.editor.undo)
    assert controller.editor.session == base and not controller.editor.can_undo
    desktop.window.close()


def test_invalid_anchor_disables_merge_without_mutating_sources(
    qapp: QApplication,
) -> None:
    base, incoming = session('base', 10, 90), session('new', 0, 30)
    dialog = MergeDialog(None, base, incoming, 10)
    dialog.alignment.setCurrentIndex(2)
    dialog.source_anchor.setText('50')
    dialog.target_anchor.setText('0')
    dialog.accept()
    assert dialog.proposal is None
    assert 'negative' in dialog.review.toPlainText().lower()
    assert dialog.result() == 0
    dialog.source_anchor.setText('not an integer')
    dialog.accept()
    assert dialog.proposal is None
    dialog.close()


def test_metadata_dialog_reaches_document_and_undo_preserves_exact_original(
    qapp: QApplication, tmp_path: Path
) -> None:
    controller = DesktopController(None, (), tmp_path)
    original = session('base', 10, 90)
    controller.editor.load(original)
    desktop = DesktopApplication(controller)

    def review() -> None:
        dialog = qapp.activeModalWidget()
        assert isinstance(dialog, SessionDetailsDialog)
        dialog.tag_entry.setText('new, exact tag')
        dialog.add_tag()
        dialog.description_edit.setPlainText('Updated\nnotes')
        dialog.accept()

    QTimer.singleShot(0, review)
    desktop.metadata()
    metadata = controller.editor.session.metadata
    assert metadata.tags == ('spaces, commas ', 'new, exact tag')
    assert metadata.description == 'Updated\nnotes'
    assert metadata.author == 'Original author'
    controller.edit(controller.editor.undo)
    assert controller.editor.session == original
    desktop.window.close()
