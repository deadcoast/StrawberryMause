from __future__ import annotations

from dataclasses import replace

import pytest

from maus.domain.conflicts import (
    GestureStrand,
    gesture_strands,
    merge_proposal,
    propose_conflicts,
)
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
