from __future__ import annotations

import threading
import time
from collections.abc import Callable
from queue import Queue
from threading import Event as StopEvent

import pytest

from maus.application.capture_view import LiveCapture
from maus.application.recording import RecordingControl, record_session
from maus.application.recording_control import _PauseRequest
from maus.cli import DryRunBackend
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Event, MausDataMap
from maus.platforms.base import Display, NativeError

DISPLAY = Display(
    'test-display', 'Mechanical test boundary', ScreenSpec(100, 100, -100)
)


class RecordingBoundary(DryRunBackend):
    def __init__(self, fail: bool = False, until_stopped: bool = False) -> None:
        self.fail = fail
        self.until_stopped = until_stopped
        self.called = False

    def displays(self) -> tuple[Display, ...]:
        return (DISPLAY,)

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        self.called = True
        now = int(time.monotonic() * 1000)
        emit(RawMouseEvent(10, 10, 'left', 'move', (), now))  # another display
        emit(RawMouseEvent(-50, 50, 'left', 'click', (), now))
        if self.fail:
            raise NativeError('capture boundary failed')
        if self.until_stopped:
            stop.wait(1)
        else:
            emit(RawMouseEvent(-25, 25, 'left', 'release', (), now + 1))


def test_recording_filters_monitor_and_reports_incremental_events() -> None:
    batches: list[tuple[Event, ...]] = []
    session, interrupted = record_session(
        RecordingBoundary(), DISPLAY, 10, on_progress=batches.append
    )
    assert not interrupted
    assert len(session.events) == 2
    assert session.events[0].grid.x == 0.5
    assert session.header.origin == (-100, 0)
    assert session.header.duration >= session.events[-1].time
    assert tuple(event for batch in batches for event in batch) == session.events


@pytest.mark.parametrize('failure_at', ['pipeline', 'thread_construction'])
def test_initialization_failure_finishes_control_and_published_live_source(
    monkeypatch: pytest.MonkeyPatch, failure_at: str
) -> None:
    import maus.application.recording as recording

    control = RecordingControl()
    sources: list[LiveCapture] = []
    backend = RecordingBoundary()
    time_scale = 0.0 if failure_at == 'pipeline' else 1.0
    if failure_at == 'thread_construction':

        def fail(**kwargs: object) -> None:
            raise RuntimeError('Cannot construct capture worker')

        monkeypatch.setattr(recording, 'Thread', fail)
    with pytest.raises((ValueError, RuntimeError)):
        record_session(
            backend,
            DISPLAY,
            10,
            time_scale,
            control=control,
            on_live_started=sources.append,
        )
    assert control.snapshot().mode == 'stopped'
    assert not backend.called
    if failure_at == 'thread_construction':
        assert len(sources) == 1 and sources[0].finished
    else:
        assert sources == []


@pytest.mark.parametrize('failure', [RuntimeError, KeyboardInterrupt])
def test_start_exception_retains_a_confirmed_capture_owner_until_exit(
    monkeypatch: pytest.MonkeyPatch, failure: type[BaseException]
) -> None:
    import maus.application.recording as recording

    entered, release, exited, stop = (StopEvent() for _ in range(4))
    workers: list[threading.Thread] = []
    joins: list[bool] = []
    sources: list[LiveCapture] = []
    control = RecordingControl()

    class Boundary(RecordingBoundary):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            self.called = True

    class InterruptedStartThread:
        def __init__(self, **kwargs: object) -> None:
            target = kwargs.pop('target')
            assert callable(target)

            def delayed_body() -> None:
                try:
                    entered.set()
                    release.wait(2)
                    target()
                finally:
                    exited.set()

            self.worker = threading.Thread(
                target=delayed_body,
                **kwargs,  # type: ignore[arg-type]
            )
            workers.append(self.worker)

        def start(self) -> None:
            self.worker.start()
            assert entered.wait(1)
            raise failure('startup acknowledgement failed')

        def is_alive(self) -> bool:
            return self.worker.is_alive()

        def join(self, timeout: float | None = None) -> None:
            joins.append(stop.is_set())
            if len(joins) == 1:
                raise KeyboardInterrupt('cleanup interrupted')
            release.set()
            self.worker.join(1)

    monkeypatch.setattr(recording, 'Thread', InterruptedStartThread)
    backend = Boundary()
    try:
        with pytest.raises(failure, match='startup acknowledgement failed'):
            record_session(
                backend,
                DISPLAY,
                None,
                stop=stop,
                control=control,
                on_live_started=sources.append,
            )
        assert joins == [True, True]
        assert exited.is_set() and all(not worker.is_alive() for worker in workers)
        assert not backend.called
        assert control.snapshot().mode == 'stopped'
        assert len(sources) == 1 and sources[0].finished
    finally:
        release.set()
        for worker in workers:
            worker.join(1)


