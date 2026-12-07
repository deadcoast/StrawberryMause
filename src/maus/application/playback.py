"""Absolute-deadline playback with explicit range and owned-input semantics.

Events at both range boundaries are included. A loop has the selected range's
duration divided by speed, with no added gap; input is released between loops.
When a range begins inside a held gesture, its button state is reconstructed by
pressing at the last recorded position before the range, with that position's
modifiers. These reconstructed presses count as dispatched events. Source events
remain immutable. Standalone releases remain position-only at the native layer.

The caller owns the worker thread and supplies a fresh control for each run.
Never reset stop inside run: a stop requested before worker startup stays set.
With injected time, the engine and control must use the same monotonic clock.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import chain
from threading import Event as ThreadEvent
from threading import Lock
from typing import Literal

from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, MausDataMap, _integer
from maus.platforms.base import NativeBackend


@dataclass(frozen=True, slots=True)
class PlaybackOptions:
    speed: float = 1.0
    start_ms: int = 0
    end_ms: int | None = None
    loop: bool = False

    def __post_init__(self) -> None:
        try:
            valid_speed = (
                type(self.speed) in (int, float)
                and math.isfinite(self.speed)
                and self.speed > 0
            )
        except OverflowError:
            valid_speed = False
        if not valid_speed:
            raise ValueError('Playback speed must be a finite positive number')
        _integer(self.start_ms, 'start_ms')
        if self.end_ms is not None:
            _integer(self.end_ms, 'end_ms')
            if self.end_ms < self.start_ms:
                raise ValueError('Playback end cannot precede start')
        if type(self.loop) is not bool:
            raise ValueError('Playback loop must be a boolean')


@dataclass(frozen=True, slots=True)
class PlaybackResult:
    status: Literal['completed', 'stopped']
    events_dispatched: int
    loops_completed: int
    position_ms: int


class PlaybackControl:
    """Thread-safe pause and permanent stop signals for one playback run."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._stop = ThreadEvent()
        self._paused_at: float | None = None
        self._paused_seconds = 0.0

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused_at is not None

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def pause(self) -> None:
        with self._lock:
            if not self._stop.is_set() and self._paused_at is None:
                self._paused_at = self._clock()

    def resume(self) -> None:
        with self._lock:
            if self._paused_at is not None:
                self._paused_seconds += self._clock() - self._paused_at
                self._paused_at = None

    def stop(self) -> None:
        with self._lock:
            self._stop.set()

    def _snapshot(self) -> tuple[bool, bool, float]:
        with self._lock:
            paused = self._paused_at is not None
            total = self._paused_seconds
            if self._paused_at is not None:
                total += self._clock() - self._paused_at
            return self._stop.is_set(), paused, total

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)


@dataclass(frozen=True, slots=True)
class _EventRange:
    """Repeatable ordinal view; retain the immutable source, not decoded nodes."""

    source: Sequence[Event]
    indices: range

    def __len__(self) -> int:
        return len(self.indices)

    def __iter__(self) -> Iterator[Event]:
        for index in self.indices:
            yield self.source[index]


