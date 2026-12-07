"""Timeline edits preserve identity, ordering, pairing diagnostics and undo."""

from dataclasses import replace

import pytest

from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata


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
