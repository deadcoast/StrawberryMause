"""Closing and replacing real Qt documents preserve user decisions and journals."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event as StopEvent

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from maus.application.controller import DesktopController, empty_session
from maus.application.playback import PlaybackOptions
from maus.application.recording_journal import read_recovery
from maus.application.storage import load_session, save_session
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid
from maus.platforms.base import Display
from maus.ui.app import DesktopApplication

DISPLAY = Display('owned-test', 'Controlled native boundary', ScreenSpec(100, 100))


class HeldRecording:
    def __init__(self) -> None:
        self.started = StopEvent()
        self.released = 0
        self.pressed = StopEvent()
        self.owned_buttons: set[str] = set()

    def displays(self) -> tuple[Display, ...]:
        return (DISPLAY,)

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        emit(RawMouseEvent(20, 40, 'left', 'move', (), int(time.monotonic() * 1000)))
        self.started.set()
        stop.wait(3)

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        if event.action.type == 'click':
            self.owned_buttons.add(event.action.button)
            self.pressed.set()
        elif event.action.type == 'release':
            self.owned_buttons.discard(event.action.button)

    def release_all(self) -> None:
        self.released += 1
        self.owned_buttons.clear()

    def stop_requested(self) -> bool:
        return False


@pytest.fixture(scope='module')
def qapp() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 3
    while not condition() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    assert condition()


@pytest.mark.parametrize(
    'decision', ['cancel', 'discard', 'save', 'picker_cancel', 'save_failure']
)
def test_new_session_honors_unsaved_decision(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    controller = DesktopController(None, (), tmp_path / 'recovery')
    desktop = DesktopApplication(controller)
    controller.insert()
    original = controller.editor.session
    choices = QMessageBox.StandardButton
    choice = {'cancel': choices.Cancel, 'discard': choices.Discard}.get(
        decision, choices.Save
    )
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **kw: choice)
    destination = tmp_path / 'retained.maus'
    monkeypatch.setattr(
        QFileDialog,
        'getSaveFileName',
        lambda *a, **kw: ('' if decision == 'picker_cancel' else str(destination), ''),
    )
    if decision == 'save_failure':

        def fail(path: Path) -> None:
            raise OSError('Controlled unavailable destination')

        monkeypatch.setattr(controller, 'save', fail)
    desktop.new()
    if decision in ('cancel', 'picker_cancel', 'save_failure'):
        assert controller.editor.session is original
        assert controller.editor.dirty
        assert not destination.exists()
    else:
        assert not controller.editor.session.events
        assert not controller.editor.dirty
    if decision == 'save':
        assert load_session(destination).events == original.events
    if decision == 'save_failure':
        assert 'unavailable destination' in desktop.window.error_label.text()
    controller.editor.mark_saved()
    desktop.window.close()


@pytest.mark.parametrize('discard', [False, True])
def test_close_recording_waits_for_journal_then_honors_cancel(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    discard: bool,
) -> None:
    backend = HeldRecording()
    controller = DesktopController(backend, (DISPLAY,), tmp_path)
    desktop = DesktopApplication(controller)
    prompts: list[int] = []

    def choose(*args: object, **kwargs: object) -> QMessageBox.StandardButton:
        prompts.append(len(controller.editor.session.events))
        assert not controller.busy
        return (
            QMessageBox.StandardButton.Discard
            if discard
            else QMessageBox.StandardButton.Cancel
        )

    monkeypatch.setattr(QMessageBox, 'question', choose)
    desktop.window.show()
    controller.record()
    assert backend.started.wait(1)
    desktop.window.close()
    until(lambda: bool(prompts))
    assert prompts == [1]
    assert controller.shutdown()
    assert desktop.window.isVisible() is (not discard)
    journal = next(tmp_path.glob('*.maus-journal'))
    assert len(read_recovery(journal).session.events) == 1
    assert controller.editor.dirty
    controller.editor.mark_saved()
    desktop.window.close()


def test_close_paused_playback_joins_worker_and_releases_owned_input(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    backend = HeldRecording()
    controller = DesktopController(backend, (DISPLAY,), tmp_path)
    desktop = DesktopApplication(controller)
    for identifier, timestamp, kind in [('down', 0, 'click'), ('up', 1000, 'release')]:
        controller.edit(
            controller.editor.insert,
            Event(identifier, timestamp, Grid(0.5, 0.5), Action(kind, 'left', ())),
        )
    controller.editor.mark_saved()
    desktop.window.show()
    controller.play(PlaybackOptions(loop=True))
    until(backend.pressed.is_set)
    controller.play()
    assert controller.state == 'paused'
    assert backend.owned_buttons == {'left'}
    desktop.window.close()
    until(lambda: not desktop.window.isVisible())
    assert not controller.busy
    assert controller._worker is None or not controller._worker.is_alive()
    assert backend.released >= 1
    assert not backend.owned_buttons
    assert controller.shutdown()


def test_playback_range_belongs_to_document_not_saved_path(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    session = empty_session()
    session = replace(session, header=replace(session.header, duration=2000))
    first, second = tmp_path / 'first.maus', tmp_path / 'second.maus'
    save_session(first, session)
    save_session(second, session)
    controller = DesktopController(None, (), tmp_path / 'recovery')
    desktop = DesktopApplication(controller)
    controller.open(first)
    desktop._range = (100, 1500)
    controller.insert()
    assert desktop._range == (100, 1500)
    assert desktop.save()
    assert desktop._range == (100, 1500)
    controller.open(second)
    assert desktop._range is None
    desktop.window.close()


def test_save_retains_synchronous_journal_cleanup_warning(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = DesktopController(None, (), tmp_path)
    desktop = DesktopApplication(controller)
    journal = tmp_path / 'retained.maus-journal'
    journal.write_bytes(b'recovery observations')
    controller._journal = journal
    controller.insert()
    controller.path = tmp_path / 'saved.maus'
    original_unlink = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if path == journal:
            raise PermissionError('Controlled locked recovery journal')
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'unlink', unlink)
    desktop.window.show_error('Previous failure')
    assert desktop.save()
    assert load_session(controller.path).events == controller.editor.session.events
    assert not controller.editor.dirty
    assert journal.exists()
    assert 'Saved, but recovery file remains' in desktop.window.error_label.text()
    assert 'locked recovery journal' in desktop.window.error_label.text()
    desktop.window.close()
