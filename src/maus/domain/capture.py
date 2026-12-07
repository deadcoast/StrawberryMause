from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from maus.domain.geometry import (
    ScreenSpec,
    map_timestamp_to_timeline,
    pixel_to_normalized,
)
from maus.domain.packed import PackedEventBuilder
from maus.domain.session import (
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    _integer,
)


@dataclass(frozen=True, slots=True)
class RawMouseEvent:
    x: float
    y: float
    button: str
    type: str
    modifiers: tuple[str, ...]
    timestamp_ms: int

    def __post_init__(self) -> None:
        object.__setattr__(self, 'modifiers', tuple(self.modifiers))


class EventPipeline:
    """Capture timestamps and clock use the same monotonic millisecond epoch."""

    def __init__(
        self,
        screen: ScreenSpec,
        grid_size: int = 100,
        time_scale: float = 1.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        start_ms: int | None = None,
    ) -> None:
        _integer(grid_size, 'grid_size', 1)
        self.screen = screen
        self.grid_size = grid_size
        self.time_scale = time_scale
        self.clock = clock
        self.start_ms = int(clock() * 1000) if start_ms is None else start_ms
        map_timestamp_to_timeline(self.start_ms, self.start_ms, time_scale)
        self.created = datetime.now(UTC).isoformat()
        self.events = PackedEventBuilder()

    def process(self, raw: RawMouseEvent) -> Event:
        if not self.screen.contains(raw.x, raw.y):
            raise ValueError('Mouse event is outside the selected display')
        xn, yn = pixel_to_normalized(raw.x, raw.y, self.screen)
        tpos = map_timestamp_to_timeline(
            raw.timestamp_ms, self.start_ms, self.time_scale
        )
        event = Event(
            id=str(uuid.uuid4()),
            time=int(tpos),
            grid=Grid(xn, yn),
            action=Action(raw.type, raw.button, raw.modifiers),
        )
        self.events.insert_ordered(event)
        return event

    def snapshot(self, *, timestamp_ms: int | None = None) -> MausDataMap:
        """Use an explicit millisecond boundary without converting through seconds."""
        now = int(self.clock() * 1000) if timestamp_ms is None else timestamp_ms
        elapsed = int(map_timestamp_to_timeline(now, self.start_ms, self.time_scale))
        duration = max(elapsed, self.events.time_at(-1) if self.events else 0)
        header = Header(
            version='1.0',
            created=self.created,
            duration=duration,
            resolution=(self.screen.width, self.screen.height),
            origin=(self.screen.origin_x, self.screen.origin_y),
        )
        return MausDataMap(
            header, self.events.snapshot(), Metadata((), '', 'system_user')
        )
