"""Lossless compact capture storage with immutable snapshot behavior."""

from __future__ import annotations

import itertools
import math
import random
import struct
import uuid
from dataclasses import replace

import pytest

from maus.domain.packed import (
    PackedEventBuilder,
    PackedEvents,
    _decode_coordinates,
)
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata


def test_canonical_uuid_ids_pack_losslessly_and_other_spellings_stay_exact() -> None:
    identifiers = (
        'b698c714-1963-4908-96a1-8d0330b4c857',
        'B698C714-1963-4908-96A1-8D0330B4C857',
        'b698c7141963490896a18d0330b4c857',
        'generic-🐭',
        '\ud800',
    )
    events = tuple(
        Event(identifier, index, Grid(0.5, 0.5), Action('move', 'left', ()))
        for index, identifier in enumerate(identifiers)
    )
    packed = PackedEvents(events)
    assert tuple(packed) == events
    assert len(packed._chunks[0].ids) == 17 + sum(
        1 + len(identifier.encode('utf-8', errors='surrogatepass'))
        for identifier in identifiers[1:]
    )
    for index, identifier in enumerate(identifiers):
        assert packed.index_for_id(identifier) == index


def event(index: int, *, identifier: str | None = None) -> Event:
    return Event(
        identifier or f'event-{index}',
        index,
        Grid(index / 10000, 1e-7),
        Action('drag', 'right', ('cmd', 'shift')),
    )


def test_compact_sequence_preserves_values_and_generic_unicode_ids() -> None:
    values = (event(0, identifier='mouse-🐭'), event(1, identifier='arbitrary:/ID'))
    packed = PackedEvents(values)
    assert tuple(packed) == values
    assert packed == values and values == packed
    assert packed[-1] == values[-1]
    assert packed[:] == values
    assert packed[::-1] == values[::-1]
    assert packed[0].grid.y == 1e-7
    assert packed[0].action.modifiers == ('cmd', 'shift')
    with pytest.raises(IndexError):
        _ = packed[2]


def test_snapshots_remain_immutable_across_chunk_boundaries() -> None:
    builder = PackedEventBuilder()
    for index in range(1500):
        builder.append(event(index))
    snapshot = builder.snapshot()
    for index in range(1500, 5000):
        builder.append(event(index))
    later = builder.snapshot()
    assert len(snapshot) == 1500
    assert snapshot[-1] == event(1499)
    assert len(later) == 5000
    assert later[4096] == event(4096)
    assert not hasattr(snapshot, 'append')


def test_duplicate_and_unordered_appends_fail_without_changing_buffer() -> None:
    builder = PackedEventBuilder((event(10),))
    with pytest.raises(ValueError, match='Duplicate'):
        builder.append(event(11, identifier='event-10'))
    with pytest.raises(ValueError, match='ordered'):
        builder.append(event(9))
    assert tuple(builder) == (event(10),)


def test_explicit_ordered_insertion_preserves_stable_equal_times() -> None:
    builder = PackedEventBuilder((event(10), event(20)))
    before = builder.snapshot()
    builder.insert_ordered(event(10, identifier='second-at-ten'))
    builder.insert_ordered(event(5))
    assert [item.id for item in builder] == [
        'event-5',
        'event-10',
        'second-at-ten',
        'event-20',
    ]
    assert tuple(before) == (event(10), event(20))


def test_session_preserves_validated_compact_sequence_and_json_contract() -> None:
    packed = PackedEvents((event(0), event(1)))
    session = MausDataMap(
        Header('1.0', 'created', 1, (100, 100)), packed, Metadata((), '', '')
    )
    assert session.events is packed
    assert MausDataMap.from_json(session.to_json()) == session
    with pytest.raises(ValueError, match='Duration'):
        MausDataMap(Header('1.0', 'created', 0, (100, 100)), packed, session.metadata)


def test_builder_does_not_share_mutable_state_with_input_values() -> None:
    values = [event(1), event(2)]
    packed = PackedEvents(values)
    values.clear()
    assert len(packed) == 2
    assert hash(packed) == hash((event(1), event(2)))


