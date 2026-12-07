"""Reversible timeline commands operating on immutable, portable sessions."""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from .packed import IdentifierSet, PackedEventBuilder, PackedEvents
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
        source = self.session.events
        if isinstance(source, (PackedEvents, PackedEventBuilder)):
            indices = {
                identifier: source.index_for_id(identifier) for identifier in ids
            }
            missing = {
                identifier for identifier, index in indices.items() if index is None
            }
            if missing:
                raise ValueError('Unknown event IDs: ' + ', '.join(sorted(missing)))
            return tuple(
                source[index]
                for index in sorted(
                    index for index in indices.values() if index is not None
                )
            )
        chosen = tuple(event for event in source if event.id in ids)
        if missing := ids - {event.id for event in chosen}:
            raise ValueError('Unknown event IDs: ' + ', '.join(sorted(missing)))
        return chosen

    def select(self, identifiers: Iterable[str]) -> None:
        self.selection = frozenset(event.id for event in self._chosen(identifiers))

    def _commit(
        self,
        proposed: Iterable[Event],
        description: str,
        *,
        changes: Iterable[Event] = (),
        changes_ordered: bool = False,
        metadata: Metadata | None = None,
        duration: int | None = None,
    ) -> None:
        # Unchanged events retain their source order, including simultaneous
        # loaded events. Merge only the changed nodes into this ordered stream;
        # no full Event graph or per-event timestamp set is retained.
        unchanged = iter(proposed)
        pending = next(unchanged, None)
        builder = PackedEventBuilder()
        warnings: list[str] = []
        changed = (
            changes
            if changes_ordered
            else sorted(changes, key=lambda value: value.time)
        )
        for event in changed:
            position = max(event.time, builder.time_at(-1) + 1 if builder else 0)
            while pending is not None and pending.time <= position:
                if pending.time == position:
                    position += 1
                builder.append(pending)
                pending = next(unchanged, None)
            if position != event.time:
                warnings.append(
                    f'Event {event.id} moved from {event.time} to '
                    f'{position} ms to avoid a collision.'
                )
                event = replace(event, time=position)
            builder.append(event)
        while pending is not None:
            builder.append(pending)
            pending = next(unchanged, None)
        events = builder.snapshot()
        end = self.session.header.duration if duration is None else duration
        end = max(end, events.time_at(-1) if events else 0)
        candidate = replace(
            self.session,
            header=replace(
                self.session.header,
                duration=end,
                checksum=self.session.header.checksum
                if events == self.session.events
                else None,
            ),
            events=events,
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
        selection_after = frozenset(
            identifier
            for identifier in self.selection
            if self._contains(candidate.events, identifier)
        )
        edit = Edit(
            self.session, candidate, self.selection, selection_after, description
        )
        self._undo.append(edit)
        self._undo = self._undo[-self.history_limit :]
        self._redo.clear()
        self.session = candidate
        self.selection = selection_after
        self.warnings = ()

    @staticmethod
    def _contains(events: Sequence[Event], identifier: str) -> bool:
        if isinstance(events, (PackedEvents, PackedEventBuilder)):
            return events.index_for_id(identifier) is not None
        return any(event.id == identifier for event in events)

    def insert(self, event: Event) -> None:
        if self._contains(self.session.events, event.id):
            raise ValueError(f'Duplicate event ID: {event.id}')
        self._commit(self.session.events, 'Insert event', changes=(event,))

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
        if event == original:
            return
        source = self.session.events
        if event.time == original.time:
            if isinstance(source, PackedEvents):
                index = source.index_for_id(identifier)
                assert index is not None
                events = source.replace_at({index: event})
                self.apply_session(
                    replace(
                        self.session,
                        header=replace(self.session.header, checksum=None),
                        events=events,
                    ),
                    'Edit event',
                )
            else:
                self._commit(
                    (event if e.id == identifier else e for e in source), 'Edit event'
                )
        else:
            self._commit(
                (e for e in source if e.id != identifier),
                'Edit event',
                changes=(event,),
            )

    def delete(self, identifiers: Iterable[str]) -> None:
        selected = {event.id for event in self._chosen(identifiers)}
        self._commit(
            (event for event in self.session.events if event.id not in selected),
            'Delete events',
        )

    def _replace_times(self, times: dict[str, int], description: str) -> None:
        chosen = self._chosen(times)
        # Only effective changes enter collision handling. Clamping, snapping,
        # and an unchanged spacing anchor must retain loaded simultaneous nodes.
        times = {
            event.id: times[event.id]
            for event in chosen
            if times[event.id] != event.time
        }
        if not times:
            self.warnings = ()
            return
        self._commit(
            (event for event in self.session.events if event.id not in times),
            description,
            changes=(
                replace(event, time=times[event.id])
                for event in chosen
                if event.id in times
            ),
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
        if (
            type(factor) not in (float, int)
            or (type(factor) is float and not math.isfinite(factor))
            or factor <= 0
        ):
            raise ValueError('Time scale must be a finite positive number')
        chosen = self._chosen(identifiers)
        if not chosen:
            return
        anchor = chosen[0].time if anchor_ms is None else anchor_ms
        _integer(anchor, 'anchor_ms')
        numerator, denominator = factor.as_integer_ratio()
        times = {}
        for event in chosen:
            # Keep the supplied binary64 factor exact without converting the
            # integer anchor/time to float. Half milliseconds round upward,
            # including negative offsets from the anchor.
            value = anchor * denominator + (event.time - anchor) * numerator
            if not 0 <= value <= MAX_INTEGER * denominator:
                raise ValueError('Scaled time lies outside the portable range')
            position = (2 * value + denominator) // (2 * denominator)
            if position != event.time:
                times[event.id] = position
        if times:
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
        source = self.session.events
        existing: IdentifierSet | None = None
        if not isinstance(source, (PackedEvents, PackedEventBuilder)):
            existing = IdentifierSet()
            for event in source:
                existing.add(event.id)
        used = IdentifierSet()
        id_map: dict[str, str] = {}

        def incoming() -> Iterable[Event]:
            for event in other.events:
                identifier = event.id
                while identifier in used or (
                    identifier in existing
                    if existing is not None
                    else self._contains(source, identifier)
                ):
                    identifier = str(uuid.uuid4())
                # Reserve assigned IDs in source order. A generated ID may match
                # a later incoming original ID, which is then remapped in turn.
                used.add(identifier)
                id_map[event.id] = identifier
                yield replace(event, id=identifier, time=event.time + offset)

        tags = tuple(dict.fromkeys((*self.session.metadata.tags, *other.metadata.tags)))
        self._commit(
            source,
            'Merge sessions',
            changes=incoming(),
            # Valid sessions are ordered; one constant offset preserves that
            # order, so merge need not retain and sort all incoming Events.
            changes_ordered=True,
            metadata=replace(self.session.metadata, tags=tags),
            duration=max(self.session.header.duration, other.header.duration + offset),
        )
        return id_map

    def set_metadata(self, metadata: Metadata) -> None:
        self.apply_session(
            replace(self.session, metadata=metadata), 'Edit session metadata'
        )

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
