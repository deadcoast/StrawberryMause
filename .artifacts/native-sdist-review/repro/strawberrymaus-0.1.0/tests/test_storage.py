"""PAC-007 disk publication and explicit recovery boundaries."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import cast

import pytest

from maus.application.storage import load_session, save_session
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata


def recording() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14T00:00:00Z', 100, (1920, 1080)),
        (Event('one', 50, Grid(0.5, 0.5), Action('move', 'left', ())),),
        Metadata(('test',), 'A session', 'Tester'),
    )


def test_saved_session_reopens_equivalently(tmp_path: Path) -> None:
    path = tmp_path / 'saved.maus'
    save_session(path, recording())
    assert load_session(path) == recording()
    assert list(tmp_path.iterdir()) == [path]


def test_journal_recovery_preserves_final_recording_metadata(tmp_path: Path) -> None:
    from maus.application.recording_journal import RecordingJournal, read_recovery

    session = recording()
    final = Metadata(('incomplete-gesture',), 'Stopped during drag', 'Tester')
    path = tmp_path / 'recording.journal'
    journal = RecordingJournal(path, session.header, session.metadata)
    journal.append(session.events[0])
    journal.close(session.header.duration, metadata=final)
    recovered = read_recovery(path)
    assert recovered.issues == ()
    assert recovered.session.metadata == final
    assert recovered.session.events == session.events


@pytest.mark.parametrize('operation', ['fsync', 'replace'])
def test_failed_save_preserves_original_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    path = tmp_path / 'saved.maus'
    path.write_bytes(b'original bytes must survive')

    def fail(*args: object) -> None:
        raise OSError('injected disk fault')

    monkeypatch.setattr(os, operation, fail)
    with pytest.raises(OSError, match='injected disk fault'):
        save_session(path, recording())
    assert path.read_bytes() == b'original bytes must survive'
    assert list(tmp_path.iterdir()) == [path]


def test_load_does_not_silently_repair_corrupt_session(tmp_path: Path) -> None:
    path = tmp_path / 'broken.maus'
    original = b'{"header":'
    path.write_bytes(original)
    with pytest.raises(ValueError):
        load_session(path)
    assert path.read_bytes() == original


def test_recording_journal_roundtrip_and_exclusive_create(tmp_path: Path) -> None:
    from maus.application.recording_journal import RecordingJournal, read_recovery

    path = tmp_path / 'recording.jsonl'
    original = recording()
    journal = RecordingJournal(path, original.header, original.metadata, flush_every=1)
    with pytest.raises(FileExistsError):
        RecordingJournal(path, original.header, original.metadata)
    journal.append(original.events[0])
    journal.close(duration_ms=100)
    result = read_recovery(path)
    assert result.session == original
    assert result.issues == ()


def test_journal_recovery_retains_valid_events_with_explicit_diagnostics(
    tmp_path: Path,
) -> None:
    from maus.application.recording_journal import RecordingJournal, read_recovery

    path = tmp_path / 'partial.jsonl'
    original = recording()
    journal = RecordingJournal(path, original.header, original.metadata)
    journal.append(original.events[0])
    journal.close()
    lines = path.read_bytes().splitlines(keepends=True)
    event = asdict(original.events[0])
    earlier = {**event, 'id': 'earlier', 'time': 10}
    path.write_bytes(
        b''.join(lines[:2])
        + b'{broken json}\n'
        + lines[1]
        + (json.dumps({'type': 'event', 'event': earlier}) + '\n').encode()
        + b'{"type":"event","event":'
    )
    before = path.read_bytes()
    result = read_recovery(path)
    assert [event.id for event in result.session.events] == ['earlier', 'one']
    assert any('duplicate' in issue.lower() for issue in result.issues)
    assert any('order' in issue.lower() for issue in result.issues)
    assert any('line 3' in issue.lower() for issue in result.issues)
    assert any('end record' in issue.lower() for issue in result.issues)
    assert path.read_bytes() == before


def test_journal_rejects_invalid_append_before_writing(tmp_path: Path) -> None:
    from maus.application.recording_journal import RecordingJournal

    original = recording()
    path = tmp_path / 'recording.jsonl'
    journal = RecordingJournal(path, original.header, original.metadata, flush_every=1)
    journal.append(original.events[0])
    before = path.read_bytes()
    with pytest.raises(ValueError, match='Duplicate'):
        journal.append(original.events[0])
    assert path.read_bytes() == before
    journal.close()


def test_explicit_legacy_grid_migration_preserves_source(tmp_path: Path) -> None:
    from maus.application.storage import migrate_legacy_grid

    source = tmp_path / 'legacy.maus'
    target = tmp_path / 'normalized.maus'
    legacy = json.loads(recording().to_json())
    legacy['events'][0]['grid'] = {'x': 50, 'y': 100}
    source.write_text(json.dumps(legacy), encoding='utf-8')
    before = source.read_bytes()
    with pytest.raises(TypeError):
        cast(Callable[..., object], migrate_legacy_grid)(source, target)
    with pytest.raises(ValueError, match='separate'):
        migrate_legacy_grid(source, source, grid_size=100)
    result = migrate_legacy_grid(source, target, grid_size=100)
    assert result.session.events[0].grid == Grid(0.5, 1.0)
    assert result.session.header.version == '1.0.0'
    assert result.steps
    assert len(result.source_sha256) == 64
    assert source.read_bytes() == before
    assert load_session(target) == result.session


def test_migration_refuses_incompatible_major_and_bad_grid_size(tmp_path: Path) -> None:
    from maus.application.storage import migrate_legacy_grid

    source = tmp_path / 'legacy.maus'
    target = tmp_path / 'target.maus'
    legacy = json.loads(recording().to_json())
    legacy['header']['version'] = '2.0.0'
    source.write_text(json.dumps(legacy))
    with pytest.raises(ValueError, match='version'):
        migrate_legacy_grid(source, target, grid_size=100)
    assert not target.exists()
    with pytest.raises(ValueError):
        migrate_legacy_grid(source, target, grid_size=0)


def test_explicit_session_repair_isolates_corrupt_and_truncated_segments(
    tmp_path: Path,
) -> None:
    from maus.application.integrity import repair_session

    path = tmp_path / 'corrupt.maus'
    original = json.loads(recording().to_json())
    event = original['events'][0]
    earlier = {**event, 'id': 'earlier', 'time': 10}
    text = (
        '{"header":'
        + json.dumps(original['header'])
        + ',"events":['
        + json.dumps(event)
        + ',{broken},'
        + json.dumps(earlier)
        + ',{"id":"truncated"'
    )
    path.write_text(text)
    before = path.read_bytes()
    result = repair_session(path)
    assert [event.id for event in result.session.events] == ['earlier', 'one']
    assert any('event 2' in issue.lower() for issue in result.issues)
    assert any('truncated' in issue.lower() for issue in result.issues)
    assert any('order' in issue.lower() for issue in result.issues)
    assert path.read_bytes() == before


def test_session_repair_reports_checksum_mismatch_and_recomputes_candidate(
    tmp_path: Path,
) -> None:
    from maus.application.integrity import repair_session
    from maus.domain.session import with_checksum

    path = tmp_path / 'tampered.maus'
    data = json.loads(with_checksum(recording()).to_json())
    data['events'][0]['grid']['x'] = 0.25
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='checksum'):
        load_session(path)
    result = repair_session(path)
    assert any('checksum' in issue.lower() for issue in result.issues)
    assert result.session.header.checksum != data['header']['checksum']
    assert MausDataMap.from_json(result.session.to_json()) == result.session


def test_partial_temp_write_failure_keeps_existing_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_create = tempfile.NamedTemporaryFile
    target = tmp_path / 'original.maus'
    target.write_bytes(b'original')

    def broken_temporary(
        *,
        mode: str,
        encoding: str,
        newline: str,
        dir: Path,
        prefix: str,
        suffix: str,
        delete: bool,
    ) -> object:
        stream = original_create(
            mode=mode,
            encoding=encoding,
            newline=newline,
            dir=dir,
            prefix=prefix,
            suffix=suffix,
            delete=delete,
        )
        write = stream.write

        def partial(text: str) -> int:
            write(text[:5])
            raise OSError('partial temporary write')

        monkeypatch.setattr(stream, 'write', partial)
        return stream

    monkeypatch.setattr(tempfile, 'NamedTemporaryFile', broken_temporary)
    with pytest.raises(OSError, match='partial temporary write'):
        save_session(target, recording())
    assert target.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [target]


def test_version_snapshot_never_overwrites_an_existing_milestone(
    tmp_path: Path,
) -> None:
    from maus.application.storage import save_version

    path = tmp_path / 'milestone.maus'
    save_version(path, recording())
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        save_version(path, recording())
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_repair_never_hides_invalid_checksum_or_trailing_comma(tmp_path: Path) -> None:
    from maus.application.integrity import repair_session

    data = json.loads(recording().to_json())
    data['header']['checksum'] = None
    path = tmp_path / 'broken.maus'
    path.write_text(json.dumps(data)[:-1] + ',}')
    result = repair_session(path)
    assert result.session.events == recording().events
    assert any('checksum' in issue.lower() for issue in result.issues)
    assert any('json' in issue.lower() for issue in result.issues)


def test_repair_retains_valid_integral_json_number_spellings(tmp_path: Path) -> None:
    from maus.application.integrity import repair_session

    path = tmp_path / 'integral.maus'
    path.write_text(recording().to_json().replace('"time": 50', '"time": 5e1'))
    assert load_session(path) == recording()
    result = repair_session(path)
    assert result.session == recording()
    assert result.issues == ()


def test_repair_reports_invalid_metadata_while_retaining_events(tmp_path: Path) -> None:
    from maus.application.integrity import repair_session

    path = tmp_path / 'metadata.maus'
    data = json.loads(recording().to_json())
    data['metadata'] = {'tags': False}
    path.write_text(json.dumps(data))
    result = repair_session(path)
    assert result.session.events == recording().events
    assert result.session.metadata == Metadata((), '', '')
    assert any('metadata' in issue.lower() for issue in result.issues)


def test_journal_abort_and_incompatible_version_are_explicit(tmp_path: Path) -> None:
    from maus.application.recording_journal import RecordingJournal, read_recovery

    path = tmp_path / 'aborted.jsonl'
    original = recording()
    journal = RecordingJournal(path, original.header, original.metadata)
    journal.append(original.events[0])
    journal.abort()
    recovered = read_recovery(path)
    assert recovered.session == original
    assert any('end record' in issue for issue in recovered.issues)
    data = path.read_text().replace(
        'maus-recording-journal/1', 'maus-recording-journal/2'
    )
    path.write_text(data)
    with pytest.raises(ValueError, match='version'):
        read_recovery(path)


def test_saving_packed_recording_streams_without_expanding_all_events(
    tmp_path: Path,
) -> None:
    import tracemalloc

    from maus.domain.packed import PackedEvents

    events = PackedEvents(
        Event(str(index), index, Grid(0.25, 0.75), Action('move', 'left', ()))
        for index in range(10000)
    )
    session = MausDataMap(
        Header('1.0', 'created', 10000, (100, 100)), events, Metadata((), '', '')
    )
    tracemalloc.start()
    try:
        save_session(tmp_path / 'large.maus', session)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4_000_000
    assert load_session(tmp_path / 'large.maus') == session


def test_verified_pipeline_can_avoid_duplicate_journal_index(tmp_path: Path) -> None:
    from maus.application.recording_journal import RecordingJournal, read_recovery
    from maus.domain.capture import EventPipeline, RawMouseEvent
    from maus.domain.geometry import ScreenSpec

    pipeline = EventPipeline(ScreenSpec(100, 100), clock=lambda: 1.0, start_ms=0)
    initial = pipeline.snapshot()
    path = tmp_path / 'verified.maus-journal'
    journal = RecordingJournal(
        path, initial.header, initial.metadata, trusted_producer=True
    )
    for index in range(100):
        journal.append(
            pipeline.process(RawMouseEvent(50, 50, 'left', 'move', (), index))
        )
    journal.close(1000)
    assert read_recovery(path).session == pipeline.snapshot()
