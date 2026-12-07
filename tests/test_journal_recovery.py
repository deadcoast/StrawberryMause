from __future__ import annotations

import gc
import hashlib
import json
import tracemalloc
from collections.abc import Iterable
from itertools import chain
from pathlib import Path

import pytest

from maus.application.recording_journal import JOURNAL_FORMAT, read_recovery
from maus.domain.packed import PackedEventBuilder, PackedEvents
from maus.domain.session import Metadata
from maus.domain.timeline import TimelineEditor


def _line(value: dict[str, object]) -> bytes:
    return (json.dumps(value, separators=(',', ':')) + '\n').encode()


def _event(index: int, timestamp: int) -> dict[str, object]:
    return {
        'id': f'{index:08x}-1234-5678-9012-123456789abc',
        'time': timestamp,
        'grid': {'x': (index % 1920) / 1920, 'y': ((index * 7) % 1080) / 1080},
        'action': {'type': 'move', 'button': 'left', 'modifiers': []},
    }


def _write_journal(
    path: Path,
    events: Iterable[dict[str, object]],
    duration: int,
    *,
    footer: bool = True,
) -> None:
    digest = hashlib.sha256()
    count = 0
    with path.open('wb') as stream:
        stream.write(
            _line(
                {
                    'type': 'header',
                    'format': JOURNAL_FORMAT,
                    'header': {
                        'version': '1.0',
                        'created': '2026-09-15T00:00:00+00:00',
                        'duration': 0,
                        'resolution': [1920, 1080],
                        'origin': [0, 0],
                    },
                    'metadata': {'tags': [], 'description': '', 'author': 'initial'},
                }
            )
        )
        for event in events:
            raw = _line({'type': 'event', 'event': event})
            stream.write(raw)
            digest.update(raw)
            count += 1
        if footer:
            stream.write(
                _line(
                    {
                        'type': 'end',
                        'duration_ms': duration,
                        'events': count,
                        'sha256': digest.hexdigest(),
                        'metadata': {
                            'tags': ['recovered'],
                            'description': 'Final recording metadata',
                            'author': 'final',
                        },
                    }
                )
            )


@pytest.mark.parametrize('reverse', [False, True])
def test_long_recovery_retains_compact_storage_through_editor_adoption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    count = 40_000
    path = tmp_path / 'long.journal'
    _write_journal(
        path,
        (
            _event(index, (count - index - 1 if reverse else index) * 8)
            for index in range(count)
        ),
        count * 8,
    )

    def forbidden_insertion(self: PackedEventBuilder, event: object) -> None:
        raise AssertionError('Recovery must not repeatedly rebuild ordered storage')

    monkeypatch.setattr(PackedEventBuilder, 'insert_ordered', forbidden_insertion)
    gc.collect()
    tracemalloc.start()
    try:
        result = read_recovery(path)
        editor = TimelineEditor(result.session)
        editor.load(result.session, saved=False)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # Reverse recovery also retains one required diagnostic for each inversion.
    assert peak < (10_000_000 if reverse else 4_000_000)
    assert type(result.session.events) is PackedEvents
    assert editor.session is result.session and editor.dirty
    assert len(result.session.events) == count
    assert result.session.events.time_at(0) == 0
    assert result.session.events.time_at(-1) == (count - 1) * 8
    expected_first = count - 1 if reverse else 0
    expected_last = 0 if reverse else count - 1
    assert result.session.events[0].id == _event(expected_first, 0)['id']
    assert result.session.events[-1].id == _event(expected_last, 0)['id']
    assert len(result.issues) == (count - 1 if reverse else 0)
    assert result.session.header.duration == count * 8


