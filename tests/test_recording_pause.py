from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from queue import Queue
from threading import Event as StopEvent
from threading import Thread, get_ident
from types import TracebackType

import pytest

from maus.application.capture_view import LiveCapture, LiveCapturePrefix
from maus.application.recording import (
    RecordingControl,
    RecordingState,
    record_session,
)
from maus.application.recording_control import _PauseRequest
from maus.application.recording_journal import RecordingJournal, read_recovery
from maus.cli import DryRunBackend
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Event, MausDataMap
from maus.platforms.base import Display, NativeError

DISPLAY = Display('test', 'Test', ScreenSpec(100, 100))


class Clock:
    now = 1.0

    def __call__(self) -> float:
        return self.now


class ScriptedCapture(DryRunBackend):
    def __init__(
        self, script: Callable[[Callable[[RawMouseEvent], None]], None]
    ) -> None:
        self.script = script

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        self.script(emit)


def test_pause_drops_events_and_excludes_paused_wall_time() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    states: list[RecordingState] = []

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'move', (), 1050))
        clock.now = 1.1
        control.pause()
        emit(RawMouseEvent(30, 30, 'left', 'move', (), 1200))
        clock.now = 1.4
        control.resume()
        emit(RawMouseEvent(50, 50, 'left', 'move', (), 1450))
        clock.now = 1.5

    session, _ = record_session(
        ScriptedCapture(script),
        DISPLAY,
        None,
        control=control,
        on_state=states.append,
    )
    assert [event.time for event in session.events] == [50, 150]
    assert session.header.duration == 200
    assert control.snapshot().paused_ms == 300
    assert [state.mode for state in states] == [
        'recording',
        'paused',
        'recording',
        'stopped',
    ]


def test_pause_finishes_held_gesture_and_resume_finishes_paused_gesture() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    modes: list[str] = []

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1050))
        clock.now = 1.1
        control.pause()
        emit(RawMouseEvent(20, 20, 'left', 'drag', (), 1150))
        emit(RawMouseEvent(30, 30, 'left', 'release', (), 1200))
        emit(RawMouseEvent(40, 40, 'right', 'click', (), 1250))
        clock.now = 1.3
        control.resume()
        emit(RawMouseEvent(50, 50, 'right', 'drag', (), 1350))
        emit(RawMouseEvent(60, 60, 'right', 'release', (), 1400))
        emit(RawMouseEvent(70, 70, 'left', 'move', (), 1450))
        clock.now = 1.5

    session, _ = record_session(
        ScriptedCapture(script),
        DISPLAY,
        None,
        control=control,
        on_state=lambda state: modes.append(state.mode),
    )
    assert [event.action.type for event in session.events] == [
        'click',
        'drag',
        'release',
        'move',
    ]
    assert [event.time for event in session.events] == [50, 150, 200, 250]
    assert session.header.duration == 300
    assert modes == [
        'recording',
        'pause_pending',
        'paused',
        'resume_pending',
        'recording',
        'stopped',
    ]
    assert not control.snapshot().diagnostics


def test_stop_with_incomplete_gesture_records_diagnostics() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1050))
        clock.now = 1.1
        control.pause()
        clock.now = 1.2

    session, _ = record_session(ScriptedCapture(script), DISPLAY, None, control=control)
    assert len(session.events) == 1
    assert 'incomplete-gesture' in session.metadata.tags
    assert 'left' in session.metadata.description
    assert control.snapshot().diagnostics


def test_release_on_other_display_completes_pause_but_reports_omission() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1050))
        clock.now = 1.1
        control.pause()
        emit(RawMouseEvent(200, 20, 'left', 'release', (), 1200))
        clock.now = 1.4

    session, _ = record_session(ScriptedCapture(script), DISPLAY, None, control=control)
    assert session.header.duration == 200
    assert control.snapshot().paused_ms == 200
    assert 'incomplete-gesture' in session.metadata.tags


def test_paused_empty_capture_has_zero_active_duration() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    control.pause()

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(20, 20, 'left', 'move', (), 1200))
        clock.now = 1.5

    session, _ = record_session(ScriptedCapture(script), DISPLAY, None, control=control)
    assert not session.events
    assert session.header.duration == 0
    assert control.snapshot().paused_ms == 500


def test_cancel_pending_pause_keeps_entire_gesture_and_wall_time() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1050))
        clock.now = 1.1
        control.pause()
        clock.now = 1.2
        control.resume()
        emit(RawMouseEvent(20, 20, 'left', 'release', (), 1300))
        clock.now = 1.5

    session, _ = record_session(
        ScriptedCapture(script), DISPLAY, None, control=control, time_scale=2
    )
    assert [event.time for event in session.events] == [25, 150]
    assert session.header.duration == 250
    assert control.snapshot().paused_ms == 0


