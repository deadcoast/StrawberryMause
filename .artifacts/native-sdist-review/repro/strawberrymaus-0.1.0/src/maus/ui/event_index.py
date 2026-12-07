"""Lazy timeline lookups share packed sessions instead of duplicating event objects."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import overload

from maus.domain.packed import PackedEventBuilder, PackedEvents
from maus.domain.session import Event


class EventLookup(Mapping[str, Event]):
    def __init__(self, events: Sequence[Event]) -> None:
        self.events = events
        self._indices = (
            None
            if isinstance(events, (PackedEvents, PackedEventBuilder))
            else {event.id: index for index, event in enumerate(events)}
        )

    def index(self, identifier: str) -> int:
        if isinstance(self.events, (PackedEvents, PackedEventBuilder)):
            index = self.events.index_for_id(identifier)
            if index is None:
                raise KeyError(identifier)
            return index
        assert self._indices is not None
        return self._indices[identifier]

    def __contains__(self, identifier: object) -> bool:
        if not isinstance(identifier, str):
            return False
        try:
            self.index(identifier)
            return True
        except KeyError:
            return False

    def __getitem__(self, identifier: str) -> Event:
        return self.events[self.index(identifier)]

    def __iter__(self) -> Iterator[str]:
        return (event.id for event in self.events)

    def __len__(self) -> int:
        return len(self.events)


class EventTimes(Sequence[int]):
    def __init__(self, events: Sequence[Event]) -> None:
        self.events = events

    @overload
    def __getitem__(self, index: int) -> int: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[int, ...]: ...

    def __getitem__(self, index: int | slice) -> int | tuple[int, ...]:
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        if isinstance(self.events, (PackedEvents, PackedEventBuilder)):
            return self.events.time_at(index)
        return self.events[index].time

    def __len__(self) -> int:
        return len(self.events)
