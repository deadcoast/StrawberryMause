"""Explicit, reversible proposals based on exact recorded mouse-state evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace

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


def _gestures(session: MausDataMap) -> tuple[tuple[Event, ...], ...]:
    held: set[str] = set()
    start: int | None = None
    complete: list[tuple[Event, ...]] = []
    for index, event in enumerate(session.events):
        kind, button = event.action.type, event.action.button
        if kind in ('click', 'drag'):
            if not held:
                start = index
            held.add(button)
        elif kind == 'release':
            held.discard(button)
            if not held and start is not None:
                complete.append(tuple(session.events[start : index + 1]))
                start = None
        elif kind == 'move' and held:
            raise ValueError('Free move cannot occur while a mouse button is held')
    return tuple(complete)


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
    groups: dict[tuple[object, ...], list[tuple[Event, ...]]] = {}
    for gesture in _gestures(session):
        signature = tuple(
            (event.time - gesture[0].time, event.grid, event.action)
            for event in gesture
        )
        groups.setdefault(signature, []).append(gesture)
    repeated = tuple(
        RepeatedWorkflow(
            tuple(tuple(event.id for event in gesture) for gesture in matches),
            tuple(gesture[0].time for gesture in matches),
            matches[0][-1].time - matches[0][0].time,
        )
        for matches in groups.values()
        if len(matches) >= 2
    )
    removed: list[str] = []
    events = session.events
    for index in range(1, len(events) - 1):
        previous, event, following = events[index - 1 : index + 2]
        if (
            (
                event.action.type == 'drag'
                or (event.action.type == 'move' and previous.time == event.time)
            )
            and previous.grid == event.grid == following.grid
            and previous.action == event.action == following.action
        ):
            removed.append(event.id)
    suggestions: tuple[PatternSuggestion, ...] = ()
    if removed:
        excluded = set(removed)
        preview = replace(
            session,
            header=replace(session.header, checksum=None),
            events=tuple(event for event in events if event.id not in excluded),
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
