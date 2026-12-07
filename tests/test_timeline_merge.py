"""Merge streams packed sources without changing identity or editor semantics."""

from __future__ import annotations

import tracemalloc
from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID

import pytest

from maus.domain import timeline
from maus.domain.conflicts import merge_proposal
from maus.domain.packed import PackedEvents
from maus.domain.session import (
    MAX_INTEGER,
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    with_checksum,
)
from maus.domain.timeline import TimelineEditor


def event(identifier: str, time: int, kind: str = 'move') -> Event:
    return Event(identifier, time, Grid(0.25, 0.75), Action(kind, 'left', ()))


def session(
    values: Sequence[Event], *, packed: bool = True, duration: int = 100
) -> MausDataMap:
    return MausDataMap(
        Header('1.0', 'merge-test', duration, (1920, 1080)),
        PackedEvents(values) if packed else tuple(values),
        Metadata(('base', '', 'base'), 'Base notes', 'base-author'),
    )


def test_large_packed_merge_keeps_required_id_map_without_decoded_graph() -> None:
    count = 40000

    def source(start: int) -> MausDataMap:
        return MausDataMap(
            Header('1.0', 'merge-test', count * 7, (1920, 1080)),
            PackedEvents(
                Event(
                    str(UUID(int=start + index)),
                    index * 7,
                    Grid((index % 1920) / 1920, (index % 1080) / 1080),
                    Action('move', 'left', ()),
                )
                for index in range(count)
            ),
            Metadata((), '', ''),
        )

    base, incoming = source(0), source(count)
    editor = TimelineEditor(base)
    tracemalloc.start()
    try:
        mapping = editor.merge(incoming)
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 9_000_000, (retained, peak)
    assert isinstance(editor.session.events, PackedEvents)
    assert len(editor.session.events) == count * 2
    assert len(mapping) == count
    assert all(original == assigned for original, assigned in mapping.items())
    assert not editor.warnings
    merged = editor.session
    editor.undo()
    assert editor.session is base and not editor.dirty
    editor.redo()
    assert editor.session is merged


def test_tuple_base_ids_are_not_scanned_for_every_incoming_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count = 400
    base = session(
        tuple(event(f'base-{i}', i) for i in range(count)), packed=False, duration=count
    )
    incoming = session(
        tuple(event(f'incoming-{i}', i) for i in range(count)), duration=count
    )
    originals = {id(value) for value in base.events}
    reads = 0

    def attribute(value: Event, name: str) -> object:
        nonlocal reads
        if name == 'id' and id(value) in originals:
            reads += 1
        return object.__getattribute__(value, name)

    monkeypatch.setattr(Event, '__getattribute__', attribute)
    editor = TimelineEditor(base)
    editor.merge(incoming)
    assert reads < count * 10, reads
    assert len(editor.session.events) == count * 2
    editor.undo()
    assert editor.session is base


@pytest.mark.parametrize('packed', [False, True])
def test_merge_keeps_sequential_uuid_mapping_collisions_metadata_and_history(
    monkeypatch: pytest.MonkeyPatch, packed: bool
) -> None:
    base = with_checksum(
        session((event('shared', 0), event('reserved', 2)), packed=packed, duration=10)
    )
    incoming = replace(
        session(
            (event('shared', 0), event('future', 0), event('unique', 1)),
            packed=packed,
            duration=20,
        ),
        metadata=Metadata(
            ('incoming', 'base', ''), 'Incoming notes', 'incoming-author'
        ),
    )
    generated = iter(('reserved', 'future', 'future', 'replacement'))
    calls = []

    def identifier() -> str:
        value = next(generated)
        calls.append(value)
        return value

    monkeypatch.setattr(timeline.uuid, 'uuid4', identifier)
    editor = TimelineEditor(base)
    editor.select(('shared',))
    mapping = editor.merge(incoming, offset_ms=0)
    assert mapping == {'shared': 'future', 'future': 'replacement', 'unique': 'unique'}
    assert calls == ['reserved', 'future', 'future', 'replacement']
    assert [(value.id, value.time) for value in editor.session.events] == [
        ('shared', 0),
        ('future', 1),
        ('reserved', 2),
        ('replacement', 3),
        ('unique', 4),
    ]
    assert editor.warnings == (
        'Event future moved from 0 to 1 ms to avoid a collision.',
        'Event replacement moved from 0 to 3 ms to avoid a collision.',
        'Event unique moved from 1 to 4 ms to avoid a collision.',
    )
    assert editor.session.metadata == Metadata(
        ('base', '', 'incoming'), 'Base notes', 'base-author'
    )
    assert editor.session.header.duration == 20
    assert editor.session.header.checksum is None
    assert editor.selection == {'shared'} and editor.can_undo
    merged = editor.session
    editor.undo()
    assert editor.session is base and editor.selection == {'shared'}
    assert not editor.can_undo and editor.can_redo
    editor.redo()
    assert editor.session is merged and editor.selection == {'shared'}
    assert base.header.checksum is not None
    assert [value.id for value in incoming.events] == ['shared', 'future', 'unique']