def test_filtered_release_diagnostic_survives_later_complete_gesture() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1050))
        emit(RawMouseEvent(200, 20, 'left', 'release', (), 1100))
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1200))
        emit(RawMouseEvent(20, 20, 'left', 'release', (), 1300))
        clock.now = 1.5

    session, _ = record_session(ScriptedCapture(script), DISPLAY, None, control=control)
    assert len(session.events) == 3
    assert control.snapshot().diagnostics == (
        'Incomplete left gesture: release was filtered',
    )
    assert 'incomplete-gesture' in session.metadata.tags


def test_native_failure_stops_control_and_never_returns_session() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        clock.now = 1.1
        control.pause()
        raise NativeError('native boundary failure')

    with pytest.raises(NativeError, match='native boundary failure'):
        record_session(ScriptedCapture(script), DISPLAY, None, control=control)
    assert control.snapshot().mode == 'stopped'
    control.resume()
    assert control.snapshot().mode == 'stopped'


def test_control_cannot_be_reused_for_a_new_recording() -> None:
    control = RecordingControl()
    backend = ScriptedCapture(lambda emit: None)
    record_session(backend, DISPLAY, 0, control=control)
    with pytest.raises(ValueError, match='fresh RecordingControl'):
        record_session(backend, DISPLAY, 0, control=control)


def test_simultaneous_buttons_pause_as_one_boundary_and_journal_exact_times(
    tmp_path: Path,
) -> None:
    clock = Clock()
    clock.now = 1.00125
    control = RecordingControl(clock=clock)
    modes: list[str] = []
    journals: list[RecordingJournal] = []
    path = tmp_path / 'paused.journal'

    def started(initial: MausDataMap) -> None:
        journals.append(RecordingJournal(path, initial.header, initial.metadata))

    def progress(batch: tuple[Event, ...]) -> None:
        for event in batch:
            journals[0].append(event)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1011))
        emit(RawMouseEvent(10, 10, 'right', 'click', (), 1011))
        clock.now = 1.02125
        control.pause()
        emit(RawMouseEvent(20, 20, 'left', 'release', (), 1031))
        emit(RawMouseEvent(30, 30, 'right', 'drag', (), 1041))
        emit(RawMouseEvent(40, 40, 'right', 'release', (), 1051))
        emit(RawMouseEvent(50, 50, 'left', 'click', (), 1061))
        emit(RawMouseEvent(50, 50, 'right', 'click', (), 1061))
        clock.now = 1.07125
        control.resume()
        emit(RawMouseEvent(60, 60, 'left', 'release', (), 1081))
        emit(RawMouseEvent(60, 60, 'right', 'release', (), 1091))
        emit(RawMouseEvent(70, 70, 'left', 'move', (), 1101))
        clock.now = 1.11125

    class LimitedCapture(ScriptedCapture):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            assert duration_ms == 110  # Native limit remains wall time.
            super().capture(emit, stop, duration_ms)

    try:
        session, interrupted = record_session(
            LimitedCapture(script),
            DISPLAY,
            110,
            time_scale=2,
            control=control,
            on_started=started,
            on_progress=progress,
            on_state=lambda state: modes.append(state.mode),
        )
        journals[0].close(session.header.duration, metadata=session.metadata)
    finally:
        for journal in journals:
            journal.abort()

    assert not interrupted
    assert [event.time for event in session.events] == [5, 5, 15, 20, 25, 30]
    assert [event.action.button for event in session.events[:2]] == ['left', 'right']
    assert session.header.duration == 35
    assert control.snapshot().paused_ms == 40
    assert not control.snapshot().diagnostics
    assert modes == [
        'recording',
        'pause_pending',
        'paused',
        'resume_pending',
        'recording',
        'stopped',
    ]
    recovered = read_recovery(path)
    assert not recovered.issues
    assert recovered.session == session


