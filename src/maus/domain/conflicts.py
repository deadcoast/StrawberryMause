"""Reversible same-button gesture conflict decisions with explicit provenance.

Holding different buttons simultaneously is valid. Only overlapping complete
strands of the same button compete. A flat file cannot identify ownership after
repeated same-button presses; those ambiguous strands are reported, never guessed.
Edit order is supplied provenance, not a timestamp heuristic. Merge proposals
know each input's original strands and explicitly treat the incoming file as newer.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from .packed import PackedEvents
from .session import MausDataMap, _integer
from .timeline import TimelineEditor


@dataclass(frozen=True, slots=True)
class GestureStrand:
    event_ids: tuple[str, ...]
    edit_order: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'event_ids', tuple(self.event_ids))
        if self.edit_order is not None:
            _integer(self.edit_order, 'gesture edit order')


@dataclass(frozen=True, slots=True)
class GestureAnalysis:
    strands: tuple[GestureStrand, ...]
    diagnostics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConflictProposal:
    before: MausDataMap
    preview: MausDataMap
    removed_ids: tuple[str, ...]
    diagnostics: tuple[str, ...]

    def apply(self, session: MausDataMap) -> MausDataMap:
        if session != self.before:
            raise ValueError('Conflict proposal is stale; analyze current data again')
        return self.preview

    def revert(self, session: MausDataMap) -> MausDataMap:
        if session != self.preview:
            raise ValueError('Cannot reverse conflict proposal after further changes')
        return self.before


def gesture_strands(
    session: MausDataMap, *, edit_order: int | None = None
) -> GestureAnalysis:
    """Extract only unambiguous complete gestures from a known source session."""
    if edit_order is not None:
        _integer(edit_order, 'gesture edit order')
    active: dict[str, list[str]] = {}
    ambiguous: set[str] = set()
    found: list[tuple[str, GestureStrand]] = []
    diagnostics: list[str] = []
    for event in session.events:
        button, kind = event.action.button, event.action.type
        if kind == 'click':
            if button in active:
                ambiguous.add(button)
            active[button] = [event.id]
        elif kind == 'drag':
            if button not in active:
                ambiguous.add(button)
            else:
                active[button].append(event.id)
        elif kind == 'release':
            ids = active.pop(button, None)
            if ids is None:
                ambiguous.add(button)
            else:
                found.append((button, GestureStrand((*ids, event.id), edit_order)))
    for button in sorted(ambiguous | active.keys()):
        diagnostics.append(
            f'{button} strands are incomplete or ambiguous; ownership was not inferred.'
        )
    invalid = ambiguous | active.keys()
    return GestureAnalysis(
        tuple(strand for button, strand in found if button not in invalid),
        tuple(diagnostics),
    )


@dataclass(frozen=True, slots=True)
class _Span:
    strand: GestureStrand
    button: str
    start: int
    end: int
    duration: int

    def overlaps(self, other: _Span) -> bool:
        # Event ordinals disambiguate valid sequential gestures at the same ms.
        return (
            self.button == other.button
            and self.start < other.end
            and other.start < self.end
        )


class _RetainedSpans:
    """Prefix maxima over source ordinals, with logarithmic query and insertion.

    A retained span overlaps a candidate exactly when its start precedes the
    candidate's end and its end follows the candidate's start. The Fenwick tree
    stores the largest retained end in each prefix block; no pair scan or sorted
    list insertion is needed when priority order differs from source order.
    """

    def __init__(self, source_order: Sequence[_Span]) -> None:
        self._starts = [span.start for span in source_order]
        self._ends = [-1] * (len(source_order) + 1)

    def overlaps(self, span: _Span) -> bool:
        index = bisect_left(self._starts, span.end)
        while index:
            if self._ends[index] > span.start:
                return True
            index -= index & -index
        return False

    def add(self, span: _Span) -> None:
        index = bisect_left(self._starts, span.start) + 1
        while index < len(self._ends):
            self._ends[index] = max(self._ends[index], span.end)
            index += index & -index


def propose_conflicts(
    session: MausDataMap,
    policy: str,
    *,
    strands: Sequence[GestureStrand] | None = None,
) -> ConflictProposal:
    """Keep longest or latest-provenance complete strands; retain all other data.

    Policies are ``keep-longest`` and ``prefer-latest``. Ties keep earlier source
    order, explicitly reported. Unsupported membership prevents changes for that
    button. A caller may apply the preview as one TimelineEditor undo command.
    """
    if policy not in ('keep-longest', 'prefer-latest'):
        raise ValueError('Unknown gesture conflict policy')
    analysis = (
        gesture_strands(session)
        if strands is None
        else GestureAnalysis(tuple(strands), ())
    )
    diagnostics = list(analysis.diagnostics)
    events = session.events
    if isinstance(events, PackedEvents):
        index_for_id = events.index_for_id
    else:
        by_id = {event.id: index for index, event in enumerate(events)}
        index_for_id = by_id.get
    assigned: set[str] = set()
    spans: list[_Span] = []
    for strand in analysis.strands:
        if len(strand.event_ids) < 2 or len(set(strand.event_ids)) != len(
            strand.event_ids
        ):
            raise ValueError('A complete strand needs distinct press and release IDs')
        for identifier in strand.event_ids:
            if (
                not isinstance(identifier, str)
                or index_for_id(identifier) is None
                or identifier in assigned
            ):
                raise ValueError('Unknown or multiply assigned gesture event IDs')
        button = ''
        start = first_time = last_time = 0
        previous = -1
        for offset, identifier in enumerate(strand.event_ids):
            index = index_for_id(identifier)
            assert index is not None
            member = events[index]
            if offset == 0:
                button, start, first_time = member.action.button, index, member.time
                expected = 'click'
            else:
                expected = 'release' if offset == len(strand.event_ids) - 1 else 'drag'
            if (
                member.action.type != expected
                or member.action.button != button
                or index <= previous
            ):
                raise ValueError(
                    'Expected an ordered complete click/drag/release strand'
                )
            previous, last_time = index, member.time
        assigned.update(strand.event_ids)
        spans.append(
            _Span(
                strand,
                button,
                start,
                previous,
                last_time - first_time,
            )
        )
    unsupported = {
        event.action.button
        for event in session.events
        if event.action.type != 'move' and event.id not in assigned
    }
    removed: set[str] = set()
    for button in ('left', 'right', 'middle'):
        group = [span for span in spans if span.button == button]
        source_order = sorted(group, key=lambda span: span.start)
        if not any(a.overlaps(b) for a, b in pairwise(source_order)):
            continue
        if button in unsupported:
            diagnostics.append(
                f'{button} repair skipped: unassigned events have unknown ownership.'
            )
            continue
        if policy == 'prefer-latest' and any(
            span.strand.edit_order is None for span in group
        ):
            diagnostics.append(
                f'{button} repair skipped: explicit edit order is unavailable.'
            )
            continue
        ordered = sorted(
            group,
            key=lambda span: (
                -(
                    span.duration
                    if policy == 'keep-longest'
                    else span.strand.edit_order or 0
                ),
                span.start,
            ),
        )
        kept = _RetainedSpans(source_order)
        for span in ordered:
            if kept.overlaps(span):
                removed.update(span.strand.event_ids)
                diagnostics.append(
                    f'{policy}: removed complete {button} strand '
                    f'{span.strand.event_ids[0]} '
                    f'({span.duration} ms); equal priority keeps earlier source order.'
                )
            else:
                kept.add(span)
    preview = session
    if removed:
        annotation = '\n'.join(diagnostics)
        remaining = (event for event in events if event.id not in removed)
        preview = replace(
            session,
            header=replace(session.header, checksum=None),
            events=PackedEvents(remaining)
            if isinstance(events, PackedEvents)
            else tuple(remaining),
            metadata=replace(
                session.metadata,
                description='\n\n'.join(
                    value
                    for value in (session.metadata.description, annotation)
                    if value
                ),
            ),
        )
    return ConflictProposal(
        session,
        preview,
        tuple(event.id for event in session.events if event.id in removed),
        tuple(diagnostics),
    )


def merge_proposal(
    base: MausDataMap,
    incoming: MausDataMap,
    offset_ms: int | None = None,
    policy: str | None = None,
) -> ConflictProposal:
    """Preview one reversible merge, preserving original source gesture provenance.

    ``prefer-latest`` means prefer the incoming session. Existing editor collision
    rules may move incoming nodes by a minimal millisecond; diagnostics retain
    those adjustments. ``None`` policy keeps all events and reports conflicts.
    """
    editor = TimelineEditor(base)
    id_map = editor.merge(incoming, offset_ms=offset_ms)
    diagnostics = list(editor.warnings)
    if policy is None:
        diagnostics.extend(editor.diagnostics())
        return ConflictProposal(base, editor.session, (), tuple(diagnostics))
    base_groups = gesture_strands(base, edit_order=0)
    incoming_groups = gesture_strands(incoming, edit_order=1)
    strands = (
        *base_groups.strands,
        *(
            GestureStrand(
                tuple(id_map[identifier] for identifier in strand.event_ids), 1
            )
            for strand in incoming_groups.strands
        ),
    )
    result = propose_conflicts(editor.session, policy, strands=strands)
    diagnostics.extend(
        (*base_groups.diagnostics, *incoming_groups.diagnostics, *result.diagnostics)
    )
    remaining = TimelineEditor(result.preview).diagnostics()
    diagnostics.extend(remaining)
    return ConflictProposal(
        base, result.preview, result.removed_ids, tuple(diagnostics)
    )
