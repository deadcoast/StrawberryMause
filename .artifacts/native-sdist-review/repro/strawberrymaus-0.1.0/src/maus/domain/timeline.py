"""Reversible timeline commands operating on immutable, portable sessions."""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace

from .session import MAX_INTEGER, Action, Event, Grid, MausDataMap, Metadata, _integer


@dataclass(frozen=True, slots=True)
class Edit:
    before: MausDataMap
    after: MausDataMap
    selection_before: frozenset[str]
    selection_after: frozenset[str]
    description: str


class TimelineEditor:
    """Each accepted command is one undo step; failed commands have no effects.

    Loaded simultaneous events are preserved. New editing collisions advance the
    affected nodes by the smallest available positive millisecond, with warnings.
    Snapping uses nearest intervals, rounding exact half intervals upward.
    """

    def __init__(self, session: MausDataMap, history_limit: int = 100) -> None:
        _integer(history_limit, 'history_limit', 1)
        self.session = session
        self.selection: frozenset[str] = frozenset()
        self.warnings: tuple[str, ...] = ()
        self.history_limit = history_limit
        self._saved: MausDataMap | None = session
        self._undo: list[Edit] = []
        self._redo: list[Edit] = []

    @property
    def dirty(self) -> bool:
        return self.session != self._saved

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def mark_saved(self) -> None:
        self._saved = self.session

    def load(self, session: MausDataMap, *, saved: bool = True) -> None:
        self.session = session
        self.selection = frozenset()
        self.warnings = ()
        self._undo.clear()
        self._redo.clear()
        self._saved = session if saved else None

    def _chosen(self, identifiers: Iterable[str]) -> tuple[Event, ...]:
        ids = frozenset(identifiers)
        available = {event.id for event in self.session.events}
        if missing := ids - available:
            raise ValueError('Unknown event IDs: ' + ', '.join(sorted(missing)))
        return tuple(event for event in self.session.events if event.id in ids)

    def select(self, identifiers: Iterable[str]) -> None:
        self.selection = frozenset(event.id for event in self._chosen(identifiers))

    def _commit(
        self,
        proposed: Iterable[Event],
        description: str,
        *,
        changed: frozenset[str] = frozenset(),
        metadata: Metadata | None = None,
        duration: int | None = None,
    ) -> None:
        events = list(proposed)
        occupied = {event.time for event in events if event.id not in changed}
        warnings: list[str] = []
        adjusted: list[Event] = []
        for event in sorted(events, key=lambda value: value.time):
            if event.id in changed:
                position = event.time
                while position in occupied:
                    position += 1
                if position != event.time:
                    warnings.append(
                        f'Event {event.id} moved from {event.time} to '
                        f'{position} ms to avoid a collision.'
                    )
                    event = replace(event, time=position)
                occupied.add(event.time)
            adjusted.append(event)
        adjusted.sort(key=lambda value: value.time)
        end = self.session.header.duration if duration is None else duration
        end = max(end, max((e.time for e in adjusted), default=0))
        candidate = replace(
            self.session,
            header=replace(
                self.session.header,
                duration=end,
                checksum=self.session.header.checksum
                if tuple(adjusted) == self.session.events
                else None,
            ),
            events=tuple(adjusted),
            metadata=metadata if metadata is not None else self.session.metadata,
        )
        self.apply_session(candidate, description)
        self.warnings = tuple(warnings)

    def apply_session(
        self, candidate: MausDataMap, description: str = 'Apply transformation'
    ) -> None:
        """Accept an exact validated proposal as one reversible editor command."""
        if not isinstance(candidate, MausDataMap):
            raise ValueError('A transformation must return a validated session')
        candidate.__post_init__()
        if candidate == self.session:
            return
        selection_after = self.selection & {e.id for e in candidate.events}
        edit = Edit(
            self.session, candidate, self.selection, selection_after, description
        )
        self._undo.append(edit)
        self._undo = self._undo[-self.history_limit :]
        self._redo.clear()
        self.session = candidate
        self.selection = selection_after
        self.warnings = ()

    def insert(self, event: Event) -> None:
        if any(e.id == event.id for e in self.session.events):
            raise ValueError(f'Duplicate event ID: {event.id}')
        self._commit(
            (*self.session.events, event), 'Insert event', changed=frozenset({event.id})
        )

    def update(
        self,
        identifier: str,
        *,
        time: int | None = None,
        grid: Grid | None = None,
        action: Action | None = None,
    ) -> None:
        original = self._chosen([identifier])[0]
        event = replace(
            original,
            time=original.time if time is None else time,
            grid=original.grid if grid is None else grid,
            action=original.action if action is None else action,
        )
        self._commit(
            (event if e.id == identifier else e for e in self.session.events),
            'Edit event',
            changed=frozenset({identifier})
            if event.time != original.time
            else frozenset(),
        )

    def delete(self, identifiers: Iterable[str]) -> None:
        selected = {event.id for event in self._chosen(identifiers)}
        self._commit(
            (event for event in self.session.events if event.id not in selected),
            'Delete events',
        )

    def _replace_times(self, times: dict[str, int], description: str) -> None:
        self._commit(
            (
                replace(event, time=times[event.id]) if event.id in times else event
                for event in self.session.events
            ),
            description,
            changed=frozenset(times),
        )

    def shift(
        self, identifiers: Iterable[str], offset_ms: int, *, snap_ms: int = 0
    ) -> None:
        _integer(offset_ms, 'offset_ms', -MAX_INTEGER)
        _integer(snap_ms, 'snap_ms')
        times = {}
        for event in self._chosen(identifiers):
            position = event.time + offset_ms
            _integer(position, 'shifted time')
            if snap_ms:
                position = ((2 * position + snap_ms) // (2 * snap_ms)) * snap_ms
            times[event.id] = position
        self._replace_times(times, 'Shift events')

    def scale(
        self,
        identifiers: Iterable[str],
        factor: float,
        *,
        anchor_ms: int | None = None,
    ) -> None:
        if type(factor) not in (float, int) or not math.isfinite(factor) or factor <= 0:
            raise ValueError('Time scale must be a finite positive number')
        chosen = self._chosen(identifiers)
        if not chosen:
            return
        anchor = chosen[0].time if anchor_ms is None else anchor_ms
        _integer(anchor, 'anchor_ms')
        times = {}
        for event in chosen:
            value = anchor + (event.time - anchor) * factor
            if not math.isfinite(value) or not 0 <= value <= MAX_INTEGER:
                raise ValueError('Scaled time lies outside the portable range')
            times[event.id] = math.floor(value + 0.5)
        self._replace_times(times, 'Scale event times')

    def space(self, identifiers: Iterable[str], interval_ms: int) -> None:
        _integer(interval_ms, 'interval_ms', 1)
        chosen = self._chosen(identifiers)
        if chosen:
            self._replace_times(
                {
                    event.id: chosen[0].time + i * interval_ms
                    for i, event in enumerate(chosen)
                },
                'Space events evenly',
            )

    def merge(
        self, other: MausDataMap, *, offset_ms: int | None = None
    ) -> dict[str, str]:
        """Merge and return incoming-to-result IDs for gesture provenance."""
        offset = self.session.header.duration if offset_ms is None else offset_ms
        _integer(offset, 'offset_ms', -MAX_INTEGER)
        used = {event.id for event in self.session.events}
        incoming = []
        id_map: dict[str, str] = {}
        for event in other.events:
            identifier = event.id
            if identifier in used:
                identifier = str(uuid.uuid4())
            used.add(identifier)
            id_map[event.id] = identifier
            incoming.append(replace(event, id=identifier, time=event.time + offset))
        tags = tuple(dict.fromkeys((*self.session.metadata.tags, *other.metadata.tags)))
        self._commit(
            (*self.session.events, *incoming),
            'Merge sessions',
            changed=frozenset(event.id for event in incoming),
            metadata=replace(self.session.metadata, tags=tags),
            duration=max(self.session.header.duration, other.header.duration + offset),
        )
        return id_map

    def set_metadata(self, metadata: Metadata) -> None:
        self._commit(self.session.events, 'Edit session metadata', metadata=metadata)

    def undo(self) -> None:
        if self._undo:
            edit = self._undo.pop()
            self._redo.append(edit)
            self.session, self.selection = edit.before, edit.selection_before
            self.warnings = ()

    def redo(self) -> None:
        if self._redo:
            edit = self._redo.pop()
            self._undo.append(edit)
            self.session, self.selection = edit.after, edit.selection_after
            self.warnings = ()

    def diagnostics(self) -> tuple[str, ...]:
        issues = []
        held: set[str] = set()
        for event in self.session.events:
            kind, button = event.action.type, event.action.button
            if kind == 'click':
                if button in held:
                    issues.append(f'Overlapping {button} press at {event.time} ms.')
                held.add(button)
            elif kind == 'drag' and button not in held:
                issues.append(
                    f'{button} drag without a preceding press at {event.time} ms.'
                )
            elif kind == 'release':
                if button not in held:
                    issues.append(
                        f'{button} release without a press at {event.time} ms.'
                    )
                held.discard(button)
            elif kind == 'move' and held:
                issues.append(f'Free move during held mouse input at {event.time} ms.')
        if held:
            issues.append(
                'Unreleased buttons at session end: ' + ', '.join(sorted(held))
            )
        return tuple(issues)
