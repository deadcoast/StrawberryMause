"""Recording pause state; commands and native events share one ordered queue.

Pause becomes effective after all observed buttons are released. Resume also
waits for releases, so gestures begun during a pause cannot leak into the saved
timeline. No mouse events are manufactured. The capture duration limit remains
wall time; only effective paused intervals are removed from saved timestamps.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock

from maus.domain.capture import RawMouseEvent
from maus.domain.session import Event


@dataclass(frozen=True, slots=True)
class RecordingState:
    mode: str
    paused_ms: int
    diagnostics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _PauseRequest:
    timestamp_ms: int
    paused: bool


class RecordingControl:
    """Thread-safe pause/resume requests for one recording session.

    ``snapshot`` reports applied worker state, including pending gesture
    boundaries. Create a fresh control per recording. An injected clock must
    share the native event clock's monotonic epoch.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = RLock()
        self._sink: Callable[[_PauseRequest], None] | None = None
        self._requests: list[_PauseRequest] = []
        self._used = False
        self._start_ms = int(clock() * 1000)
        self._last_ms = self._start_ms
        self._end_ms: int | None = None
        self._pause_start: int | None = None
        self._intervals: list[tuple[int, int]] = []
        self._paused = False
        self._held: set[str] = set()
        self._recorded_held: set[str] = set()
        self._diagnostics: list[str] = []

    def pause(self) -> None:
        self._request(True)

    def resume(self) -> None:
        self._request(False)

    def _request(self, paused: bool) -> None:
        with self._lock:
            if self._end_ms is not None:
                return
            request = _PauseRequest(int(self._clock() * 1000), paused)
            if self._sink is None:
                self._requests.append(request)
            else:
                self._sink(request)

    def snapshot(self) -> RecordingState:
        with self._lock:
            if self._end_ms is not None:
                mode = 'stopped'
            elif self._pause_start is not None:
                mode = 'paused' if self._paused else 'resume_pending'
            else:
                mode = 'pause_pending' if self._paused else 'recording'
            now = self._end_ms
            if now is None:
                now = int(self._clock() * 1000)
            return RecordingState(mode, self._excluded(now), tuple(self._diagnostics))

    def _bind(self, sink: Callable[[_PauseRequest], None]) -> None:
        with self._lock:
            if self._used:
                raise ValueError('Create a fresh RecordingControl for each recording')
            self._used = True
            self._start_ms = int(self._clock() * 1000)
            self._last_ms = self._start_ms
            self._sink = sink
            for request in self._requests:
                sink(request)
            self._requests.clear()

    def _apply(self, request: _PauseRequest) -> None:
        with self._lock:
            self._paused = request.paused
            self._settle(max(request.timestamp_ms, self._last_ms))

    def _settle(self, timestamp: int) -> None:
        self._last_ms = max(self._last_ms, timestamp)
        if self._held:
            return
        if self._paused and self._pause_start is None:
            self._pause_start = self._last_ms
        elif not self._paused and self._pause_start is not None:
            self._intervals.append((self._pause_start, self._last_ms))
            self._pause_start = None

    def _observe(self, raw: RawMouseEvent) -> bool:
        with self._lock:
            include = self._pause_start is None
            if raw.type in ('click', 'drag'):
                self._held.add(raw.button)
            elif raw.type == 'release':
                self._held.discard(raw.button)
            self._settle(raw.timestamp_ms)
            return include

    def _recorded(self, event: Event) -> None:
        with self._lock:
            action = event.action
            if action.type == 'drag' and action.button not in self._recorded_held:
                self._warn(f'Incomplete {action.button} gesture: drag without press')
            if action.type in ('click', 'drag'):
                self._recorded_held.add(action.button)
            elif action.type == 'release':
                if action.button not in self._recorded_held:
                    self._warn(
                        f'Incomplete {action.button} gesture: release without press'
                    )
                self._recorded_held.discard(action.button)

    def _omitted(self, raw: RawMouseEvent) -> None:
        with self._lock:
            if raw.type == 'release' and raw.button in self._recorded_held:
                self._warn(f'Incomplete {raw.button} gesture: release was filtered')
                self._recorded_held.discard(raw.button)

    def _warn(self, message: str) -> None:
        if message not in self._diagnostics:
            self._diagnostics.append(message)

    def _excluded(self, timestamp: int) -> int:
        excluded = sum(
            max(0, min(timestamp, end) - start) for start, end in self._intervals
        )
        if self._pause_start is not None:
            excluded += max(0, timestamp - self._pause_start)
        return excluded

    def _timeline_ms(self, timestamp: int) -> int:
        with self._lock:
            return timestamp - self._excluded(timestamp)

    def _finish(self, timestamp: int) -> None:
        with self._lock:
            self._end_ms = max(self._start_ms, timestamp)
            self._sink = None
            if self._pause_start is not None:
                self._intervals.append((self._pause_start, self._end_ms))
                self._pause_start = None
            for button in sorted(self._recorded_held):
                self._warn(f'Incomplete {button} gesture: no recorded release')
