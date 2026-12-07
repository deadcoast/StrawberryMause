"""Timeline edits preserve identity, ordering, pairing diagnostics and undo."""

from collections.abc import Iterator
from dataclasses import replace

import pytest

from maus.domain.session import (
    MAX_INTEGER,
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
)


def session() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14T00:00:00Z', 100, (1920, 1080)),
        (
            Event('down', 10, Grid(0.2, 0.4), Action('click', 'left', ())),
            Event('drag', 20, Grid(0.4, 0.4), Action('drag', 'left', ())),
            Event('up', 40, Grid(0.6, 0.4), Action('release', 'left', ())),
        ),
        Metadata(('test',), 'Original', 'tester'),
    )


def test_move_collision_undo_redo_and_dirty_state() -> None:
    from maus.domain.timeline import TimelineEditor

    editor = TimelineEditor(session())
    editor.select(['down'])
    editor.shift(['down'], 10)
    assert [(e.id, e.time) for e in editor.session.events] == [
        ('drag', 20),
        ('down', 21),
        ('up', 40),
    ]
    assert editor.warnings and editor.dirty
    editor.undo()
    assert editor.session == session() and not editor.dirty
    assert editor.selection == frozenset({'down'})
    editor.redo()
    assert editor.session.events[1].time == 21
    editor.mark_saved()
    assert not editor.dirty


def test_batch_scale_and_spacing_are_anchored_to_selection() -> None:
    from maus.domain.timeline import TimelineEditor

    editor = TimelineEditor(session())
    editor.scale(['down', 'drag', 'up'], 2)
    assert [e.time for e in editor.session.events] == [10, 30, 70]
    editor.space(['down', 'drag', 'up'], 15)
    assert [e.time for e in editor.session.events] == [10, 25, 40]
    editor.shift(['down', 'drag', 'up'], 105, snap_ms=10)
    assert [e.time for e in editor.session.events] == [120, 130, 150]
    assert editor.session.header.duration == 150


def test_invalid_edit_is_atomic_and_does_not_destroy_redo() -> None:
    from maus.domain.timeline import TimelineEditor

    editor = TimelineEditor(session())
    editor.delete(['drag'])
    editor.undo()
    before = editor.session
    with pytest.raises(ValueError):
        editor.shift(['down'], -20)
    with pytest.raises(ValueError):
        editor.update('up', time=-1)
    with pytest.raises(ValueError):
        editor.delete(['unknown'])
    assert editor.session is before
    assert editor.can_redo
    editor.redo()
    assert [e.id for e in editor.session.events] == ['down', 'up']


def test_insert_delete_properties_and_selection_restore() -> None:
    from maus.domain.timeline import TimelineEditor

    editor = TimelineEditor(session())
    event = Event('move', 80, Grid(0.1, 0.9), Action('move', 'left', ()))
    editor.insert(event)
    editor.select(['move'])
    editor.update('move', grid=Grid(0.8, 0.3), action=Action('move', 'right', ('alt',)))
    assert editor.session.events[-1].grid == Grid(0.8, 0.3)
    editor.delete(['move'])
    assert editor.selection == frozenset()
    editor.undo()
    assert editor.selection == frozenset({'move'})


def test_merge_remaps_duplicate_ids_without_mutating_original() -> None:
    from maus.domain.timeline import TimelineEditor

    original = session()
    editor = TimelineEditor(original)
    editor.merge(original, offset_ms=100)
    assert len(editor.session.events) == 6
    assert len({e.id for e in editor.session.events}) == 6
    assert [e.time for e in editor.session.events] == [10, 20, 40, 110, 120, 140]
    assert original == session()
    editor.undo()
    assert editor.session is original


def test_drag_conflicts_are_reported_without_changing_loaded_data() -> None:
    from maus.domain.timeline import TimelineEditor

    original = session()
    conflicting = replace(original, events=(original.events[1],))
    editor = TimelineEditor(conflicting)
    assert any('drag' in issue.lower() for issue in editor.diagnostics())
    assert editor.session is conflicting


@pytest.mark.parametrize('factor', [0, -1, float('nan'), float('inf')])
def test_reject_invalid_scale(factor: float) -> None:
    from maus.domain.timeline import TimelineEditor

    editor = TimelineEditor(session())
    with pytest.raises(ValueError):
        editor.scale(['down'], factor)
    assert not editor.dirty