class PlaybackEngine:
    """A synchronous worker; native dispatch and callbacks run on its thread."""

    def __init__(
        self,
        backend: NativeBackend,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], None] | None = None,
    ) -> None:
        self._backend = backend
        self._clock = clock
        self._wait = wait

    @staticmethod
    def _prepare(
        session: MausDataMap, options: PlaybackOptions
    ) -> tuple[int, tuple[Event, ...], _EventRange]:
        if not isinstance(session, MausDataMap) or not isinstance(
            options, PlaybackOptions
        ):
            raise ValueError('Playback requires a validated session and options')
        options.__post_init__()
        session.__post_init__()
        end = session.header.duration if options.end_ms is None else options.end_ms
        if options.start_ms > end or end > session.header.duration:
            raise ValueError('Playback range must stay inside the session duration')
        seconds = (end - options.start_ms) / 1000 / options.speed
        if not math.isfinite(seconds) or (options.loop and seconds <= 0):
            raise ValueError('Playback range must have a finite positive loop duration')
        held: set[str] = set()
        initial_held: tuple[str, ...] = ()
        previous: Event | None = None
        initial_position: Event | None = None
        captured_boundary = False
        source = session.events
        count = len(source)
        selected_start = selected_end = count
        for index, event in enumerate(source):
            if event.time >= options.start_ms and not captured_boundary:
                initial_position = previous
                initial_held = tuple(sorted(held))
                captured_boundary = True
            if options.start_ms <= event.time <= end:
                if selected_start == count:
                    selected_start = index
                selected_end = index + 1
            action = event.action
            if action.type == 'move' and held:
                raise ValueError('Free move cannot occur while a mouse button is held')
            if action.type in ('click', 'drag'):
                held.add(action.button)
            elif action.type == 'release':
                held.discard(action.button)
            previous = event
        # If no event reaches the selected start, the final known state still
        # defines a held gesture during the selected trailing silence.
        if not captured_boundary:
            initial_position = previous
            initial_held = tuple(sorted(held))
        reconstructed = ()
        if initial_position is not None:
            reconstructed = tuple(
                Event(
                    f'{initial_position.id}:range-start:{button}',
                    options.start_ms,
                    initial_position.grid,
                    Action('click', button, initial_position.action.modifiers),
                )
                for button in initial_held
            )
        selected = _EventRange(source, range(selected_start, selected_end))
        return end, reconstructed, selected

    def run(
        self,
        session: MausDataMap,
        options: PlaybackOptions,
        control: PlaybackControl,
        on_progress: Callable[[int], None] | None = None,
        *,
        screen: ScreenSpec | None = None,
    ) -> PlaybackResult:
        """Validate completely before any native operation, including cleanup.

        Progress reports absolute recorded milliseconds, frozen during pause.
        Errors propagate after releasing owned input. Cleanup failure annotates
        an existing error, preserving the original partial-dispatch exception.
        """
        end, reconstructed, selected = self._prepare(session, options)
        if not isinstance(control, PlaybackControl):
            raise ValueError('Playback requires a PlaybackControl')
        if on_progress is not None and not callable(on_progress):
            raise ValueError('Playback progress must be callable')
        if screen is None:
            screen = ScreenSpec(*session.header.resolution, *session.header.origin)
        if not isinstance(screen, ScreenSpec):
            raise ValueError('Playback target requires a ScreenSpec')
        origin = self._clock()
        if not math.isfinite(origin):
            raise ValueError('Playback clock must be finite and monotonic')
        paused_at_origin = control._snapshot()[2]
        wait = self._wait or control._wait
        duration = (end - options.start_ms) / 1000 / options.speed
        dispatched = 0
        loops_completed = 0
        position = options.start_ms
        last_progress: int | None = None

        def wait_until(deadline: float, cycle_start: float) -> bool:
            nonlocal position, last_progress
            while True:
                stopped, paused, paused_seconds = control._snapshot()
                elapsed = self._clock() - origin - (paused_seconds - paused_at_origin)
                position = min(
                    end,
                    options.start_ms
                    + int(
                        max(0.0, elapsed - cycle_start) * options.speed * 1000 + 1e-7
                    ),
                )
                if stopped or self._backend.stop_requested():
                    return False
                if on_progress is not None and position != last_progress:
                    on_progress(position)
                    last_progress = position
                    stopped, paused, paused_seconds = control._snapshot()
                    if stopped:
                        return False
                    elapsed = (
                        self._clock() - origin - (paused_seconds - paused_at_origin)
                    )
                if not paused and elapsed + 1e-12 >= deadline:
                    return True
                remaining = 0.01 if paused else min(0.01, max(0.0, deadline - elapsed))
                wait(remaining)

        def schedule() -> PlaybackResult:
            nonlocal dispatched, loops_completed
            while True:
                cycle_start = loops_completed * duration
                for event in chain(reconstructed, selected):
                    deadline = (
                        cycle_start
                        + (event.time - options.start_ms) / 1000 / options.speed
                    )
                    if not wait_until(deadline, cycle_start):
                        return PlaybackResult(
                            'stopped', dispatched, loops_completed, position
                        )
                    self._backend.dispatch(event, screen)
                    dispatched += 1
                if not wait_until(cycle_start + duration, cycle_start):
                    return PlaybackResult(
                        'stopped', dispatched, loops_completed, position
                    )
                loops_completed += 1
                if not options.loop:
                    return PlaybackResult('completed', dispatched, loops_completed, end)
                self._backend.release_all()

        try:
            result = schedule()
        except BaseException as error:
            try:
                self._backend.release_all()
            except BaseException as cleanup_error:
                error.add_note(f'Owned-input cleanup also failed: {cleanup_error!r}')
            raise
        self._backend.release_all()
        return result
