"""Compact accepted-event collection shared by explicit recovery readers."""

from __future__ import annotations

from heapq import merge

from maus.domain.packed import IdentifierSet, PackedEventBuilder, PackedEvents
from maus.domain.session import Event


class RecoveryEvents:
    """One-shot recovery collector with bounded sorting runs for damaged ordering.

    Call snapshot exactly once after accepting all events; finalization consumes
    duplicate tracking for unordered input. This is not an editable event store.
    """

    def __init__(self) -> None:
        self._ordered: PackedEventBuilder | None = PackedEventBuilder()
        self._ids: IdentifierSet | None = None
        self._runs: list[PackedEvents] = []
        self._tail: list[Event] = []

    def __contains__(self, identifier: str) -> bool:
        if self._ordered is not None:
            return self._ordered.index_for_id(identifier) is not None
        assert self._ids is not None
        return identifier in self._ids

    def append(self, event: Event) -> None:
        ordered = self._ordered
        if ordered is not None:
            if not ordered or event.time >= ordered.time_at(-1):
                ordered.append(event)
                return
            self._runs.append(ordered.snapshot())
            self._ids = IdentifierSet()
            for existing in ordered:
                self._ids.add(existing.id)
            self._ordered = None
        assert self._ids is not None
        self._ids.add(event.id)
        self._tail.append(event)
        if len(self._tail) >= 4096:
            self._flush_tail()

    def _flush_tail(self) -> None:
        if self._tail:
            self._tail.sort(key=lambda event: event.time)
            self._runs.append(PackedEvents(self._tail))
            self._tail.clear()

    def snapshot(self) -> PackedEvents:
        if self._ordered is not None:
            return self._ordered.snapshot()
        self._flush_tail()
        self._ids = None
        # Both local sort and heap merge preserve original order at equal times.
        # Retain packed runs and a bounded sorting tail, never an all-event fallback
        # list or a full rebuild for every out-of-order row.
        return PackedEvents(merge(*self._runs, key=lambda event: event.time))