def test_unacknowledged_capture_bootstrap_cannot_enter_backend_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import maus.application.recording as recording

    release = StopEvent()
    workers: list[threading.Thread] = []
    backend = RecordingBoundary()

    class PendingBootstrapThread:
        def __init__(self, **kwargs: object) -> None:
            target = kwargs.pop('target')
            assert callable(target)

            def delayed_body() -> None:
                release.wait(2)
                target()

            self.worker = threading.Thread(
                target=delayed_body,
                **kwargs,  # type: ignore[arg-type]
            )
            workers.append(self.worker)

        def start(self) -> None:
            self.worker.start()
            raise KeyboardInterrupt('bootstrap not acknowledged')

        def is_alive(self) -> bool:
            return False

    monkeypatch.setattr(recording, 'Thread', PendingBootstrapThread)
    try:
        with pytest.raises(KeyboardInterrupt, match='bootstrap not acknowledged'):
            record_session(backend, DISPLAY, 10)
        release.set()
        workers[0].join(1)
        assert not workers[0].is_alive()
        assert not backend.called
    finally:
        release.set()
        for worker in workers:
            worker.join(1)


def test_processing_failure_retains_capture_worker_until_cleanup_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import maus.application.recording as recording

    release = StopEvent()
    exited = StopEvent()
    joined_after_timeout: list[bool] = []
    actual_thread = threading.Thread
    workers: list[threading.Thread] = []

    class Boundary(RecordingBoundary):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            emit(
                RawMouseEvent(-50, 50, 'left', 'move', (), int(time.monotonic() * 1000))
            )
            release.wait(2)
            exited.set()

    class DelayedCleanupThread:
        def __init__(self, **kwargs: object) -> None:
            self.worker = actual_thread(**kwargs)  # type: ignore[arg-type]
            workers.append(self.worker)

        def start(self) -> None:
            self.worker.start()

        def join(self, timeout: float | None = None) -> None:
            if timeout is None:
                joined_after_timeout.append(True)
                release.set()
                self.worker.join(1)
            # The bounded join deliberately expires without taking wall time.

        def is_alive(self) -> bool:
            return self.worker.is_alive()

    def reject(_: tuple[Event, ...]) -> None:
        raise ValueError('processing failed')

    monkeypatch.setattr(recording, 'Thread', DelayedCleanupThread)
    try:
        with pytest.raises(NativeError, match='no session'):
            record_session(Boundary(), DISPLAY, None, on_progress=reject)
        assert joined_after_timeout == [True]
        assert exited.is_set()
        assert all(not worker.is_alive() for worker in workers)
    finally:
        release.set()
        for worker in workers:
            worker.join(1)


def test_accepted_prefix_reaches_recovery_when_later_processing_fails() -> None:
    batches: list[tuple[Event, ...]] = []

    def fail_release(raw: RawMouseEvent) -> RawMouseEvent:
        if raw.type == 'release':
            raise ValueError('later event rejected')
        return raw

    with pytest.raises(ValueError, match='later event rejected'):
        record_session(
            RecordingBoundary(),
            DISPLAY,
            10,
            preprocess=fail_release,
            on_progress=batches.append,
        )
    assert [event.action.type for batch in batches for event in batch] == ['click']


def test_external_stop_preserves_valid_session() -> None:
    stop = StopEvent()

    def progress(events: tuple[Event, ...]) -> None:
        stop.set()

    session, interrupted = record_session(
        RecordingBoundary(until_stopped=True),
        DISPLAY,
        None,
        stop=stop,
        on_progress=progress,
    )
    assert interrupted and len(session.events) == 1


def test_stop_before_start_is_preserved_without_native_call() -> None:
    stop = StopEvent()
    stop.set()
    backend = RecordingBoundary()
    session, interrupted = record_session(backend, DISPLAY, None, stop=stop)
    assert interrupted and not session.events and not backend.called