def test_id_and_time_lookups_remain_stable_after_snapshot() -> None:
    builder = PackedEventBuilder(event(index) for index in range(5000))
    snapshot = builder.snapshot()
    builder.append(event(5000))
    for sequence in (builder, snapshot):
        assert sequence.time_at(4096) == 4096
        assert sequence.index_for_id('event-4096') == 4096
        assert sequence.index_for_id('missing') is None
    assert snapshot.index_for_id('event-5000') is None
    assert builder.index_for_id('event-5000') == 5000


def test_mutable_builder_retains_sequence_value_equality() -> None:
    values = (event(1), event(2))
    builder = PackedEventBuilder(values)
    assert builder == values and values == builder


def test_streamed_checksum_does_not_build_all_event_dictionaries() -> None:
    import tracemalloc

    from maus.domain.session import events_checksum

    tracemalloc.start()
    try:
        digest = events_checksum(event(index) for index in range(10000))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert digest.startswith('sha256:')
    assert peak < 4_000_000


def test_uuid_chunks_remove_redundant_offsets_without_changing_ids() -> None:
    values = tuple(event(index, identifier=str(uuid.uuid4())) for index in range(4096))
    packed = PackedEvents(values)
    chunk = packed._chunks[0]
    assert len(chunk.ids) == 16 * len(values)
    assert chunk.offsets == b''
    assert tuple(packed) == values
    for index, value in enumerate(values):
        assert packed.index_for_id(value.id) == index


@pytest.mark.parametrize(
    ('span', 'width'),
    [(0, 1), (255, 1), (256, 2), (65535, 2), (65536, 4), (2**32 - 1, 4), (2**32, 8)],
)
def test_time_delta_width_boundaries_are_exact(span: int, width: int) -> None:
    base = 2**53 - 1 - span
    values = tuple(
        Event(str(index), timestamp, Grid(0.0, 1.0), Action('move', 'left', ()))
        for index, timestamp in enumerate((base, base, base + span))
    )
    packed = PackedEvents(values)
    assert len(packed._chunks[0].times) == len(values) * width
    assert [packed.time_at(index) for index in range(3)] == [
        base,
        base,
        base + span,
    ]
    assert tuple(packed) == values


def test_coordinate_compression_preserves_ieee_bytes_across_cache_eviction() -> None:
    _decode_coordinates.cache_clear()
    rng = random.Random(471)
    special = (
        -0.0,
        0.0,
        math.nextafter(0.0, 1.0),
        math.nextafter(0.5, 1.0),
        math.nextafter(1.0, 0.0),
        1.0,
    )
    values = tuple(
        Event(
            str(index),
            index,
            Grid(special[index % 6], rng.random()),
            Action('move', 'left', ()),
        )
        for index in range(12289)
    )
    packed = PackedEvents(values)
    assert len(packed._chunks[0].coordinates) < 4096 * 16
    for index in (0, 4096, 8192, 12288, 1, 8193, 4097, 12287):
        expected, actual = values[index].grid, packed[index].grid
        assert struct.pack('=dd', actual.x, actual.y) == struct.pack(
            '=dd', expected.x, expected.y
        )
    assert tuple(packed) == values
    for expected_event, actual_event in zip(values, packed, strict=True):
        assert struct.pack(
            '=dd', actual_event.grid.x, actual_event.grid.y
        ) == struct.pack('=dd', expected_event.grid.x, expected_event.grid.y)
    assert _decode_coordinates.cache_info().currsize <= 2


def test_time_and_id_lookup_do_not_decode_coordinates() -> None:
    packed = PackedEvents(event(index) for index in range(5000))
    _decode_coordinates.cache_clear()
    for index in (0, 4095, 4096, 4999):
        assert packed.time_at(index) == index
        assert packed.index_for_id(f'event-{index}') == index
    assert _decode_coordinates.cache_info().misses == 0


def test_short_coordinate_chunk_uses_exact_uncompressed_fallback() -> None:
    packed = PackedEvents((event(1),))
    assert len(packed._chunks[0].coordinates) == 16
    assert packed[0] == event(1)