def test_generic_commit_still_stable_sorts_changed_events() -> None:
    editor = TimelineEditor(session((event('base-a', 10), event('base-b', 10))))
    editor._commit(
        editor.session.events,
        'Unordered changes',
        changes=(
            event('late', 30),
            event('first', 10),
            event('second', 10),
            event('early', 2),
        ),
    )
    assert [(value.id, value.time) for value in editor.session.events] == [
        ('early', 2),
        ('base-a', 10),
        ('base-b', 10),
        ('first', 11),
        ('second', 12),
        ('late', 30),
    ]


@pytest.mark.parametrize(
    'failure', ['negative', 'shift_overflow', 'collision_overflow', 'uuid']
)
def test_failed_merge_keeps_session_selection_redo_and_existing_warnings(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    base = session((event('kept', 0), event('last', MAX_INTEGER)), duration=MAX_INTEGER)
    editor = TimelineEditor(base)
    editor.select(('kept',))
    editor.delete(('last',))
    editor.undo()
    editor.warnings = ('prior observation',)
    if failure == 'negative':
        incoming, offset = session((event('new', 0),)), -1
    elif failure == 'shift_overflow':
        incoming, offset = (
            session((event('new', MAX_INTEGER),), duration=MAX_INTEGER),
            1,
        )
    elif failure == 'collision_overflow':
        incoming, offset = (
            session((event('new', MAX_INTEGER),), duration=MAX_INTEGER),
            0,
        )
    else:
        incoming, offset = session((event('first', 1), event('kept', 2))), 0

        def fail_uuid() -> UUID:
            raise RuntimeError('UUID provider failed')

        monkeypatch.setattr(timeline.uuid, 'uuid4', fail_uuid)
    with pytest.raises((ValueError, RuntimeError)):
        editor.merge(incoming, offset_ms=offset)
    assert editor.session is base and editor.selection == {'kept'}
    assert not editor.can_undo and editor.can_redo
    assert editor.warnings == ('prior observation',)
    editor.redo()
    assert [value.id for value in editor.session.events] == ['kept']


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('policy', [None, 'keep-longest', 'prefer-latest'])
def test_merge_policy_provenance_survives_duplicate_ids_and_one_step_apply(
    monkeypatch: pytest.MonkeyPatch, packed: bool, policy: str | None
) -> None:
    base = session(
        (
            event('press', 0, 'click'),
            event('drag', 10, 'drag'),
            event('up', 50, 'release'),
        ),
        packed=packed,
    )
    incoming = session(
        (
            event('press', 0, 'click'),
            event('drag', 10, 'drag'),
            event('up', 40, 'release'),
        ),
        packed=packed,
    )
    generated = iter(('new-press', 'new-drag', 'new-up'))
    monkeypatch.setattr(timeline.uuid, 'uuid4', lambda: next(generated))
    proposal = merge_proposal(base, incoming, offset_ms=20, policy=policy)
    expected = {
        None: ('press', 'drag', 'new-press', 'new-drag', 'up', 'new-up'),
        'keep-longest': ('press', 'drag', 'up'),
        'prefer-latest': ('new-press', 'new-drag', 'new-up'),
    }
    assert tuple(value.id for value in proposal.preview.events) == expected[policy]
    assert proposal.apply(base) is proposal.preview
    assert proposal.revert(proposal.preview) is base
    editor = TimelineEditor(base)
    editor.apply_session(proposal.preview, 'Merge sessions')
    editor.undo()
    assert editor.session is base and not editor.can_undo


def test_empty_merge_keeps_events_checksum_and_noop_history() -> None:
    base = with_checksum(
        replace(session((event('kept', 2),)), metadata=Metadata((), '', ''))
    )
    incoming = replace(session((), duration=0), metadata=Metadata((), '', ''))
    editor = TimelineEditor(base)
    assert editor.merge(incoming, offset_ms=0) == {}
    assert editor.session is base and not editor.can_undo
    assert editor.session.header.checksum == base.header.checksum
