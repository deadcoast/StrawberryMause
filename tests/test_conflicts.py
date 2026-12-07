from __future__ import annotations

import random
import tracemalloc
from dataclasses import replace

import pytest

from maus.domain import conflicts
from maus.domain.conflicts import (
    GestureStrand,
    gesture_strands,
    merge_proposal,
    propose_conflicts,
)
from maus.domain.packed import PackedEvents
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.domain.timeline import TimelineEditor


def event(identifier: str, time: int, kind: str, button: str = 'left') -> Event:
    return Event(identifier, time, Grid(0.5, 0.5), Action(kind, button, ()))


def overlapping() -> MausDataMap:
    return MausDataMap(
        Header('1.0', 'today', 100, (100, 100)),
        (
            event('a1', 0, 'click'),
            event('r1', 5, 'click', 'right'),
            event('a2', 10, 'drag'),
            event('b1', 20, 'click'),
            event('b2', 30, 'drag'),
            event('a3', 40, 'release'),
            event('b3', 50, 'release'),
            event('r2', 60, 'release', 'right'),
            event('m', 90, 'move'),
        ),
        Metadata((), '', 'test'),
    )


STRANDS = (
    GestureStrand(('a1', 'a2', 'a3'), 1),
    GestureStrand(('b1', 'b2', 'b3'), 2),
    GestureStrand(('r1', 'r2'), 0),
)


def test_keep_longest_removes_only_shorter_same_button_complete_strand() -> None:
    source = overlapping()
    proposal = propose_conflicts(source, 'keep-longest', strands=STRANDS)
    assert proposal.removed_ids == ('b1', 'b2', 'b3')
    assert tuple(e.id for e in proposal.preview.events) == (
        'a1',
        'r1',
        'a2',
        'a3',
        'r2',
        'm',
    )
    assert proposal.preview.header.duration == source.header.duration
    assert 'keep-longest' in proposal.preview.metadata.description
    assert proposal.apply(source) is proposal.preview
    assert proposal.revert(proposal.preview) is source
    editor = TimelineEditor(source)
    editor.apply_session(proposal.preview, 'Resolve overlapping drags')
    editor.undo()
    assert editor.session is source


def test_prefer_latest_uses_explicit_edit_order_not_event_timestamp() -> None:
    source = overlapping()
    strands = (replace(STRANDS[0], edit_order=3), *STRANDS[1:])
    proposal = propose_conflicts(source, 'prefer-latest', strands=strands)
    assert proposal.removed_ids == ('b1', 'b2', 'b3')
    assert proposal.diagnostics
    with pytest.raises(ValueError, match='stale'):
        proposal.apply(replace(source, metadata=Metadata(('changed',), '', 'test')))


def test_flat_ambiguous_stream_is_reported_without_inventing_pairings() -> None:
    source = overlapping()
    proposal = propose_conflicts(source, 'keep-longest')
    assert proposal.preview is source and not proposal.removed_ids
    assert any('ambiguous' in warning.lower() for warning in proposal.diagnostics)


def test_missing_revision_or_unassigned_events_prevent_unsupported_repair() -> None:
    source = overlapping()
    no_revisions = tuple(replace(strand, edit_order=None) for strand in STRANDS)
    proposal = propose_conflicts(source, 'prefer-latest', strands=no_revisions)
    assert not proposal.removed_ids
    assert any('edit order' in warning for warning in proposal.diagnostics)
    incomplete_assignment = (GestureStrand(('a1', 'a3'), 1), *STRANDS[1:])
    proposal = propose_conflicts(source, 'keep-longest', strands=incomplete_assignment)
    assert not proposal.removed_ids
    assert any('unassigned' in warning for warning in proposal.diagnostics)


def test_unambiguous_original_sessions_provide_verified_strand_membership() -> None:
    source = overlapping()
    source = replace(
        source, events=tuple(e for e in source.events if not e.id.startswith('b'))
    )
    analysis = gesture_strands(source, edit_order=7)
    assert not analysis.diagnostics
    assert analysis.strands == (
        GestureStrand(('a1', 'a2', 'a3'), 7),
        GestureStrand(('r1', 'r2'), 7),
    )
    assert not propose_conflicts(source, 'keep-longest').removed_ids