@pytest.mark.parametrize('boundary', ['pause', 'resume'])
def test_delayed_press_uses_capture_time_across_pause_boundary(
    tmp_path: Path, boundary: str
) -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    journals: list[RecordingJournal] = []
    sources: list[LiveCapture] = []
    prefixes: list[tuple[LiveCapturePrefix, tuple[Event, ...]]] = []
    observed: list[Event] = []
    first_published = StopEvent()
    path = tmp_path / 'delayed.journal'

    def started(initial: MausDataMap) -> None:
        journals.append(RecordingJournal(path, initial.header, initial.metadata))

    def progress(batch: tuple[Event, ...]) -> None:
        for event in batch:
            journals[0].append(event)
        observed.extend(batch)
        prefix = sources[0].prefix(len(observed))
        prefixes.append((prefix, prefix.read(0)))
        assert prefix.read(0) == tuple(observed)
        first_published.set()

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'move', (), 1050))
        assert first_published.wait(2)
        if boundary == 'pause':
            captured = RawMouseEvent(20, 20, 'left', 'click', (), 1080)
            clock.now = 1.1
            control.pause()
            # The callback captured this press before Pause, but queue insertion
            # was delayed. All raw samples still arrive in monotonic order.
            emit(captured)
            emit(RawMouseEvent(30, 30, 'left', 'drag', (), 1150))
            emit(RawMouseEvent(40, 40, 'left', 'release', (), 1200))
            clock.now = 1.25
        else:
            clock.now = 1.1
            control.pause()
            captured = RawMouseEvent(20, 20, 'left', 'click', (), 1200)
            clock.now = 1.3
            control.resume()
            # This press began during Pause, before Resume could be queued.
            emit(captured)
            emit(RawMouseEvent(30, 30, 'left', 'drag', (), 1350))
            emit(RawMouseEvent(40, 40, 'left', 'release', (), 1400))
            emit(RawMouseEvent(50, 50, 'left', 'move', (), 1450))
            clock.now = 1.5

    try:
        session, _ = record_session(
            ScriptedCapture(script),
            DISPLAY,
            None,
            control=control,
            on_started=started,
            on_live_started=sources.append,
            on_progress=progress,
        )
        journals[0].close(session.header.duration, metadata=session.metadata)
    finally:
        for journal in journals:
            journal.abort()
    if boundary == 'pause':
        assert [(event.time, event.action.type) for event in session.events] == [
            (50, 'move'),
            (80, 'click'),
            (150, 'drag'),
            (200, 'release'),
        ]
        assert control.snapshot().paused_ms == 50
    else:
        assert [(event.time, event.action.type) for event in session.events] == [
            (50, 'move'),
            (150, 'move'),
        ]
        assert control.snapshot().paused_ms == 300
    assert session.header.duration == 200
    assert not control.snapshot().diagnostics
    assert observed == list(session.events)
    assert sources[0].finished
    assert len(prefixes) >= 2
    assert all(prefix.read(0) == values for prefix, values in prefixes)
    recovered = read_recovery(path)
    assert not recovered.issues and recovered.session == session


@pytest.mark.parametrize('boundary', ['pause', 'resume'])
def test_sampled_request_cannot_be_overtaken_before_queue_insertion(
    monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    import maus.application.recording as recording

    clock = Clock()
    control = RecordingControl(clock=clock)
    request_waiting, release_request, sample_attempted, sample_enqueued = (
        StopEvent() for _ in range(4)
    )
    overtaken: list[bool] = []
    errors: list[BaseException] = []
    threads: list[Thread] = []
    sample_time = 1200 if boundary == 'pause' else 1400

    class ObservedQueue(Queue[RawMouseEvent | _PauseRequest]):
        def put_nowait(self, item: RawMouseEvent | _PauseRequest) -> None:
            super().put_nowait(item)
            if isinstance(item, RawMouseEvent) and item.timestamp_ms == sample_time:
                sample_enqueued.set()

    monkeypatch.setattr(recording, 'Queue', ObservedQueue)

    def started(initial: MausDataMap) -> None:
        sink = control._sink
        assert sink is not None

        def delay(request: _PauseRequest) -> None:
            if request.paused == (boundary == 'pause'):
                request_waiting.set()
                if not release_request.wait(2):
                    raise RuntimeError('Test did not release sampled request')
            sink(request)

        control._sink = delay

    def request() -> None:
        try:
            control.pause() if boundary == 'pause' else control.resume()
        except BaseException as error:
            errors.append(error)
            release_request.set()

    def release() -> None:
        try:
            assert sample_attempted.wait(2)
            # The request already owns the ordering lock and its timestamp. No
            # sample may enter the queue until that request is actually queued.
            overtaken.append(sample_enqueued.wait(0.05))
        except BaseException as error:
            errors.append(error)
        finally:
            release_request.set()

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'move', (), 1050))
        clock.now = 1.1
        if boundary == 'resume':
            control.pause()
            clock.now = 1.3
        requester = Thread(target=request)
        threads.append(requester)
        requester.start()
        assert request_waiting.wait(2)
        clock.now = sample_time / 1000
        sample_attempted.set()
        emit(RawMouseEvent(20, 20, 'left', 'move', (), sample_time))
        requester.join(2)
        clock.now = 1.5

    releaser = Thread(target=release)
    threads.append(releaser)
    releaser.start()
    try:
        session, _ = record_session(
            ScriptedCapture(script),
            DISPLAY,
            None,
            control=control,
            on_started=started,
        )
    finally:
        release_request.set()
        for thread in threads:
            thread.join(2)
    assert not errors and all(not thread.is_alive() for thread in threads)
    assert overtaken == [False]
    expected = [50] if boundary == 'pause' else [50, 200]
    assert [event.time for event in session.events] == expected
    assert session.header.duration == (100 if boundary == 'pause' else 300)


