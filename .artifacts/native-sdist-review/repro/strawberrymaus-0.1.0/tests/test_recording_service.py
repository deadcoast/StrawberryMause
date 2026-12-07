from __future__ import annotations

import time
from collections.abc import Callable
from threading import Event as StopEvent

import pytest

from maus.application.recording import record_session
from maus.cli import DryRunBackend
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Event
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