def test_invalid_explicit_membership_is_rejected() -> None:
    with pytest.raises(ValueError, match='complete'):
        propose_conflicts(
            overlapping(), 'keep-longest', strands=(GestureStrand(('a1', 'a2'), 0),)
        )
    with pytest.raises(ValueError, match='Unknown'):
        propose_conflicts(overlapping(), 'guessed-policy')


@pytest.mark.parametrize('policy', ['keep-longest', 'prefer-latest'])
def test_merge_policy_uses_original_gestures_and_duplicate_id_mapping(
    policy: str,
) -> None:
    base = MausDataMap(
        Header('1.0', 'today', 100, (100, 100)),
        (
            event('press', 0, 'click'),
            event('drag', 10, 'drag'),
            event('up', 50, 'release'),
            event('move', 90, 'move'),
        ),
        Metadata(('base',), 'Original notes', 'author'),
    )
    incoming = replace(
        base,
        events=(
            event('press', 0, 'click'),
            event('drag', 10, 'drag'),
            event('up', 40, 'release'),
        ),
        metadata=Metadata(('incoming',), '', 'other'),
    )
    proposal = merge_proposal(base, incoming, offset_ms=20, policy=policy)
    assert proposal.before is base
    assert len(proposal.removed_ids) == 3
    assert len(proposal.preview.events) == 4
    if policy == 'keep-longest':
        assert proposal.preview.events == base.events
    else:
        assert [e.time for e in proposal.preview.events] == [20, 30, 60, 90]
        assert not {'press', 'drag', 'up'} & {e.id for e in proposal.preview.events}
    assert proposal.preview.metadata.tags == ('base', 'incoming')
    assert proposal.preview.metadata.description.startswith('Original notes')
    assert base.metadata.description == 'Original notes'
    assert not TimelineEditor(proposal.preview).diagnostics()


def test_keep_all_merge_retains_events_and_surfaces_overlap() -> None:
    source = overlapping()
    left = replace(
        source, events=tuple(e for e in source.events if e.id.startswith('a'))
    )
    right = replace(
        source, events=tuple(e for e in source.events if e.id.startswith('b'))
    )
    proposal = merge_proposal(left, right, offset_ms=0)
    assert len(proposal.preview.events) == 6 and not proposal.removed_ids
    assert any('Overlapping' in message for message in proposal.diagnostics)


@pytest.mark.parametrize('operation', ['extract', 'propose'])
def test_move_only_packed_analysis_does_not_retain_decoded_events(
    operation: str,
) -> None:
    source = MausDataMap(
        Header('1.0', 'today', 20000, (100, 100)),
        PackedEvents(event(str(index), index, 'move') for index in range(20000)),
        Metadata((), '', ''),
    )
    tracemalloc.start()
    try:
        if operation == 'extract':
            analysis = gesture_strands(source)
            assert not analysis.strands and not analysis.diagnostics
        else:
            proposal = propose_conflicts(source, 'keep-longest')
            assert proposal.preview is source and not proposal.removed_ids
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # No gestures means no output proportional to the source. Packed decoding
    # may retain a few bounded chunks; a whole Event graph costs several MB.
    assert peak < 1_000_000


def test_sequential_gesture_analysis_avoids_pairwise_overlap_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gestures = 1000
    source = MausDataMap(
        Header('1.0', 'today', 2 * gestures, (100, 100)),
        PackedEvents(
            event(str(index), index, 'click' if index % 2 == 0 else 'release')
            for index in range(2 * gestures)
        ),
        Metadata((), '', ''),
    )
    comparisons = 0
    original = conflicts._Span.overlaps

    def overlaps(left: conflicts._Span, right: conflicts._Span) -> bool:
        nonlocal comparisons
        comparisons += 1
        return original(left, right)

    monkeypatch.setattr(conflicts._Span, 'overlaps', overlaps)
    proposal = propose_conflicts(source, 'keep-longest')
    assert proposal.preview is source
    assert not proposal.removed_ids and not proposal.diagnostics
    assert comparisons <= 4 * gestures