def test_unit_scale_preserves_exact_maximum_time_and_simultaneous_events() -> None:
    from maus.domain.timeline import TimelineEditor

    original = session()
    original = replace(
        original,
        header=replace(original.header, duration=MAX_INTEGER),
        events=tuple(replace(event, time=MAX_INTEGER) for event in original.events),
    )
    editor = TimelineEditor(original)
    editor.select(['down', 'drag', 'up'])
    editor.scale(editor.selection, 1.0)
    assert editor.session is original
    assert not editor.dirty and not editor.can_undo
    assert not editor.warnings


@pytest.mark.parametrize('offset,expected', [(1, 1), (-1, 0), (3, 2), (-3, -1)])
def test_scale_rounds_relative_half_milliseconds_at_large_anchor(
    offset: int, expected: int
) -> None:
    from maus.domain.timeline import TimelineEditor

    anchor = MAX_INTEGER - 3
    original = session()
    original = replace(
        original,
        header=replace(original.header, duration=MAX_INTEGER),
        events=(replace(original.events[0], time=anchor + offset),),
    )
    editor = TimelineEditor(original)
    editor.scale(['down'], 0.5, anchor_ms=anchor)
    assert editor.session.events[0].time == anchor + expected
    editor.undo()
    assert editor.session is original


def test_scale_rejects_exact_fraction_beyond_portable_range_atomically() -> None:
    from maus.domain.timeline import TimelineEditor

    original = session()
    original = replace(
        original,
        header=replace(original.header, duration=MAX_INTEGER),
        events=(replace(original.events[0], time=MAX_INTEGER),),
    )
    editor = TimelineEditor(original)
    with pytest.raises(ValueError, match='portable range'):
        editor.scale(['down'], 1.25, anchor_ms=MAX_INTEGER - 1)
    assert editor.session is original and not editor.can_undo


def test_packed_selection_uses_index_without_expanding_other_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.domain.packed import PackedEventBuilder, PackedEvents
    from maus.domain.timeline import TimelineEditor

    original = session()
    packed = PackedEventBuilder(original.events).snapshot()
    editor = TimelineEditor(replace(original, events=packed))

    def cannot_expand(events: PackedEvents) -> Iterator[Event]:
        raise AssertionError('Selection must not iterate the packed recording')

    monkeypatch.setattr(PackedEvents, '__iter__', cannot_expand)
    editor.select(['up', 'down'])
    assert editor.selection == frozenset({'up', 'down'})
    assert [event.id for event in editor._chosen(['up', 'down'])] == ['down', 'up']
    with pytest.raises(ValueError, match='Unknown event IDs: missing, unknown'):
        editor.select(['up', 'unknown', 'missing'])
    assert editor.selection == frozenset({'up', 'down'})


def test_tuple_selection_preserves_source_order_and_reports_exact_missing_ids() -> None:
    from maus.domain.timeline import TimelineEditor

    editor = TimelineEditor(session())
    assert [event.id for event in editor._chosen(['up', 'down', 'up'])] == [
        'down',
        'up',
    ]
    with pytest.raises(ValueError, match='Unknown event IDs: missing, unknown'):
        editor.select(['down', 'unknown', 'missing'])
    assert not editor.selection


def test_packed_property_and_metadata_edits_keep_storage_and_exact_undo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.domain.packed import PackedEvents
    from maus.domain.timeline import TimelineEditor

    original = replace(session(), events=PackedEvents(session().events))
    editor = TimelineEditor(original)
    editor.select(['drag'])

    def cannot_expand(events: PackedEvents) -> Iterator[Event]:
        raise AssertionError('Property/metadata edits must not expand the recording')

    monkeypatch.setattr(PackedEvents, '__iter__', cannot_expand)
    editor.update('drag', grid=Grid(0.123456789123, 0.987654321987))
    edited = editor.session
    assert isinstance(edited.events, PackedEvents)
    assert edited.events[1].grid == Grid(0.123456789123, 0.987654321987)
    assert edited.events[0] == original.events[0]
    assert editor.selection == {'drag'} and editor.dirty
    editor.set_metadata(Metadata(('duplicate', 'duplicate', ''), 'Changed', ''))
    assert editor.session.events is edited.events
    editor.undo()
    assert editor.session is edited
    editor.undo()
    assert editor.session is original and not editor.dirty
    editor.redo()
    assert editor.session is edited


def test_time_edit_resolves_dense_collisions_and_preserves_loaded_order() -> None:
    from maus.domain.timeline import TimelineEditor

    original = replace(
        session(),
        events=tuple(
            Event(str(index), timestamp, Grid(0.5, 0.5), Action('move', 'left', ()))
            for index, timestamp in enumerate((0, 1, 10, 10, 11, 12))
        ),
    )
    editor = TimelineEditor(original)
    editor.shift(['0', '1'], 10)
    assert [(event.id, event.time) for event in editor.session.events] == [
        ('2', 10),
        ('3', 10),
        ('4', 11),
        ('5', 12),
        ('0', 13),
        ('1', 14),
    ]
    assert len(editor.warnings) == 2
    editor.undo()
    assert editor.session is original


