"""Toolkit-independent, forward-only scene sampling for MP4 reference canvases."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Event as StopEvent

from maus.application.video import _check_stop
from maus.domain.session import Event, MausDataMap, _integer


@dataclass(frozen=True, slots=True)
class VideoScene:
    timestamp_ms: int
    trail: tuple[Event, ...]
    rings: tuple[Event, ...]
    last: Event | None
    held: frozenset[str]
    caption: str
    footer: str


class VideoSceneBuilder:
    """Consume every transition; bound only the 1024 trail and 64 ring samples.

    Source coordinates, actions and modifiers are never interpolated. Scene
    snapshots remain immutable while the next sample advances the iterator.
    """

    def __init__(self, session: MausDataMap) -> None:
        self._events = iter(session.events)
        self._next = next(self._events, None)
        self._last: Event | None = None
        self._trail: deque[Event] = deque(maxlen=1024)
        self._rings: deque[Event] = deque(maxlen=64)
        self._held: set[str] = set()
        self._time = -1

    def advance(
        self, timestamp_ms: int, *, stop: StopEvent | None = None
    ) -> VideoScene:
        _integer(timestamp_ms, 'video timestamp')
        if timestamp_ms < self._time:
            raise ValueError('Video frame times must be nondecreasing')
        if stop is not None:
            _check_stop(stop)
        self._time = timestamp_ms
        while self._next is not None and self._next.time <= timestamp_ms:
            if stop is not None:
                _check_stop(stop)
            event = self._next
            self._last = event
            self._trail.append(event)
            if event.action.type in ('click', 'drag'):
                self._held.add(event.action.button)
            elif event.action.type == 'release':
                self._held.discard(event.action.button)
            if event.action.type in ('click', 'release'):
                self._rings.append(event)
            self._next = next(self._events, None)
        while self._trail and self._trail[0].time < timestamp_ms - 1000:
            self._trail.popleft()
        while self._rings and self._rings[0].time < timestamp_ms - 350:
            self._rings.popleft()
        state = ' + '.join(sorted(self._held)) or 'no button held'
        modifiers = '+'.join(self._last.action.modifiers) if self._last else ''
        return VideoScene(
            timestamp_ms,
            tuple(self._trail),
            tuple(self._rings),
            self._last,
            frozenset(self._held),
            'StrawberryMaus · mouse activity · reference canvas',
            f'{timestamp_ms / 1000:.3f}s · {state}'
            + (f' · {modifiers}' if modifiers else ''),
        )