def test_conflict_removal_retains_packed_preview_storage() -> None:
    source = replace(overlapping(), events=PackedEvents(overlapping().events))
    proposal = propose_conflicts(source, 'keep-longest', strands=STRANDS)
    assert isinstance(proposal.preview.events, PackedEvents)
    assert proposal.removed_ids == ('b1', 'b2', 'b3')
    assert [event.id for event in proposal.preview.events] == [
        'a1',
        'r1',
        'a2',
        'a3',
        'r2',
        'm',
    ]
    assert proposal.revert(proposal.preview) is source


def test_late_ambiguity_discards_only_its_button_and_keeps_completion_order() -> None:
    values = (
        ('left-down', 'click', 'left'),
        ('left-up', 'release', 'left'),
        ('right-down', 'click', 'right'),
        ('middle-down', 'click', 'middle'),
        ('middle-up', 'release', 'middle'),
        ('right-up', 'release', 'right'),
        ('unowned-left', 'drag', 'left'),
    )
    source = MausDataMap(
        Header('1.0', 'today', 10, (100, 100)),
        PackedEvents(
            event(identifier, index, kind, button)
            for index, (identifier, kind, button) in enumerate(values)
        ),
        Metadata((), '', ''),
    )
    result = gesture_strands(source, edit_order=4)
    assert result.strands == (
        GestureStrand(('middle-down', 'middle-up'), 4),
        GestureStrand(('right-down', 'right-up'), 4),
    )
    assert result.diagnostics == (
        'left strands are incomplete or ambiguous; ownership was not inferred.',
    )


@pytest.mark.parametrize('policy', ['keep-longest', 'prefer-latest'])
@pytest.mark.parametrize('overlap', [False, True])
def test_equal_millisecond_strands_use_source_ordinals_and_earlier_tie_order(
    policy: str,
    overlap: bool,
) -> None:
    values = (
        event('a-down', 5, 'click'),
        event('b-down', 5, 'click'),
        event('a-up', 5, 'release'),
        event('b-up', 5, 'release'),
    )
    if not overlap:
        values = (values[0], values[2], values[1], values[3])
    source = MausDataMap(
        Header('1.0', 'today', 10, (100, 100)),
        PackedEvents(values),
        Metadata((), '', ''),
    )
    result = propose_conflicts(
        source,
        policy,
        strands=(
            GestureStrand(('a-down', 'a-up'), 0),
            GestureStrand(('b-down', 'b-up'), 0),
        ),
    )
    if overlap:
        assert result.removed_ids == ('b-down', 'b-up')
        assert result.diagnostics == (
            f'{policy}: removed complete left strand b-down (0 ms); '
            'equal priority keeps earlier source order.',
        )
    else:
        assert result.preview is source
        assert not result.removed_ids and not result.diagnostics


def test_one_conflict_does_not_make_independent_gestures_pairwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = [
        event('outer-down', 0, 'click'),
        event('inner-down', 1, 'click'),
        event('inner-up', 2, 'release'),
        event('outer-up', 3, 'release'),
    ]
    strands = [
        GestureStrand(('outer-down', 'outer-up')),
        GestureStrand(('inner-down', 'inner-up')),
    ]
    for index in range(1, 1000):
        down, up = f'down-{index}', f'up-{index}'
        values.extend(
            (event(down, index * 10, 'click'), event(up, index * 10 + 1, 'release'))
        )
        strands.append(GestureStrand((down, up)))
    source = MausDataMap(
        Header('1.0', 'today', 10000, (100, 100)),
        PackedEvents(values),
        Metadata((), '', ''),
    )
    comparisons = 0
    original = conflicts._Span.overlaps

    def overlaps(left: conflicts._Span, right: conflicts._Span) -> bool:
        nonlocal comparisons
        comparisons += 1
        return original(left, right)

    monkeypatch.setattr(conflicts._Span, 'overlaps', overlaps)
    proposal = propose_conflicts(source, 'keep-longest', strands=strands)
    assert proposal.removed_ids == ('inner-down', 'inner-up')
    assert len(proposal.preview.events) == len(values) - 2
    assert comparisons <= 8 * len(strands)