def test_collision_overflow_preserves_session_selection_redo_and_warnings() -> None:
    from maus.domain.timeline import TimelineEditor

    original = replace(
        session(),
        header=replace(session().header, duration=MAX_INTEGER),
        events=tuple(
            replace(event, time=MAX_INTEGER - 2 + index)
            for index, event in enumerate(session().events)
        ),
    )
    editor = TimelineEditor(original)
    editor.select(['down'])
    editor.delete(['drag'])
    editor.undo()
    with pytest.raises(ValueError):
        editor.shift(['down'], 2)
    assert editor.session is original and editor.selection == {'down'}
    assert editor.can_redo and not editor.warnings


def test_deleting_one_event_does_not_expand_large_packed_recording() -> None:
    import tracemalloc

    from maus.domain.packed import PackedEvents
    from maus.domain.timeline import TimelineEditor

    count = 12000
    source = PackedEvents(
        Event(str(index), index, Grid(0.5, 0.5), Action('move', 'left', ()))
        for index in range(count)
    )
    original = MausDataMap(
        replace(session().header, duration=count), source, session().metadata
    )
    editor = TimelineEditor(original)
    editor.select(['6000'])
    tracemalloc.start()
    try:
        editor.delete(['6000'])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 2_000_000
    assert isinstance(editor.session.events, PackedEvents)
    assert len(editor.session.events) == count - 1
    assert editor.session.events.index_for_id('6000') is None
    assert editor.session.events[6000].id == '6001'
    assert not editor.selection
    editor.undo()
    assert editor.session is original and editor.selection == {'6000'}


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('operation', ['shift', 'snapped_shift', 'space'])
def test_effectively_unchanged_times_preserve_simultaneous_events_and_redo(
    packed: bool, operation: str
) -> None:
    from maus.domain.packed import PackedEvents
    from maus.domain.timeline import TimelineEditor

    events = tuple(
        replace(event, time=timestamp)
        for event, timestamp in zip(session().events, (0, 0, 10), strict=True)
    )
    original = replace(session(), events=PackedEvents(events) if packed else events)
    editor = TimelineEditor(original)
    editor.select(['down', 'up'])
    editor.delete(['up'])
    editor.undo()
    if operation == 'space':
        editor.space(editor.selection, 10)
    else:
        editor.shift(
            editor.selection,
            1 if operation == 'snapped_shift' else 0,
            snap_ms=10 if operation == 'snapped_shift' else 0,
        )
    assert editor.session is original
    assert editor.selection == {'down', 'up'}
    assert not editor.dirty and not editor.can_undo and editor.can_redo
    assert not editor.warnings
    editor.redo()
    assert [event.id for event in editor.session.events] == ['down', 'drag']


@pytest.mark.parametrize('packed', [False, True])
def test_spacing_changes_only_effective_times_and_reconciles_new_collisions(
    packed: bool,
) -> None:
    from maus.domain.packed import PackedEvents
    from maus.domain.timeline import TimelineEditor

    events = (
        replace(session().events[0], time=0),
        replace(session().events[1], time=0),
        replace(session().events[2], time=8),
        Event('occupied', 10, Grid(0.5, 0.5), Action('move', 'right', ())),
    )
    original = replace(session(), events=PackedEvents(events) if packed else events)
    editor = TimelineEditor(original)
    editor.select(['up', 'down'])
    editor.space(editor.selection, 10)
    edited = editor.session
    assert [(event.id, event.time) for event in edited.events] == [
        ('down', 0),
        ('drag', 0),
        ('occupied', 10),
        ('up', 11),
    ]
    assert editor.warnings == ('Event up moved from 10 to 11 ms to avoid a collision.',)
    assert editor.selection == {'down', 'up'} and editor.dirty
    editor.undo()
    assert editor.session is original and not editor.can_undo and not editor.dirty
    editor.redo()
    assert editor.session is edited and editor.selection == {'down', 'up'}


@pytest.mark.parametrize('packed', [False, True])
def test_unchanged_shift_still_validates_all_selected_ids(packed: bool) -> None:
    from maus.domain.packed import PackedEvents
    from maus.domain.timeline import TimelineEditor

    original = session()
    if packed:
        original = replace(original, events=PackedEvents(original.events))
    editor = TimelineEditor(original)
    with pytest.raises(ValueError, match='Unknown event IDs: absent'):
        editor.shift(['down', 'absent'], 0)
    assert editor.session is original and not editor.can_undo
