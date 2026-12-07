"""Read accepted capture prefixes without copying the authoritative packed store.

Only the recording service writes. Readers hold an explicit delivered-count
watermark, so a faster worker cannot expose future events to a presentation batch.
Rare ordered insertions retain compact position history; no per-event side index
is allocated for ordinary monotonic capture.
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from threading import RLock, get_ident
from typing import overload

from maus.domain.capture import EventPipeline, RawMouseEvent
from maus.domain.packed import PackedEventBuilder, PackedEvents
from maus.domain.session import Event, Header, MausDataMap, Metadata, _integer

MAX_READ = 256


class LiveCapture:
    """Owner-lifetime source; UI consumers use ``prefix(delivered_count)`` only."""

    def __init__(self, pipeline: EventPipeline, initial: MausDataMap) -> None:
        if pipeline.events or initial.events:
            raise ValueError('A live capture source starts before the first event')
        self._lock = RLock()
        self._writer = get_ident()
        self._pipeline: EventPipeline | None = pipeline
        self._events: PackedEventBuilder | PackedEvents = pipeline.events
        self._header, self._metadata = initial.header, initial.metadata
        self._published = 0
        self._insert_serials = array('Q')
        self._insert_positions = array('Q')

    @property
    def header(self) -> Header:
        return self._header

    @property
    def metadata(self) -> Metadata:
        return self._metadata

    @property
    def published_count(self) -> int:
        with self._lock:
            return self._published

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._pipeline is None

    def prefix(self, delivered_count: int) -> LiveCapturePrefix:
        _integer(delivered_count, 'delivered_count')
        with self._lock:
            if delivered_count > self._published:
                raise ValueError('Capture prefix has not been published')
            return LiveCapturePrefix(self, delivered_count)

    def _owner(self) -> EventPipeline:
        if get_ident() != self._writer:
            raise RuntimeError('Only the recording worker may mutate live capture')
        if self._pipeline is None:
            raise RuntimeError('Live capture writer has finished')
        return self._pipeline

    def _process(self, raw: RawMouseEvent) -> Event:
        with self._lock:
            pipeline = self._owner()
            previous = pipeline.events.time_at(-1) if pipeline.events else -1
            event = pipeline.process(raw)
            if event.time < previous:
                # insert_ordered is stable for equal timestamps. The newly
                # inserted event is the last event at this timestamp.
                low, high = 0, len(pipeline.events)
                while low < high:
                    middle = (low + high) // 2
                    if pipeline.events.time_at(middle) <= event.time:
                        low = middle + 1
                    else:
                        high = middle
                self._insert_serials.append(len(pipeline.events))
                self._insert_positions.append(low - 1)
            return event

    def _publish(self) -> None:
        with self._lock:
            self._owner()
            self._published = len(self._events)

    def _snapshot(self, *, timestamp_ms: int | None = None) -> MausDataMap:
        with self._lock:
            session = self._owner().snapshot(timestamp_ms=timestamp_ms)
            # Release the mutable builder/ID table when the final immutable
            # session takes over. Existing prefixes retain their exact semantics.
            if not isinstance(session.events, PackedEvents):
                raise RuntimeError('Capture snapshot must retain packed storage')
            self._events = session.events
            self._pipeline = None
            return session

    def _close(self) -> None:
        with self._lock:
            if get_ident() != self._writer:
                raise RuntimeError('Only the recording worker may close live capture')
            self._pipeline = None

    def _index(self, index: int, count: int) -> int:
        if index < 0:
            index += count
        if not 0 <= index < count:
            raise IndexError('Event index is outside the accepted capture prefix')
        for entry in range(
            bisect_right(self._insert_serials, count), len(self._insert_serials)
        ):
            if self._insert_positions[entry] <= index:
                index += 1
        return index

    def _time(self, index: int, count: int) -> int:
        actual = self._index(index, count)
        # Both mutable/final packed sources expose the allocation-free time API.
        return self._events.time_at(actual)


@dataclass(frozen=True, slots=True)
class LiveCapturePrefix(Sequence[Event]):
    _source: LiveCapture
    _count: int

    def __len__(self) -> int:
        return self._count

    @property
    def duration_ms(self) -> int:
        return self.time_at(-1) if self._count else 0

    def time_at(self, index: int) -> int:
        with self._source._lock:
            return self._source._time(index, self._count)

    def read(self, start: int, limit: int = MAX_READ) -> tuple[Event, ...]:
        _integer(start, 'start')
        _integer(limit, 'limit')
        if limit > MAX_READ:
            raise ValueError(f'Live capture reads are bounded to {MAX_READ} events')
        if start > self._count:
            raise IndexError('Read starts outside the accepted capture prefix')
        with self._source._lock:
            return tuple(
                self._source._events[self._source._index(i, self._count)]
                for i in range(start, min(self._count, start + limit))
            )

    def bounds(self, start_ms: int, end_ms: int) -> tuple[int, int]:
        """Inclusive time interval as indices; no event list is materialized."""
        _integer(start_ms, 'start_ms')
        _integer(end_ms, 'end_ms')
        if end_ms < start_ms:
            raise ValueError('Capture time range is reversed')
        with self._source._lock:
            times = _Times(self)
            return bisect_left(times, start_ms), bisect_right(times, end_ms)

    def reordered_since(self, previous_count: int) -> bool:
        _integer(previous_count, 'previous_count')
        if previous_count > self._count:
            raise ValueError('Previous capture count exceeds this prefix')
        with self._source._lock:
            serials = self._source._insert_serials
            return bisect_right(serials, previous_count) < bisect_right(
                serials, self._count
            )

    @overload
    def __getitem__(self, index: int) -> Event: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[Event, ...]: ...

    def __getitem__(self, index: int | slice) -> Event | tuple[Event, ...]:
        if isinstance(index, slice):
            indices = range(*index.indices(self._count))
            if len(indices) > MAX_READ:
                raise ValueError(
                    f'Live capture slices are bounded to {MAX_READ} events'
                )
            with self._source._lock:
                return tuple(self[i] for i in indices)
        with self._source._lock:
            return self._source._events[self._source._index(index, self._count)]


class _Times(Sequence[int]):
    def __init__(self, prefix: LiveCapturePrefix) -> None:
        self.prefix = prefix

    def __len__(self) -> int:
        return len(self.prefix)

    @overload
    def __getitem__(self, index: int) -> int: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[int, ...]: ...

    def __getitem__(self, index: int | slice) -> int | tuple[int, ...]:
        if isinstance(index, slice):
            return tuple(event.time for event in self.prefix[index])
        return self.prefix.time_at(index)