def _pairwise_reference(
    source: MausDataMap, strands: tuple[GestureStrand, ...], policy: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Prior small-data policy, independent of optimized interval bookkeeping."""
    lookup = {value.id: (index, value) for index, value in enumerate(source.events)}
    assigned = {identifier for strand in strands for identifier in strand.event_ids}
    unsupported = {
        value.action.button
        for value in source.events
        if value.action.type != 'move' and value.id not in assigned
    }
    removed: set[str] = set()
    diagnostics = []
    for button in ('left', 'right', 'middle'):
        group = [
            strand
            for strand in strands
            if lookup[strand.event_ids[0]][1].action.button == button
        ]

        def overlaps(a: GestureStrand, b: GestureStrand) -> bool:
            return (
                lookup[a.event_ids[0]][0] < lookup[b.event_ids[-1]][0]
                and lookup[b.event_ids[0]][0] < lookup[a.event_ids[-1]][0]
            )

        if not any(
            overlaps(a, b) for index, a in enumerate(group) for b in group[index + 1 :]
        ):
            continue
        if button in unsupported:
            diagnostics.append(
                f'{button} repair skipped: unassigned events have unknown ownership.'
            )
            continue
        if policy == 'prefer-latest' and any(s.edit_order is None for s in group):
            diagnostics.append(
                f'{button} repair skipped: explicit edit order is unavailable.'
            )
            continue

        def duration(strand: GestureStrand) -> int:
            return (
                lookup[strand.event_ids[-1]][1].time
                - lookup[strand.event_ids[0]][1].time
            )

        ordered = sorted(
            group,
            key=lambda strand: (
                -(
                    duration(strand)
                    if policy == 'keep-longest'
                    else strand.edit_order or 0
                ),
                lookup[strand.event_ids[0]][0],
            ),
        )
        retained: list[GestureStrand] = []
        for strand in ordered:
            if any(overlaps(strand, other) for other in retained):
                removed.update(strand.event_ids)
                diagnostics.append(
                    f'{policy}: removed complete {button} strand '
                    f'{strand.event_ids[0]} ({duration(strand)} ms); '
                    'equal priority keeps earlier source order.'
                )
            else:
                retained.append(strand)
    return (
        tuple(value.id for value in source.events if value.id in removed),
        tuple(diagnostics),
    )


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('policy', ['keep-longest', 'prefer-latest'])
def test_interval_optimization_preserves_prior_policy_and_diagnostics(
    packed: bool,
    policy: str,
) -> None:
    for seed in range(80):
        rng = random.Random(seed)
        values = []
        strands = []
        for index in range(16):
            start = rng.randrange(12)
            end = start + rng.randrange(1, 8)
            button = rng.choice(('left', 'right', 'middle'))
            ids = (f'{index}-down', f'{index}-drag', f'{index}-up')
            values.extend(
                (
                    event(ids[0], start, 'click', button),
                    event(ids[1], (start + end) // 2, 'drag', button),
                    event(ids[2], end, 'release', button),
                )
            )
            strands.append(GestureStrand(ids, rng.choice((None, 0, 1, 2))))
        if seed % 3 == 0:
            values.append(event('unassigned', 5, 'drag', 'left'))
        values.append(event('unrelated-move', 20, 'move', 'middle'))
        values.sort(key=lambda value: value.time)
        source = MausDataMap(
            Header('1.0', 'today', 25, (100, 100)),
            PackedEvents(values) if packed else tuple(values),
            Metadata(('original',), 'Keep notes', 'author'),
        )
        explicit = tuple(strands)
        expected_ids, expected_diagnostics = _pairwise_reference(
            source, explicit, policy
        )
        result = propose_conflicts(source, policy, strands=explicit)
        assert result.removed_ids == expected_ids, seed
        assert result.diagnostics == expected_diagnostics, seed
        assert tuple(result.preview.events) == tuple(
            value for value in values if value.id not in expected_ids
        ), seed
        assert result.preview.header.duration == 25
        assert result.preview.metadata.tags == ('original',)
        assert result.preview.metadata.author == 'author'
        assert result.preview.metadata.description == (
            'Keep notes\n\n' + '\n'.join(expected_diagnostics)
            if expected_ids
            else 'Keep notes'
        )
        assert result.revert(result.preview) is source