@pytest.mark.parametrize('before_bind', [False, True])
@pytest.mark.parametrize('resume', [False, True])
def test_empty_pause_capture_uses_final_duration_in_journal(
    tmp_path: Path, before_bind: bool, resume: bool
) -> None:
    clock = Clock()
    clock.now = 0.9
    control = RecordingControl(clock=clock)
    if before_bind:
        control.pause()
        clock.now = 0.95
        control.resume()
        clock.now = 0.98
        control.pause()
    clock.now = 1.0
    initial: list[MausDataMap] = []
    journals: list[RecordingJournal] = []
    path = tmp_path / 'empty.journal'
    states: list[RecordingState] = []

    def state_changed(state: RecordingState) -> None:
        states.append(state)
        if len(states) == 1:
            clock.now = 1.2  # Setup can advance time before the initial header.

    def started(session: MausDataMap) -> None:
        initial.append(session)
        journals.append(RecordingJournal(path, session.header, session.metadata))

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        if not before_bind:
            clock.now = 1.3
            control.pause()
        if resume:
            clock.now = 1.4
            control.resume()
        clock.now = 1.5

    try:
        session, interrupted = record_session(
            ScriptedCapture(script),
            DISPLAY,
            None,
            control=control,
            on_started=started,
            on_state=state_changed,
        )
        journals[0].close(session.header.duration, metadata=session.metadata)
    finally:
        for journal in journals:
            journal.abort()
    expected = (100 if resume else 0) if before_bind else (400 if resume else 300)
    assert initial[0].header.duration == 200
    assert not interrupted and not session.events
    assert session.header.duration == expected
    assert control.snapshot().paused_ms == 500 - expected
    recovered = read_recovery(path)
    assert not recovered.issues and recovered.session == session


@pytest.mark.parametrize('command_first', [False, True])
def test_equal_timestamp_keeps_command_and_press_fifo_order(
    command_first: bool,
) -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        clock.now = 1.1
        if command_first:
            control.pause()
        emit(RawMouseEvent(10, 10, 'left', 'click', (), 1100))
        if not command_first:
            control.pause()
        emit(RawMouseEvent(20, 20, 'left', 'release', (), 1200))
        clock.now = 1.3
        control.resume()
        emit(RawMouseEvent(30, 30, 'left', 'move', (), 1400))
        clock.now = 1.5

    session, _ = record_session(ScriptedCapture(script), DISPLAY, None, control=control)
    expected = (
        [(200, 'move')]
        if command_first
        else [(100, 'click'), (200, 'release'), (300, 'move')]
    )
    assert [(event.time, event.action.type) for event in session.events] == expected
    assert session.header.duration == (300 if command_first else 400)
    assert not control.snapshot().diagnostics


def test_state_preview_does_not_commit_ahead_of_delayed_raw_press() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    control._bind(control._apply)
    clock.now = 1.1
    control.pause()
    clock.now = 1.2
    pending = tuple(control._pending)
    for _ in range(3):
        assert control.snapshot() == RecordingState('paused', 100, ())
        assert control._timeline_ms(1200) == 1200
    assert tuple(control._pending) == pending
    assert not control._intervals and control._pause_start is None
    assert control._observe(RawMouseEvent(10, 10, 'left', 'click', (), 1080))
    assert control.snapshot().mode == 'pause_pending'
    assert control._observe(RawMouseEvent(20, 20, 'left', 'release', (), 1200))
    control._finish(1500)
    assert control.snapshot() == RecordingState('stopped', 300, ())
    assert control._timeline_ms(1500) == 1200


def test_finish_commits_only_commands_captured_before_end() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    control._bind(control._apply)
    clock.now = 1.1
    control.pause()
    clock.now = 1.4
    control.resume()
    clock.now = 1.6  # A command received while the final batch is draining.
    control.pause()
    assert control.snapshot().mode == 'paused'
    control._finish(1500)
    assert control._intervals == [(1100, 1400)]
    assert not control._pending
    assert control._timeline_ms(1500) == 1200
    clock.now = 9.0
    control.resume()
    control._finish(9000)
    assert control.snapshot() == RecordingState('stopped', 300, ())
    assert not control._requests