@pytest.mark.parametrize('length', [1, 254, 255, 65534, 65535])
def test_generic_id_offsets_cover_encoded_pool_boundaries(length: int) -> None:
    values = (event(1, identifier='x' * length), event(2, identifier='\ud800🐭'))
    packed = PackedEvents(values)
    assert tuple(packed) == values
    assert len(packed._chunks[0].offsets) < 3 * 8
    assert packed.index_for_id(values[1].id) == 1


def test_constant_and_many_distinct_actions_preserve_modifier_order() -> None:
    modifiers = [
        order
        for length in range(5)
        for order in itertools.permutations(('shift', 'ctrl', 'alt', 'cmd'), length)
    ]
    actions = [
        Action(kind, button, order)
        for kind in ('click', 'drag', 'release', 'move')
        for button in ('left', 'right', 'middle')
        for order in modifiers
    ]
    values = tuple(
        Event(str(index), index, Grid(0.5, 0.5), action)
        for index, action in enumerate(actions)
    )
    packed = PackedEvents(values)
    assert tuple(packed) == values
    constant = PackedEvents((event(1), event(2)))
    assert constant._chunks[0].actions == b''
    assert tuple(constant) == (event(1), event(2))


def test_replace_at_shares_unchanged_chunks_and_exact_identity_columns() -> None:
    packed = PackedEvents(event(i) for i in range(9000))
    changed = replace(packed[4096], grid=Grid(-0.0, math.nextafter(1.0, 0.0)))
    after = packed.replace_at({4096: changed})
    assert after._chunks[0] is packed._chunks[0]
    assert after._chunks[2] is packed._chunks[2]
    assert after._chunks[1] is not packed._chunks[1]
    for field in ('ids', 'offsets', 'times', 'actions'):
        assert getattr(after._chunks[1], field) is getattr(packed._chunks[1], field)
    assert after._index is packed._index
    assert after._ends is packed._ends
    assert after._actions is packed._actions
    assert struct.pack('=dd', after[4096].grid.x, after[4096].grid.y) == struct.pack(
        '=dd', changed.grid.x, changed.grid.y
    )
    assert packed[4096] == event(4096)
    assert after.index_for_id(changed.id) == 4096
    assert after.time_at(4096) == changed.time


def test_replace_at_changes_action_pool_without_mutating_older_snapshots() -> None:
    packed = PackedEvents(event(i) for i in range(5000))
    action = Action('release', 'middle', ('alt', 'ctrl'))
    updates = {i: replace(packed[i], action=action) for i in (0, 4095, 4999)}
    after = packed.replace_at(updates)
    updates.clear()
    assert after._actions == (*packed._actions, action)
    assert all(after[i].action == action for i in (0, 4095, 4999))
    assert after[1] == packed[1]
    assert after._chunks[0].coordinates is packed._chunks[0].coordinates
    assert packed[0].action != action
    assert (
        after.replace_at({1: replace(after[1], action=action)})._actions
        is after._actions
    )


def test_replace_at_rejects_invalid_indices_and_identity_changes_atomically() -> None:
    packed = PackedEvents((event(0), event(1)))
    for updates in (
        {-1: event(0)},
        {2: event(0)},
        {True: event(0)},
        {0.0: event(0)},
        {0: replace(event(0), id='changed')},
        {0: replace(event(0), time=1)},
        {0: replace(event(0), grid=Grid(0.5, 0.5)), 1: 'not an event'},
    ):
        with pytest.raises((ValueError, IndexError)):
            packed.replace_at(updates)  # type: ignore[arg-type]
    assert tuple(packed) == (event(0), event(1))
    assert packed.replace_at({}) is packed
    assert packed.replace_at({0: event(0)}) is packed


def test_replace_at_keeps_uuid_generic_ids_and_signed_zero() -> None:
    values = tuple(
        Event(identifier, 5, Grid(0.0, 0.0), Action('move', 'left', ()))
        for identifier in (str(uuid.uuid4()), 'duplicate-looking-🐭', '\ud800')
    )
    packed = PackedEvents(values)
    changed = packed.replace_at({0: replace(values[0], grid=Grid(-0.0, 0.0))})
    assert changed is not packed
    assert struct.pack('=d', changed[0].grid.x) == struct.pack('=d', -0.0)
    assert [item.id for item in changed] == [item.id for item in values]