@pytest.mark.parametrize('reason', ['zero_duration', 'already_stopped'])
@pytest.mark.parametrize('live', [False, True])
def test_recording_that_never_starts_does_not_record_setup_elapsed_time(
    reason: str, live: bool
) -> None:
    now = 1.0
    control = RecordingControl(clock=lambda: now)
    stop = StopEvent()
    if reason == 'already_stopped':
        stop.set()
    sources: list[LiveCapture] = []
    backend = RecordingBoundary()

    def delayed_setup(initial: MausDataMap) -> None:
        nonlocal now
        assert initial.header.duration == 0
        now = 1.25

    session, interrupted = record_session(
        backend,
        DISPLAY,
        0 if reason == 'zero_duration' else None,
        stop=stop,
        control=control,
        on_started=delayed_setup,
        on_live_started=sources.append if live else None,
    )
    assert not backend.called and not session.events
    assert interrupted == (reason == 'already_stopped')
    assert control.snapshot().mode == 'stopped'
    assert session.header.duration == 0
    if live:
        assert len(sources) == 1 and sources[0].finished


@pytest.mark.parametrize('epoch_ms', [1001, 1024003])
@pytest.mark.parametrize('live', [False, True])
def test_recording_snapshots_keep_integer_millisecond_epoch(
    epoch_ms: int, live: bool
) -> None:
    now = (epoch_ms + 0.25) / 1000
    control = RecordingControl(clock=lambda: now)
    sources: list[LiveCapture] = []
    initial: list[MausDataMap] = []
    batches: list[tuple[Event, ...]] = []

    class Capture(RecordingBoundary):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            nonlocal now
            self.called = True
            assert duration_ms == 10
            emit(RawMouseEvent(-50, 50, 'left', 'move', (), epoch_ms + 5))
            now = (epoch_ms + 10.25) / 1000

    backend = Capture()
    session, interrupted = record_session(
        backend,
        DISPLAY,
        10,
        control=control,
        on_started=initial.append,
        on_live_started=sources.append if live else None,
        on_progress=batches.append,
    )
    assert backend.called and not interrupted
    assert len(initial) == 1 and initial[0].header.duration == 0
    assert [event.time for event in session.events] == [5]
    assert session.header.duration == 10
    assert tuple(event for batch in batches for event in batch) == session.events
    if live:
        assert sources[0].finished and sources[0]._events is session.events


def test_capture_failure_never_returns_partial_success() -> None:
    with pytest.raises(NativeError, match='capture boundary failed'):
        record_session(RecordingBoundary(fail=True), DISPLAY, 10)


def test_empty_capture_preserves_real_elapsed_duration() -> None:
    class EmptyCapture(RecordingBoundary):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            stop.wait(0.025)

    session, interrupted = record_session(EmptyCapture(), DISPLAY, 25)
    assert not interrupted and not session.events
    assert 20 <= session.header.duration < 1000


def test_processing_delay_does_not_extend_recorded_duration() -> None:
    def slow_progress(events: tuple[Event, ...]) -> None:
        time.sleep(0.06)

    session, _ = record_session(
        RecordingBoundary(), DISPLAY, 10, on_progress=slow_progress
    )
    assert session.header.duration < 50


def test_raw_queue_overflow_stops_capture_and_retains_only_accepted_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import maus.application.recording as recording

    burst_finished = StopEvent()
    control = RecordingControl()
    stop = StopEvent()
    batches: list[tuple[Event, ...]] = []
    sources: list[LiveCapture] = []

    class SmallQueue(Queue[RawMouseEvent | _PauseRequest]):
        def __init__(self, maxsize: int = 0) -> None:
            assert maxsize == 8192
            super().__init__(maxsize=2)

        def get(
            self, block: bool = True, timeout: float | None = None
        ) -> RawMouseEvent | _PauseRequest:
            if block:
                assert burst_finished.wait(2)
            return super().get(block, timeout)

    monkeypatch.setattr(recording, 'Queue', SmallQueue)

    class Burst(RecordingBoundary):
        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            now = int(time.monotonic() * 1000)
            try:
                for x in (-60, -50, -40):
                    emit(RawMouseEvent(x, 50, 'left', 'move', (), now))
            finally:
                burst_finished.set()

    with pytest.raises(NativeError, match='Recording queue overflow'):
        record_session(
            Burst(),
            DISPLAY,
            None,
            control=control,
            stop=stop,
            on_progress=batches.append,
            on_live_started=sources.append,
        )
    assert stop.is_set() and control.snapshot().mode == 'stopped'
    observed = tuple(event for batch in batches for event in batch)
    assert [event.grid.x for event in observed] == [0.4, 0.5]
    assert sources[0].finished and sources[0].published_count == 2
    assert sources[0].prefix(2).read(0) == observed