def test_requests_buffered_before_bind_have_a_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import maus.application.recording_control as recording_control

    monkeypatch.setattr(recording_control, '_MAX_REQUESTS', 3)
    control = RecordingControl(clock=Clock())
    control.pause()
    control.resume()
    control.pause()
    with pytest.raises(ValueError, match='control queue overflow'):
        control.resume()
    assert len(control._requests) == 3
    control._bind(control._apply)
    control._finish(1500)
    assert control.snapshot() == RecordingState('stopped', 500, ())


def test_sealed_control_ignores_new_requests_before_reading_clock() -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    control._bind(control._apply)
    clock.now = 1.1
    control.pause()
    control._seal_requests()

    def forbidden_clock() -> float:
        raise AssertionError('A sealed request must not sample capture time')

    control._clock = forbidden_clock
    control.pause()
    control.resume()
    assert len(control._pending) == 1 and not control._requests
    control._finish(1500)
    assert control.snapshot() == RecordingState('stopped', 400, ())


def test_pending_control_overflow_fails_without_losing_accepted_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import maus.application.recording_control as recording_control

    monkeypatch.setattr(recording_control, '_MAX_REQUESTS', 3)
    clock = Clock()
    control = RecordingControl(clock=clock)
    batches: list[tuple[Event, ...]] = []

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        emit(RawMouseEvent(10, 10, 'left', 'move', (), 1050))
        clock.now = 1.1
        control.pause()
        control.resume()
        control.pause()
        control.resume()
        clock.now = 1.5

    with pytest.raises(ValueError, match='control queue overflow'):
        record_session(
            ScriptedCapture(script),
            DISPLAY,
            None,
            control=control,
            on_progress=batches.append,
        )
    assert [event.time for batch in batches for event in batch] == [50]
    assert control.snapshot().mode == 'stopped'


@pytest.mark.parametrize('fail_final_state', [False, True])
def test_request_sampled_before_capture_end_is_drained_before_finish(
    monkeypatch: pytest.MonkeyPatch,
    fail_final_state: bool,
) -> None:
    clock = Clock()
    control = RecordingControl(clock=clock)
    sampled, release = StopEvent(), StopEvent()
    requesters: list[Thread] = []
    failures: list[BaseException] = []
    sources: list[LiveCapture] = []
    primary = RuntimeError('Final paused-state delivery failed')
    ordering_lock = control._lock
    recording_thread = get_ident()

    class ObservedLock:
        def __enter__(self) -> None:
            if get_ident() == recording_thread and sampled.is_set():
                # Release the earlier request only when the draining worker
                # reaches its final control synchronization point.
                release.set()
            ordering_lock.acquire()

        def __exit__(
            self,
            kind: type[BaseException] | None,
            error: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            ordering_lock.release()

    monkeypatch.setattr(control, '_lock', ObservedLock())

    def started(initial: MausDataMap) -> None:
        sink = control._sink
        assert sink is not None

        def delay(request: _PauseRequest) -> None:
            sampled.set()
            if not release.wait(2):
                raise RuntimeError('Test did not release pending pause')
            sink(request)

        control._sink = delay
        clock.now = 1.1

        def pause() -> None:
            try:
                control.pause()
            except BaseException as error:
                failures.append(error)

        requester = Thread(target=pause)
        requesters.append(requester)
        requester.start()
        assert sampled.wait(2)

    def script(emit: Callable[[RawMouseEvent], None]) -> None:
        clock.now = 1.2

    def state_changed(state: RecordingState) -> None:
        if fail_final_state and state.mode == 'paused':
            raise primary

    def record() -> tuple[MausDataMap, bool]:
        return record_session(
            ScriptedCapture(script),
            DISPLAY,
            None,
            control=control,
            on_started=started,
            on_live_started=sources.append,
            on_state=state_changed,
        )

    try:
        if fail_final_state:
            with pytest.raises(RuntimeError) as caught:
                record()
            assert caught.value is primary
        else:
            session, _ = record()
            assert not session.events and session.header.duration == 100
    finally:
        release.set()
        for requester in requesters:
            requester.join(2)
    assert not failures and all(not worker.is_alive() for worker in requesters)
    assert len(sources) == 1 and sources[0].finished
    frozen = RecordingState('stopped', 100, ())
    assert control.snapshot() == frozen
    assert control._end_ms == 1200
    clock.now = 9.0
    control.pause()
    control.resume()
    assert not control._requests and not control._pending
    assert control.snapshot() == frozen