def test_point_replacement_peak_is_bounded_by_chunk_not_session() -> None:
    import tracemalloc

    packed = PackedEvents(
        Event(str(i), i, Grid(0.5, 0.5), Action('move', 'left', ()))
        for i in range(50000)
    )
    changed = replace(packed[25000], grid=Grid(0.25, 0.75))
    tracemalloc.start()
    try:
        after = packed.replace_at({25000: changed})
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000
    assert after[25000] == changed


def test_shared_chunk_equality_only_decodes_changed_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.domain.packed import _Chunk

    packed = PackedEvents(event(i) for i in range(9000))
    after = packed.replace_at({4096: replace(packed[4096], grid=Grid(0.25, 0.75))})
    visited: list[int] = []
    original = _Chunk.event

    def read(chunk: _Chunk, index: int, actions: tuple[Action, ...]) -> Event:
        assert chunk is packed._chunks[1] or chunk is after._chunks[1]
        visited.append(index)
        return original(chunk, index, actions)

    monkeypatch.setattr(_Chunk, 'event', read)
    assert packed == packed
    assert not visited
    assert packed != after
    assert visited == [0, 0]


def test_replace_at_widens_action_codes_and_can_restore_constant_column() -> None:
    actions = [
        Action(kind, button, order)
        for kind in ('click', 'drag', 'release', 'move')
        for button in ('left', 'right', 'middle')
        for order in itertools.permutations(('shift', 'ctrl', 'alt', 'cmd'))
    ]
    packed = PackedEvents(
        Event(str(i), i, Grid(0.5, 0.5), actions[0 if i < 4096 else i - 4096])
        for i in range(4096 + len(actions))
    )
    changed = packed.replace_at({0: replace(packed[0], action=actions[256])})
    assert changed._actions is packed._actions
    assert changed._chunks[0].action_code == 'H'
    assert changed[0].action == actions[256]
    assert changed[1].action == actions[0]
    restored = changed.replace_at({0: packed[0]})
    assert restored._chunks[0].actions == b''
    assert restored == packed


def test_edited_snapshot_keeps_builder_copy_on_write_id_index() -> None:
    builder = PackedEventBuilder(event(i) for i in range(5000))
    original = builder.snapshot()
    changed = original.replace_at({0: replace(original[0], grid=Grid(0.9, 0.1))})
    builder.append(event(5000))
    assert changed.index_for_id('event-5000') is None
    assert original[0].grid != changed[0].grid
    assert changed._index.readonly


def test_extended_action_pool_equality_skips_unchanged_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.domain.packed import _Chunk

    packed = PackedEvents(event(i) for i in range(9000))
    altered = replace(packed[4096], action=Action('release', 'middle', ()))
    changed = packed.replace_at({4096: altered})
    restored = changed.replace_at({4096: packed[4096]})
    assert changed._actions != packed._actions
    allowed = {
        id(packed._chunks[1]),
        id(changed._chunks[1]),
        id(restored._chunks[1]),
    }
    visited: list[int] = []
    original = _Chunk.event

    def read(chunk: _Chunk, index: int, actions: tuple[Action, ...]) -> Event:
        assert id(chunk) in allowed, 'Unchanged shared chunk was decoded'
        visited.append(index)
        return original(chunk, index, actions)

    monkeypatch.setattr(_Chunk, 'event', read)
    assert packed != changed and changed != packed
    assert visited == [0, 0, 0, 0]
    assert restored == packed and packed == restored


def test_equality_compares_separate_nonprefix_action_pools_semantically() -> None:
    left = PackedEvents((event(0), event(1)))
    right = PackedEvents(
        (
            replace(event(0), action=Action('release', 'left', ())),
            event(1),
        )
    )
    assert left._chunks[0].constant_action == 0
    assert left._actions[0] != right._actions[0]
    assert left != right and right != left