def test_recovery_keeps_first_valid_ids_and_exact_diagnostics_and_footer(
    tmp_path: Path,
) -> None:
    path = tmp_path / 'mixed.journal'
    invalid = {**_event(2, 999), 'grid': {'x': 2, 'y': 0}}
    records = [
        invalid,
        _event(1, 30),
        _event(2, 20),
        _event(1, 10),
        _event(3, 20),
        _event(4, 20),
        _event(5, 15),
    ]
    _write_journal(path, records, 25)
    with path.open('ab') as stream:
        stream.write(_line({'type': 'event', 'event': _event(6, 40)}))
    before = path.read_bytes()
    result = read_recovery(path)
    assert [event.id for event in result.session.events] == [
        _event(index, 0)['id'] for index in (5, 2, 3, 4, 1)
    ]
    assert result.session.events[-1].time == 30
    assert result.session.header.duration == 30
    assert result.session.metadata == Metadata(
        ('recovered',), 'Final recording metadata', 'final'
    )
    # Invalid/duplicate event records still participate in the raw-byte checksum
    # and count. The duplicate is diagnosed before any order check for that row.
    assert result.issues == (
        'Line 2: Grid coordinates must be finite numbers in 0..1',
        'Line 4: out-of-order event re-indexed',
        f'Line 5: Duplicate event ID {_event(1, 0)["id"]}; first retained',
        'Line 8: out-of-order event re-indexed',
        'Line 10: Record after end marker',
        'End duration shorter than events; extended to last valid event',
    )
    assert path.read_bytes() == before


def test_equal_time_recovery_is_stable_across_sorted_runs(tmp_path: Path) -> None:
    path = tmp_path / 'ties.journal'
    count = 9000
    _write_journal(
        path,
        chain(
            (_event(index, 100 if index == 0 else 42) for index in range(count)),
            [_event(5000, 0)],
        ),
        100,
    )
    result = read_recovery(path)
    assert [event.id for event in result.session.events] == [
        _event(index, 0)['id'] for index in (*range(1, count), 0)
    ]
    assert result.issues == (
        'Line 3: out-of-order event re-indexed',
        f'Line 9002: Duplicate event ID {_event(5000, 0)["id"]}; first retained',
    )


def test_recovery_retains_exact_generic_and_case_distinct_ids(tmp_path: Path) -> None:
    path = tmp_path / 'identifiers.journal'
    identifiers = (
        'café',
        'cafe\u0301',
        'surrogate-\ud800',
        'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
        'AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA',
        'custom-☃',
    )
    records = [
        {**_event(index, 30 if index == 0 else 10), 'id': identifier}
        for index, identifier in enumerate(identifiers)
    ]
    records.append({**_event(100, 0), 'id': identifiers[2]})
    _write_journal(path, records, 30)
    result = read_recovery(path)
    assert tuple(event.id for event in result.session.events) == (
        *identifiers[1:],
        identifiers[0],
    )
    assert result.issues == (
        'Line 3: out-of-order event re-indexed',
        f'Line 8: Duplicate event ID {identifiers[2]}; first retained',
    )


def test_late_disorder_preserves_ids_from_sealed_ordered_prefix(tmp_path: Path) -> None:
    path = tmp_path / 'late-disorder.journal'
    _write_journal(
        path,
        chain(
            (_event(index, index * 8) for index in range(5000)),
            [_event(7000, 13), _event(4096, 0)],
        ),
        40_000,
    )
    result = read_recovery(path)
    assert len(result.session.events) == 5001
    assert [event.time for event in result.session.events[:4]] == [0, 8, 13, 16]
    assert result.session.events[4097].id == _event(4096, 0)['id']
    assert result.session.events[4097].time == 4096 * 8
    assert result.issues == (
        'Line 5002: out-of-order event re-indexed',
        f'Line 5003: Duplicate event ID {_event(4096, 0)["id"]}; first retained',
    )


def test_truncated_recovery_preserves_source_and_infers_observed_duration(
    tmp_path: Path,
) -> None:
    path = tmp_path / 'truncated.journal'
    _write_journal(path, [_event(1, 80), _event(2, 20)], 100, footer=False)
    with path.open('ab') as stream:
        stream.write(b'{"type":"event","event":')
    before = path.read_bytes()
    result = read_recovery(path)
    assert [event.time for event in result.session.events] == [20, 80]
    assert result.session.header.duration == 80
    assert result.session.metadata.author == 'initial'
    assert len(result.issues) == 3
    assert result.issues[0] == 'Line 3: out-of-order event re-indexed'
    assert result.issues[1].startswith('Line 4: ')
    assert result.issues[-1].startswith('Missing end record;')
    assert path.read_bytes() == before
