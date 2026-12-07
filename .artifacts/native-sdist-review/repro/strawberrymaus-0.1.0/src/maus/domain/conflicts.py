"""Reversible same-button gesture conflict decisions with explicit provenance.

Holding different buttons simultaneously is valid. Only overlapping complete
strands of the same button compete. A flat file cannot identify ownership after
repeated same-button presses; those ambiguous strands are reported, never guessed.
Edit order is supplied provenance, not a timestamp heuristic. Merge proposals
know each input's original strands and explicitly treat the incoming file as newer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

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
    found: list[GestureStrand] = []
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
                found.append(GestureStrand((*ids, event.id), edit_order))
    for button in sorted(ambiguous | active.keys()):
        diagnostics.append(
            f'{button} strands are incomplete or ambiguous; ownership was not inferred.'
        )
    invalid = ambiguous | active.keys()
    by_id = {event.id: event for event in session.events}
    return GestureAnalysis(
        tuple(
            strand
            for strand in found
            if by_id[strand.event_ids[0]].action.button not in invalid
        ),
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
    by_id = {event.id: (index, event) for index, event in enumerate(session.events)}
    assigned: set[str] = set()
    spans: list[_Span] = []
    for strand in analysis.strands:
        if len(strand.event_ids) < 2 or len(set(strand.event_ids)) != len(
            strand.event_ids
        ):
            raise ValueError('A complete strand needs distinct press and release IDs')
        if not set(strand.event_ids) <= by_id.keys() or assigned & set(
            strand.event_ids
        ):
            raise ValueError('Unknown or multiply assigned gesture event IDs')
        members = [by_id[identifier] for identifier in strand.event_ids]
        button = members[0][1].action.button
        if (
            members[0][1].action.type != 'click'
            or members[-1][1].action.type != 'release'
            or any(event.action.type != 'drag' for _, event in members[1:-1])
            or any(event.action.button != button for _, event in members)
            or [index for index, _ in members] != sorted(index for index, _ in members)
        ):
            raise ValueError('Expected an ordered complete click/drag/release strand')
        assigned.update(strand.event_ids)
        spans.append(
            _Span(
                strand,
                button,
                members[0][0],
                members[-1][0],
                members[-1][1].time - members[0][1].time,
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
        if not any(a.overlaps(b) for i, a in enumerate(group) for b in group[i + 1 :]):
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
        kept: list[_Span] = []
        for span in ordered:
            if any(span.overlaps(other) for other in kept):
                removed.update(span.strand.event_ids)
                diagnostics.append(
                    f'{policy}: removed complete {button} strand '
                    f'{span.strand.event_ids[0]} '
                    f'({span.duration} ms); equal priority keeps earlier source order.'
                )
            else:
                kept.append(span)
    preview = session
    if removed:
        annotation = '\n'.join(diagnostics)
        preview = replace(
            session,
            header=replace(session.header, checksum=None),
            events=tuple(event for event in session.events if event.id not in removed),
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
