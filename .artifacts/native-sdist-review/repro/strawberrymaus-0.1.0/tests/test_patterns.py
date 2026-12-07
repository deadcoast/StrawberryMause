from __future__ import annotations

import importlib.util
from dataclasses import replace

import pytest

from maus.domain.patterns import analyze_patterns
from maus.domain.session import (
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    with_checksum,
)


def test_pattern_proposals_module_is_available() -> None:
    assert importlib.util.find_spec('maus.domain.patterns') is not None


def session() -> MausDataMap:
    events = []
    for index, start in enumerate((0, 100)):
        for offset, kind in (
            (0, 'click'),
            (10, 'drag'),
            (20, 'drag'),
            (30, 'drag'),
            (40, 'release'),
        ):
            events.append(
                Event(
                    f'{index}-{offset}',
                    start + offset,
                    Grid(0.5, 0.5),
                    Action(kind, 'left', ()),
                )
            )
    return with_checksum(
        MausDataMap(
            Header('1.0', '0', 150, (100, 100)), tuple(events), Metadata((), '', '')
        )
    )


def test_exact_repeated_gestures_and_reversible_stationary_proposal() -> None:
    original = session()
    analysis = analyze_patterns(original)
    assert len(analysis.repeated_workflows) == 1
    repeated = analysis.repeated_workflows[0]
    assert repeated.occurrences == 2
    assert repeated.start_times_ms == (0, 100)
    assert repeated.duration_ms == 40
    proposal = analysis.suggestions[0]
    assert proposal.removed_ids == ('0-20', '1-20')
    candidate = proposal.apply(original)
    assert candidate.header.checksum is None
    assert candidate.header.duration == 150
    assert proposal.revert(candidate) is original
    assert [
        event for event in candidate.events if event.action.type in ('click', 'release')
    ] == [
        event for event in original.events if event.action.type in ('click', 'release')
    ]
    # Piecewise modeled state at every millisecond remains exactly the same.
    for instant in range(151):
        before = [event for event in original.events if event.time <= instant][-1]
        after = [event for event in candidate.events if event.time <= instant][-1]
        assert (before.grid, before.action) == (after.grid, after.action)


def test_pattern_proposal_rejects_stale_source_and_preserves_incomplete_gesture() -> (
    None
):
    original = session()
    proposal = analyze_patterns(original).suggestions[0]
    changed = replace(original, metadata=Metadata(('edited',), '', ''))
    with pytest.raises(ValueError, match='stale'):
        proposal.apply(changed)
    incomplete = replace(
        original,
        header=replace(original.header, checksum=None),
        events=original.events[:-1],
    )
    assert not analyze_patterns(incomplete).repeated_workflows
