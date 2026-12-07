"""Controller operation ownership using QtCore and inert worker boundaries."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication

from maus.application.controller import DesktopController, empty_session
from maus.application.video import VideoOptions
from maus.cli import DryRunBackend
from maus.domain.geometry import ScreenSpec
from maus.platforms.base import Display


@pytest.fixture
def controller(tmp_path: Path) -> DesktopController:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    result = DesktopController(
        DryRunBackend(),
        (Display('test', 'Inert boundary', ScreenSpec(100, 100)),),
        tmp_path,
    )
    result.insert()
    return result


@pytest.mark.parametrize('operation', ['record', 'play', 'video'])
@pytest.mark.parametrize('failure_at', ['construction', 'start'])
def test_start_failure_clears_worker_and_controls_before_idle_notification(
    controller: DesktopController,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    failure_at: str,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError('worker unavailable')

    if failure_at == 'construction':
        monkeypatch.setattr('maus.application.controller.threading.Thread', fail)
    else:
        monkeypatch.setattr(threading.Thread, 'start', fail)
    observed: list[tuple[object, object, object]] = []
    controller.stateChanged.connect(
        lambda state, _: (
            observed.append(
                (controller._worker, controller._control, controller._record_control)
            )
            if state == 'idle'
            else None
        )
    )
    action: Callable[[], None] = {
        'record': controller.record,
        'play': controller.play,
        'video': lambda: controller.export_video(tmp_path / 'test.mp4', VideoOptions()),
    }[operation]
    original = controller.editor.session
    with pytest.raises(RuntimeError, match='worker unavailable'):
        action()
    assert not controller.busy
    assert observed == [(None, None, None)]
    assert controller.shutdown(timeout=0)
    assert controller.editor.session is original


def test_completion_waits_for_worker_exit_and_publishes_before_enabling_commands(
    controller: DesktopController,
    tmp_path: Path,
) -> None:
    finish = threading.Event()
    worker = threading.Thread(target=lambda: finish.wait(2))
    worker.start()
    controller._worker = worker
    original = controller.editor.session
    result = empty_session()
    seen: list[str] = []
    controller.sessionChanged.connect(lambda _: seen.append('document'))
    controller.positionChanged.connect(lambda _: seen.append('position'))
    controller.stateChanged.connect(lambda state, _: seen.append(state))
    controller._state('recording', 'Inert worker')
    try:
        controller._recordDone.emit((result, tmp_path / 'journal', False, result))
        assert controller.busy
        assert controller.editor.session is original
        finish.set()
        worker.join(1)
        deadline = time.monotonic() + 1
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert not controller.busy
        assert controller.editor.session is result
        assert seen == ['recording', 'document', 'position', 'idle']
        assert controller._worker is None
    finally:
        finish.set()
        worker.join(1)


def test_failure_notifies_before_a_new_operation_can_start(
    controller: DesktopController,
) -> None:
    observations: list[str] = []
    controller.sessionChanged.connect(lambda _: observations.append('document'))
    controller.errorOccurred.connect(lambda _: observations.append('error'))
    controller.stateChanged.connect(lambda state, _: observations.append(state))
    controller._state('exporting', 'Inert worker')
    controller._workerFailed.emit('expected failure')
    assert observations == ['exporting', 'document', 'error', 'idle']


@pytest.mark.parametrize('failure', [RuntimeError, KeyboardInterrupt])
def test_start_exception_retains_running_worker_and_rejects_late_success(
    controller: DesktopController,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: type[BaseException],
) -> None:
    entered, release = threading.Event(), threading.Event()
    original_start = threading.Thread.start
    workers: list[threading.Thread] = []
    errors: list[str] = []
    original = controller.editor.session
    controller.errorOccurred.connect(errors.append)
    work_ran: list[bool] = []

    def work() -> None:
        work_ran.append(True)
        result = empty_session()
        controller._recordDone.emit((result, tmp_path / 'old-journal', False, result))

    def interrupted_start(worker: threading.Thread) -> None:
        original_run = worker.run

        def delayed_body() -> None:
            entered.set()
            release.wait(2)
            original_run()

        worker.run = delayed_body
        original_start(worker)
        workers.append(worker)
        assert entered.wait(1)
        raise failure('startup acknowledgement failed')

    controller._state('recording', 'Inert startup')
    monkeypatch.setattr(threading.Thread, 'start', interrupted_start)
    try:
        with pytest.raises(failure, match='startup acknowledgement failed'):
            controller._start_worker(work, 'inert-startup')
        assert controller._worker is workers[0]
        assert controller.busy and controller._stop.is_set()
        assert not controller.shutdown(0)
        assert errors == []
        release.set()
        workers[0].join(1)
        deadline = time.monotonic() + 1
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert not controller.busy and controller._worker is None
        assert controller.editor.session is original
        assert work_ran == []
        assert len(errors) == 1 and 'startup acknowledgement failed' in errors[0]
    finally:
        release.set()
        for worker in workers:
            worker.join(1)


def test_old_production_terminal_cannot_mutate_a_later_operation(
    controller: DesktopController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import maus.application.controller as module

    entered, release, release_next = (threading.Event() for _ in range(3))
    workers: list[threading.Thread] = []
    original = controller.editor.session
    next_workers: list[threading.Thread] = []
    batches: list[object] = []
    controller.captureBatch.connect(batches.append)

    def recorded(*args: object, **kwargs: object) -> tuple[object, bool]:
        result = empty_session()
        started = kwargs['on_started']
        assert callable(started)
        started(result)
        entered.set()
        release.wait(2)
        state, progress = kwargs['on_state'], kwargs['on_progress']
        assert callable(state) and callable(progress)
        state(module.RecordingState('recording', 0, ()))
        progress(())
        return result, False

    def next_work() -> None:
        release_next.wait(2)
        controller._videoDone.emit(None)

    def on_idle(state: str, _: str) -> None:
        if state == 'idle' and not next_workers:
            controller._state('exporting', 'Later inert operation')
            controller._start_worker(next_work, 'later-operation')
            assert controller._worker is not None
            next_workers.append(controller._worker)
            workers.append(controller._worker)

    monkeypatch.setattr(module, 'record_session', recorded)
    controller.stateChanged.connect(on_idle)
    try:
        controller.record()
        assert entered.wait(1)
        assert controller._worker is not None
        workers.append(controller._worker)
        release.set()
        workers[0].join(1)
        # Finalize a failure before delivery of the queued production
        # recording result, then start another operation from the idle observer.
        controller._pending_completion = lambda: controller._failed('Prior failure')
        controller._finish_pending()
        assert len(next_workers) == 1
        QCoreApplication.processEvents()
        assert controller._worker is next_workers[0] and controller.busy
        assert controller.state == 'exporting' and batches == []
        release_next.set()
        next_workers[0].join(1)
        deadline = time.monotonic() + 1
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        QCoreApplication.processEvents()
        assert not controller.busy
        assert controller.editor.session is original
        assert controller.path is None and controller._journal is None
    finally:
        controller.stateChanged.disconnect(on_idle)
        release.set()
        release_next.set()
        for worker in workers:
            worker.join(1)


def test_unacknowledged_bootstrap_cannot_run_application_work_after_failure(
    controller: DesktopController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    workers: list[threading.Thread] = []
    ran: list[bool] = []
    original_start = threading.Thread.start
    original_alive = threading.Thread.is_alive

    def interrupted_start(worker: threading.Thread) -> None:
        original_run = worker.run

        def delayed_body() -> None:
            release.wait(2)
            original_run()

        worker.run = delayed_body
        workers.append(worker)
        original_start(worker)
        raise KeyboardInterrupt('bootstrap not acknowledged')

    def unacknowledged(worker: threading.Thread) -> bool:
        return False if worker in workers else original_alive(worker)

    monkeypatch.setattr(threading.Thread, 'start', interrupted_start)
    monkeypatch.setattr(threading.Thread, 'is_alive', unacknowledged)
    controller._state('recording', 'Inert pending bootstrap')
    try:
        with pytest.raises(KeyboardInterrupt, match='bootstrap not acknowledged'):
            controller._start_worker(lambda: ran.append(True), 'pending-bootstrap')
        release.set()
        workers[0].join(1)
        assert not original_alive(workers[0])
        assert ran == []
        assert not controller.busy and controller._worker is None
    finally:
        release.set()
        for worker in workers:
            worker.join(1)


@pytest.mark.parametrize('saved', [False, True])
@pytest.mark.parametrize('operation', ['property', 'shift', 'scale'])
def test_noop_edit_publishes_current_document_without_claiming_a_change(
    controller: DesktopController, saved: bool, operation: str
) -> None:
    if saved:
        controller.editor.mark_saved()
    original = controller.editor.session
    identifier = original.events[0].id
    controller.select([identifier])
    published: list[object] = []
    controller.sessionChanged.connect(published.append)
    controller.selectionChanged.connect(published.append)
    controller.stateChanged.connect(
        lambda state, message: published.append((state, message))
    )
    commands: dict[str, Callable[[], None]] = {
        'property': lambda: controller.edit(
            controller.editor.update, identifier, time=0
        ),
        'shift': lambda: controller.edit(controller.editor.shift, [identifier], 0),
        'scale': lambda: controller.edit(controller.editor.scale, [identifier], 1.0),
    }
    commands[operation]()
    expected = (
        'No changes made' if saved else 'No changes made · unsaved changes remain'
    )
    assert controller.editor.session is original
    assert controller.editor.dirty is not saved
    assert published == [original, frozenset({identifier}), ('idle', expected)]


def test_undo_to_saved_reports_clean_state_and_redo_reports_unsaved_changes(
    controller: DesktopController,
) -> None:
    controller.editor.mark_saved()
    original = controller.editor.session
    notices: list[str] = []
    controller.stateChanged.connect(lambda _, message: notices.append(message))
    controller.edit(controller.editor.update, original.events[0].id, time=10)
    edited = controller.editor.session
    assert notices[-1] == 'Edited · unsaved changes'
    controller.edit(controller.editor.undo)
    assert controller.editor.session is original and not controller.editor.dirty
    assert notices[-1] == 'Edited · no unsaved changes'
    controller.edit(controller.editor.redo)
    assert controller.editor.session is edited and controller.editor.dirty
    assert notices[-1] == 'Edited · unsaved changes'


def test_edit_reports_new_collision_warning_without_repeating_it_for_a_noop(
    controller: DesktopController,
) -> None:
    from dataclasses import replace

    original = controller.editor.session.events[0]
    notices: list[str] = []
    controller.stateChanged.connect(lambda _, message: notices.append(message))
    controller.edit(controller.editor.insert, replace(original, id='colliding'))
    assert controller.editor.warnings == (
        'Event colliding moved from 0 to 1 ms to avoid a collision.',
    )
    assert notices[-1] == controller.editor.warnings[0]
    controller.edit(controller.editor.update, original.id, time=original.time)
    assert notices[-1] == 'No changes made · unsaved changes remain'


@pytest.mark.parametrize('busy', [False, True])
def test_rejected_edit_preserves_state_and_publishes_no_success(
    controller: DesktopController, busy: bool
) -> None:
    original = controller.editor.session
    controller.select([original.events[0].id])
    controller._state('playing' if busy else 'idle', 'Prior state')
    observed: list[object] = []
    controller.sessionChanged.connect(observed.append)
    controller.selectionChanged.connect(observed.append)
    controller.stateChanged.connect(
        lambda state, message: observed.append((state, message))
    )
    invoked: list[bool] = []

    def invalid_edit() -> None:
        invoked.append(True)
        controller.editor.update(original.events[0].id, time=-1)

    with pytest.raises(
        ValueError, match='Stop the current operation' if busy else 'time'
    ):
        controller.edit(invalid_edit)
    assert invoked == ([] if busy else [True])
    assert controller.editor.session is original
    assert controller.editor.selection == {original.events[0].id}
    assert controller.state == ('playing' if busy else 'idle')
    assert not observed


@pytest.mark.parametrize('cleanup_failure', [False, True])
def test_video_cancellation_reports_cleanup_detail_before_idle(
    controller: DesktopController,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_failure: bool,
) -> None:
    from typing import cast

    from maus.application import video
    from maus.ui.windows.bridge import NativeBridge
    from maus.ui.windows.presenter import NativePresenter

    class Bridge:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.closed = False

        def apply(self, kind: int, payload: bytes, **identity: int) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    closed: list[bool] = []

    class Renderer:
        def __init__(self, session: object, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: threading.Event) -> video.RgbFrame:
            raise AssertionError('Encoding is injected; no renderer is run')

        def close(self) -> None:
            closed.append(True)
            if cleanup_failure:
                raise RuntimeError('renderer cleanup failed')

    def cancel_encode(
        renderer: video.FrameRenderer,
        target: Path,
        options: VideoOptions,
        duration: int,
        total: int,
        stop: threading.Event,
        report: Callable[[str, int], None],
    ) -> Path:
        stop.set()
        video._check_stop(stop)
        raise AssertionError('Cancellation must interrupt encoding')

    monkeypatch.setattr(video, '_encode', cancel_encode)
    controller._video_renderer_factory = Renderer
    presenter = NativePresenter(
        controller,
        bridge_factory=cast(Callable[..., NativeBridge], Bridge),
        quit_on_close=False,
    )
    target = tmp_path / 'existing.mp4'
    target.write_bytes(b'original video')
    original = controller.editor.session
    observed: list[tuple[str, bool]] = []
    controller.errorOccurred.connect(
        lambda _: observed.append(('error', controller.busy))
    )
    controller.stateChanged.connect(
        lambda state, _: observed.append((state, controller.busy))
    )
    try:
        controller.export_video(target, VideoOptions(16, 16, 1))
        deadline = time.monotonic() + 2
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert not controller.busy and controller._worker is None
        assert closed == [True]
        assert target.read_bytes() == b'original video'
        assert controller.editor.session is original
        assert presenter.status == 'MP4 export cancelled · destination unchanged'
        if cleanup_failure:
            assert 'renderer cleanup failed' in presenter.error
            assert observed[-2:] == [('error', True), ('idle', False)]
        else:
            assert not presenter.error
            assert observed == [('exporting', True), ('idle', False)]
    finally:
        controller.shutdown(2)
        presenter.close_resources()


@pytest.mark.parametrize('capture_failed', [False, True])
def test_recording_journal_plugin_adoption_undo_and_save_share_observed_events(
    controller: DesktopController, tmp_path: Path, capture_failed: bool
) -> None:
    from test_recording_service import DISPLAY, RecordingBoundary

    from maus.application.extensions import HookOperation, PluginManifest
    from maus.application.recording_journal import read_recovery
    from maus.application.storage import load_session
    from maus.domain.session import with_checksum

    controller.backend = RecordingBoundary(fail=capture_failed)
    controller.displays, controller.display = (DISPLAY,), DISPLAY
    controller.plugins.register(
        PluginManifest(
            'recording-edit',
            '1.0.0',
            ('0.1.0',),
            ('1.0',),
            0,
            ('metadata', 'session-transform'),
            (
                HookOperation('post_capture', 'add_tag', 'edited'),
                HookOperation('post_capture', 'mirror_x'),
            ),
        )
    )
    original = controller.editor.session
    generation = controller.document_generation
    errors: list[str] = []
    controller.errorOccurred.connect(errors.append)
    try:
        controller.record(10)
        deadline = time.monotonic() + 2
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert not controller.busy and controller._worker is None
        paths = list(tmp_path.glob('*.maus-journal'))
        assert len(paths) == 1
        recovery = read_recovery(paths[0])
        assert 'edited' not in recovery.session.metadata.tags
        assert recovery.session.header.origin == (-100, 0)
        if capture_failed:
            assert recovery.issues and len(recovery.session.events) == 1
            assert errors and 'capture boundary failed' in errors[0]
            assert controller.editor.session is original
            assert controller.document_generation == generation
            assert controller._journal is None
            return

        assert not errors and not recovery.issues
        assert [event.grid.x for event in recovery.session.events] == [0.5, 0.75]
        adopted = controller.editor.session
        assert [event.grid.x for event in adopted.events] == [0.5, 0.25]
        assert adopted.metadata.tags == (*recovery.session.metadata.tags, 'edited')
        assert adopted.header == recovery.session.header
        assert [event.id for event in adopted.events] == [
            event.id for event in recovery.session.events
        ]
        assert controller.document_generation == generation + 1
        assert controller.editor.dirty and controller.path is None
        assert controller._journal == paths[0]
        controller.edit(controller.editor.undo)
        assert controller.editor.session == recovery.session
        assert controller.editor.dirty and paths[0].exists()
        controller.edit(controller.editor.redo)
        assert controller.editor.session == adopted
        target = tmp_path / 'edited.maus'
        controller.save(target)
        assert load_session(target) == with_checksum(adopted)
        assert not paths[0].exists() and controller._journal is None
        assert not controller.editor.dirty
    finally:
        assert controller.shutdown(2)


def test_recording_failure_reports_journal_cleanup_detail(
    controller: DesktopController,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_recording_service import DISPLAY, RecordingBoundary

    from maus.application.recording_journal import RecordingJournal, read_recovery

    original_abort = RecordingJournal.abort

    def fail_abort(journal: RecordingJournal) -> None:
        original_abort(journal)
        raise OSError('recovery journal close failed')

    monkeypatch.setattr(RecordingJournal, 'abort', fail_abort)
    controller.backend = RecordingBoundary(fail=True)
    controller.displays, controller.display = (DISPLAY,), DISPLAY
    original = controller.editor.session
    errors: list[str] = []
    controller.errorOccurred.connect(errors.append)
    try:
        controller.record(10)
        deadline = time.monotonic() + 2
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert not controller.busy and controller._worker is None
        assert len(errors) == 1
        assert 'capture boundary failed' in errors[0]
        assert 'recovery journal close failed' in errors[0]
        assert controller.editor.session is original
        paths = list(tmp_path.glob('*.maus-journal'))
        assert len(paths) == 1
        recovered = read_recovery(paths[0])
        assert len(recovered.session.events) == 1 and recovered.issues
    finally:
        assert controller.shutdown(2)


@pytest.mark.parametrize('failure_at', ['dispatch', 'release'])
@pytest.mark.parametrize('transformed', [False, True])
def test_playback_failure_restores_last_progress_and_clamps_transformed_preview(
    controller: DesktopController,
    monkeypatch: pytest.MonkeyPatch,
    failure_at: str,
    transformed: bool,
) -> None:
    from functools import partial
    from typing import cast

    from maus.application.extensions import HookOperation, PluginManifest
    from maus.application.playback import PlaybackControl, PlaybackEngine
    from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
    from maus.platforms.base import NativeError
    from maus.ui.windows.bridge import NativeBridge
    from maus.ui.windows.presenter import NativePresenter

    class Clock:
        now = 0.0

        def __call__(self) -> float:
            return self.now

        def wait(self, seconds: float) -> None:
            self.now += seconds

    class Bridge:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.closed = False

        def apply(self, kind: int, payload: bytes, **identity: int) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    display = Display(
        'target', 'Inert negative-origin target', ScreenSpec(2560, 1440, -2560, -700)
    )
    screens: list[ScreenSpec] = []

    class Backend(DryRunBackend):
        def dispatch(self, event: Event, screen: ScreenSpec) -> None:
            screens.append(screen)
            if failure_at == 'dispatch' and event.id == 'last':
                raise NativeError('final event dispatch failed')

        def release_all(self) -> None:
            if failure_at == 'release':
                raise NativeError('owned input release failed')

    original = MausDataMap(
        Header('1.0', 'created', 300, (100, 100)),
        tuple(
            Event(identifier, timestamp, Grid(0.25, 0.75), Action('move', 'left', ()))
            for identifier, timestamp in (('first', 0), ('middle', 100), ('last', 200))
        ),
        Metadata((), '', ''),
    )
    controller.backend = Backend()
    controller.displays, controller.display = (display,), display
    controller.editor.load(original)
    controller.select(['middle'])
    if transformed:
        controller.plugins.register(
            PluginManifest(
                'stretch',
                '1.0.0',
                ('0.1.0',),
                ('1.0',),
                0,
                ('session-transform',),
                (HookOperation('pre_playback', 'time_scale', 0.5),),
            )
        )
    clock = Clock()
    monkeypatch.setattr(
        'maus.application.controller.PlaybackControl',
        partial(PlaybackControl, clock=clock),
    )
    monkeypatch.setattr(
        'maus.application.controller.PlaybackEngine',
        lambda backend: PlaybackEngine(backend, clock=clock, wait=clock.wait),
    )
    presenter = NativePresenter(
        controller,
        bridge_factory=cast(Callable[..., NativeBridge], Bridge),
        quit_on_close=False,
    )
    readings: list[tuple[int, int, bool]] = []
    controller.positionChanged.connect(
        lambda position: readings.append(
            (position, controller.position, presenter.view.preview)
        )
    )
    try:
        controller.play()
        deadline = time.monotonic() + 2
        while controller.busy and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.001)
        assert not controller.busy and controller._worker is None
        last_position = (200 if failure_at == 'dispatch' else 300) * (
            2 if transformed else 1
        )
        assert readings[-2] == (last_position, last_position, transformed)
        assert controller.position == presenter.position == min(last_position, 300)
        assert readings[-1] == (min(last_position, 300), min(last_position, 300), False)
        assert presenter.error == (
            'final event dispatch failed'
            if failure_at == 'dispatch'
            else 'owned input release failed'
        )
        assert presenter.view.session is original and not presenter.view.preview
        assert controller.editor.session is original and not controller.editor.dirty
        assert controller.editor.selection == {'middle'}
        assert screens == [display.screen] * 3
    finally:
        controller.shutdown(2)
        presenter.close_resources()
