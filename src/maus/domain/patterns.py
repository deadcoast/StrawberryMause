"""Explicit, reversible proposals based on exact recorded mouse-state evidence."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from maus.domain.packed import PackedEventBuilder
from maus.domain.session import Event, MausDataMap


@dataclass(frozen=True, slots=True)
class RepeatedWorkflow:
    event_groups: tuple[tuple[str, ...], ...]
    start_times_ms: tuple[int, ...]
    duration_ms: int

    @property
    def occurrences(self) -> int:
        return len(self.event_groups)


@dataclass(frozen=True, slots=True)
class PatternSuggestion:
    before: MausDataMap
    preview: MausDataMap
    removed_ids: tuple[str, ...]
    reason: str

    def apply(self, session: MausDataMap) -> MausDataMap:
        if session != self.before:
            raise ValueError(
                'Pattern proposal is stale; analyze the current session again'
            )
        return self.preview

    def revert(self, session: MausDataMap) -> MausDataMap:
        if session != self.preview:
            raise ValueError('Cannot reverse a proposal after additional changes')
        return self.before


@dataclass(frozen=True, slots=True)
class PatternAnalysis:
    repeated_workflows: tuple[RepeatedWorkflow, ...]
    suggestions: tuple[PatternSuggestion, ...]


def _gestures(session: MausDataMap) -> Iterator[tuple[int, int]]:
    held: set[str] = set()
    start: int | None = None
    for index, event in enumerate(session.events):
        kind, button = event.action.type, event.action.button
        if kind in ('click', 'drag'):
            if not held:
                start = index
            held.add(button)
        elif kind == 'release':
            held.discard(button)
            if not held and start is not None:
                yield start, index + 1
                start = None
        elif kind == 'move' and held:
            raise ValueError('Free move cannot occur while a mouse button is held')


def _fingerprint(events: Sequence[Event], start: int, stop: int) -> int:
    origin = events[start].time
    fingerprint = 0
    for index in range(start, stop):
        event = events[index]
        # Value hashing preserves Grid/Action equality, including signed zero.
        # Bound the rolling integer; this key only narrows exact comparisons.
        fingerprint = (
            fingerprint * 1_000_003
            ^ hash((event.time - origin, event.grid, event.action))
        ) & 0xFFFFFFFFFFFFFFFF
    return fingerprint


def _same_gesture(
    events: Sequence[Event], first: tuple[int, int], second: tuple[int, int]
) -> bool:
    start, stop = first
    other_start, other_stop = second
    if stop - start != other_stop - other_start:
        return False
    origin, other_origin = events[start].time, events[other_start].time
    for offset in range(stop - start):
        event, other = events[start + offset], events[other_start + offset]
        if (
            event.time - origin != other.time - other_origin
            or event.grid != other.grid
            or event.action != other.action
        ):
            return False
    return True


def analyze_patterns(session: MausDataMap) -> PatternAnalysis:
    """Find exact repeated gestures and removable stationary motion samples.

    Compression preserves piecewise cursor/button/modifier state and duration.
    Applications that react to event counts can observe fewer callbacks; this is
    a previewable optimization, never a claim of arbitrary application equivalence.
    Clicks/releases are never removed. No timing or location approximation occurs.
    Free moves retain a sample at each distinct time: unlike held gestures, their
    cursor state is not reconstructed when playback starts inside a selected range.
    """
    session.__post_init__()
    events = session.events
    groups: list[list[tuple[int, int]]] = []
    buckets: dict[tuple[int, int], list[int]] = {}
    for span in _gestures(session):
        start, stop = span
        key = stop - start, _fingerprint(events, start, stop)
        candidates = buckets.setdefault(key, [])
        for group_index in candidates:
            if _same_gesture(events, groups[group_index][0], span):
                groups[group_index].append(span)
                break
        else:
            # Bucket insertion order can interleave distinct exact patterns.
            # Keep global first-seen order independently of hash collisions.
            candidates.append(len(groups))
            groups.append([span])
    repeated = tuple(
        RepeatedWorkflow(
            tuple(
                tuple(events[index].id for index in range(start, stop))
                for start, stop in matches
            ),
            tuple(events[start].time for start, _ in matches),
            events[matches[0][1] - 1].time - events[matches[0][0]].time,
        )
        for matches in groups
        if len(matches) >= 2
    )
    removed: list[str] = []
    builder: PackedEventBuilder | None = None
    if len(events) >= 3:
        iterator = iter(events)
        previous, event = next(iterator), next(iterator)
        for index, following in enumerate(iterator, 1):
            if (
                (
                    event.action.type == 'drag'
                    or (event.action.type == 'move' and previous.time == event.time)
                )
                and previous.grid == event.grid == following.grid
                and previous.action == event.action == following.action
            ):
                if builder is None:
                    # Delay copying until a removal is known. Never slice the
                    # prefix: packed slicing would decode every retained Event.
                    builder = PackedEventBuilder(events[i] for i in range(index))
                removed.append(event.id)
            elif builder is not None:
                builder.append(event)
            previous, event = event, following
        if builder is not None:
            builder.append(event)
    suggestions: tuple[PatternSuggestion, ...] = ()
    if builder is not None:
        preview = replace(
            session,
            header=replace(session.header, checksum=None),
            events=builder.snapshot(),
        )
        suggestions = (
            PatternSuggestion(
                session,
                preview,
                tuple(removed),
                f'Remove {len(removed)} redundant stationary motion samples. '
                'Preserves sampled cursor/button state and timing; '
                'event-count-sensitive applications may behave differently.',
            ),
        )
    return PatternAnalysis(repeated, suggestions)
