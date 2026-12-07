"""Real Qt signals and document lifecycle with native effects at a test boundary."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event as StopEvent

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from maus.application.controller import DesktopController
from maus.application.extensions import HookOperation, PluginManifest
from maus.application.playback import PlaybackOptions
from maus.application.recording_journal import read_recovery
from maus.application.storage import load_session
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Event, Grid
from maus.platforms.base import Display, NativeError
from maus.ui.app import DesktopApplication

DISPLAY = Display(
    'mechanical', 'Mechanical native boundary', ScreenSpec(100, 100), primary=True
)


class NativeBoundary:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[Event] = []
        self.released = 0

    def displays(self) -> tuple[Display, ...]:
        return (DISPLAY,)

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        now = int(time.monotonic() * 1000)
        emit(RawMouseEvent(20, 40, 'left', 'click', (), now))
        time.sleep(0.002)
        if self.fail:
            raise NativeError('controlled capture failure')
        emit(RawMouseEvent(30, 50, 'left', 'release', (), int(time.monotonic() * 1000)))

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        self.sent.append(event)

    def release_all(self) -> None:
        self.released += 1

    def stop_requested(self) -> bool:
        return False


@pytest.fixture(scope='module')
def qapp() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def settle(app: QApplication, controller: DesktopController) -> None:
    until = time.monotonic() + 3
    while controller.busy and time.monotonic() < until:
        app.processEvents()
        time.sleep(0.002)
    app.processEvents()
    assert not controller.busy


def test_record_edit_save_reopen_play_and_cleanup(
    qapp: QApplication, tmp_path: Path
) -> None:
    backend = NativeBoundary()
    controller = DesktopController(backend, (DISPLAY,), tmp_path / 'recovery')
    desktop = DesktopApplication(controller)
    desktop.window.show()
    desktop.window.record_button.click()
    settle(qapp, controller)
    assert len(controller.editor.session.events) == 2
    assert controller.editor.dirty
    assert desktop.window.session_label.text().startswith('2 events')
    journal = next((tmp_path / 'recovery').glob('*.maus-journal'))
    assert read_recovery(journal).session == controller.editor.session
    event = controller.editor.session.events[0]
    controller.select([event.id])
    desktop.window.x_spin.setValue(0.75)
    desktop.window.apply_button.click()
    assert controller.editor.session.events[0].grid == Grid(0.75, 0.4)
    controller.edit(controller.editor.undo)
    assert controller.editor.session.events[0].grid == Grid(0.2, 0.4)
    controller.edit(controller.editor.redo)
    saved = tmp_path / 'roundtrip.maus'
    controller.save(saved)
    assert load_session(saved).header.checksum is not None
    assert not journal.exists() and not controller.editor.dirty
    controller.new()
    controller.open(saved)
    desktop.window.play_button.click()
    settle(qapp, controller)
    assert [e.action.type for e in backend.sent] == ['click', 'release']
    assert backend.sent[0].grid.x == 0.75
    assert backend.released >= 1
    assert controller.shutdown()
    desktop.window.close()


def test_failed_capture_preserves_document_and_recoverable_observations(
    qapp: QApplication, tmp_path: Path
) -> None:
    controller = DesktopController(NativeBoundary(fail=True), (DISPLAY,), tmp_path)
    original = controller.editor.session
    errors: list[str] = []
    controller.errorOccurred.connect(errors.append)
    controller.record()
    settle(qapp, controller)
    assert controller.editor.session is original
    assert errors and 'controlled capture failure' in errors[0]
    journal = next(tmp_path.glob('*.maus-journal'))
    issues = controller.recover(journal)
    assert len(controller.editor.session.events) == 1
    assert issues and controller.editor.dirty and controller.path is None
    controller.shutdown()


def test_paused_playback_rejects_edits_and_stop_completes(
    qapp: QApplication, tmp_path: Path
) -> None:
    controller = DesktopController(NativeBoundary(), (DISPLAY,), tmp_path)
    controller.record()
    settle(qapp, controller)
    controller.play(PlaybackOptions(speed=0.01, loop=True))
    controller.play()
    assert controller.state == 'paused'
    with pytest.raises(ValueError, match='Stop'):
        controller.insert()
    controller.stop()
    settle(qapp, controller)
    assert controller.shutdown()


def test_edit_of_checksummed_session_invalidates_only_changed_events(
    qapp: QApplication, tmp_path: Path
) -> None:
    controller = DesktopController(NativeBoundary(), (DISPLAY,), tmp_path)
    controller.record()
    settle(qapp, controller)
    saved = tmp_path / 'checked.maus'
    controller.save(saved)
    controller.open(saved)
    digest = controller.editor.session.header.checksum
    assert digest
    event = controller.editor.session.events[0]
    controller.edit(controller.editor.update, event.id, grid=Grid(0.8, 0.8))
    assert controller.editor.session.header.checksum is None
    controller.edit(controller.editor.undo)
    assert controller.editor.session.header.checksum == digest
    controller.shutdown()


def test_save_cannot_overwrite_or_unlink_recovery_source(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = DesktopController(NativeBoundary(), (DISPLAY,), tmp_path)
    controller.record()
    settle(qapp, controller)
    journal = next(tmp_path.glob('*.maus-journal'))
    original = journal.read_bytes()
    with pytest.raises(ValueError, match='separate'):
        controller.save(journal)
    alias = tmp_path / 'alias.maus'
    os.link(journal, alias)
    with pytest.raises(ValueError, match='separate'):
        controller.save(alias)
    assert journal.read_bytes() == alias.read_bytes() == original
    assert controller.editor.dirty
    controller.shutdown()


def test_repaired_original_in_recovery_directory_survives_save(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = DesktopController(None, (), tmp_path)
    original = tmp_path / 'damaged.maus'
    original.write_bytes(b'original damaged bytes')
    controller.adopt_recovery(controller.editor.session, original)
    controller.save(tmp_path / 'repaired.maus')
    assert original.read_bytes() == b'original damaged bytes'


def test_overlay_checkbox_matches_input_mode_after_playback(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    desktop = DesktopApplication(DesktopController(None, (), tmp_path))
    desktop.window.overlay_edit_check.setChecked(True)
    assert desktop.overlay._editing
    desktop._state('playing', 'Playing')
    desktop._state('idle', 'Finished')
    assert not desktop.window.overlay_edit_check.isChecked()
    assert not desktop.overlay._editing
    desktop.window.close()


def test_enabled_json_plugin_export_reaches_json_flow(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = DesktopController(None, (), tmp_path)
    controller.plugins.register(
        PluginManifest(
            'JSON export',
            '1.0.0',
            ('0.1.0',),
            ('1.0',),
            0,
            ('export',),
            (HookOperation('export', 'export_format', 'json'),),
        )
    )
    desktop = DesktopApplication(controller)
    formats: list[str] = []
    monkeypatch.setattr(desktop.extensions, 'export', formats.append)
    desktop.extensions.plugin_export()
    assert formats == ['json']
    controller.plugins.enable('JSON export', False)
    desktop.extensions.plugin_export()
    assert formats == ['json']
    desktop.window.close()


def test_real_video_worker_exports_without_native_backend(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    from maus.application.video import VideoOptions

    controller = DesktopController(None, (), tmp_path)
    desktop = DesktopApplication(controller)
    target = tmp_path / 'empty.mp4'
    controller.export_video(target, VideoOptions(320, 180, 10))
    assert desktop.window.stop_button.isEnabled()
    assert not desktop.window.play_button.isEnabled()
    settle(qapp, controller)
    assert b'ftyp' in target.read_bytes()[:32]
    assert not controller.editor.dirty
    desktop.window.close()
