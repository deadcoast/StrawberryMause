from __future__ import annotations

from collections.abc import Callable
from threading import Event as StopEvent

import pytest

from maus.application.recording import (
    RecordingControl,
    RecordingState,
    record_session,
)
from maus.cli import DryRunBackend
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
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

    session, _ = record_session(
        ScriptedCapture(script), DISPLAY, None, control=control
    )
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
