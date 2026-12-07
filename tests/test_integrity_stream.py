"""Diagnostic repair keeps source bytes and bounded, compact recovered values."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import pytest

from maus.application.integrity import repair_session
from maus.domain.packed import PackedEvents
from maus.domain.session import MausDataMap

HEADER = '{"version":"1.0","created":"test","duration":100,"resolution":[10,20]}'
EVENT = (
    '{"id":"one","time":10,"grid":{"x":0.25,"y":0.75},'
    '"action":{"type":"move","button":"left"}}'
)
DOCUMENT = '{"header":' + HEADER + ',"events":[' + EVENT + ']}'


class BoundedStream(StringIO):
    def __init__(self, value: str, chunk: int) -> None:
        super().__init__(value)
        self.chunk = chunk

    def read(self, size: int | None = -1) -> str:
        assert size is not None and 0 < size <= 65536, (
            'Repair must request bounded text chunks'
        )
        return super().read(min(size, self.chunk))


@pytest.mark.parametrize('chunk', [1, 2, 3, 7, 64, 65536])
def test_streamed_repair_preserves_balanced_segments_first_fields_and_issue_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    early = EVENT.replace('one', 'early').replace('"x":0.25', '"x":0.25,"x":0.9')
    later = EVENT.replace('one', 'later').replace('"time":10', '"time":140')
    tied = EVENT.replace('one', 'tied')
    wire = (
        '{"events":['
        + later
        + ',{broken},'
        + early
        + ','
        + later
        + ','
        + tied
        + '],"header":'
        + HEADER.replace('"duration":100', '"duration":100,"duration":999')
        + ',"metadata":{"tags":false}}'
    )
    path = tmp_path / 'damaged.maus'
    path.write_text(wire, encoding='utf-8')
    body = path.read_bytes()
    original_open = Path.open

    def open_file(
        file: Path,
        mode: str = 'r',
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> object:
        if file == path and 'b' not in mode:
            return BoundedStream(wire, chunk)
        return original_open(file, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, 'open', open_file)
    result = repair_session(path)
    assert isinstance(result.session.events, PackedEvents)
    assert [event.id for event in result.session.events] == ['early', 'tied', 'later']
    assert [event.time for event in result.session.events] == [10, 10, 140]
    assert result.session.events[0].grid.x == 0.25
    assert result.session.header.duration == 140
    assert result.session.metadata.tags == ()
    assert result.issues[0].startswith('JSON parse error:')
    metadata_issue = next(
        i
        for i, issue in enumerate(result.issues)
        if issue.startswith('Invalid metadata')
    )
    event_issue = next(
        i for i, issue in enumerate(result.issues) if issue.startswith('Event ')
    )
    assert metadata_issue < event_issue
    assert any('Event 3: Duplicate field x' in issue for issue in result.issues)
    assert any('Event 3: out-of-order' in issue for issue in result.issues)
    assert any(
        'Event 4: excluded' in issue and 'Duplicate event ID' in issue
        for issue in result.issues
    )
    assert path.read_bytes() == body


@pytest.mark.parametrize('field', ['header', 'events'])
def test_first_invalid_root_value_is_not_replaced_by_later_valid_value(
    tmp_path: Path, field: str
) -> None:
    path = tmp_path / 'first.maus'
    path.write_text('{"' + field + '":null,' + DOCUMENT[1:], encoding='utf-8')
    with pytest.raises(ValueError, match='Repair requires'):
        repair_session(path)


@pytest.mark.parametrize(
    'second', ['{broken}', EVENT.replace('"time":10', '"time":10,"time":20')]
)
def test_duplicate_event_arrays_are_not_repaired_or_nested_diagnosed(
    tmp_path: Path, second: str
) -> None:
    path = tmp_path / 'duplicates.maus'
    path.write_text(DOCUMENT[:-1] + ',"events":[' + second + ']}', encoding='utf-8')
    result = repair_session(path)
    assert result.session == MausDataMap.from_json(DOCUMENT)
    assert any(
        issue == 'Duplicate field events; first occurrence retained'
        for issue in result.issues
    )
    assert not any(issue.startswith('Event ') for issue in result.issues)
    assert any(issue.startswith('JSON parse error:') for issue in result.issues) == (
        second == '{broken}'
    )


@pytest.mark.parametrize('tail', [',{"id":"unterminated', ',{"id":"unclosed"'])
def test_incomplete_tail_is_one_excluded_segment(tmp_path: Path, tail: str) -> None:
    path = tmp_path / 'tail.maus'
    path.write_text(DOCUMENT[:-2] + tail, encoding='utf-8')
    result = repair_session(path)
    assert result.session == MausDataMap.from_json(DOCUMENT)
    assert sum(issue.startswith('Event 2: excluded') for issue in result.issues) == 1
    assert any('Truncated events array' in issue for issue in result.issues)
    assert any('Truncated session object' in issue for issue in result.issues)


@pytest.mark.parametrize('number', ['1e9999999999999999999', '1e-9999999999999999999'])
def test_repair_number_failure_does_not_invent_global_json_syntax_error(
    tmp_path: Path, number: str
) -> None:
    invalid = EVENT.replace('"time":10', '"time":' + number)
    path = tmp_path / 'number.maus'
    path.write_text(DOCUMENT.replace(EVENT, invalid + ',' + EVENT), encoding='utf-8')
    result = repair_session(path)
    assert result.session == MausDataMap.from_json(DOCUMENT)
    assert len(result.issues) == 1 and result.issues[0].startswith('Event 1: excluded')
    assert 'number' in result.issues[0]


def test_repair_keeps_tolerant_whitespace_unknown_fields_and_scalar_prefix(
    tmp_path: Path,
) -> None:
    path = tmp_path / 'root.maus'
    wire = '{\u00a0"unknown":0,"unknown":1,' + DOCUMENT[1:-1] + ',"metadata":nulljunk}'
    path.write_text(wire, encoding='utf-8')
    result = repair_session(path)
    assert result.session == MausDataMap.from_json(DOCUMENT)
    assert (
        sum('Unknown field unknown excluded' in issue for issue in result.issues) == 2
    )
    assert any('Invalid metadata excluded' in issue for issue in result.issues)
    assert any('Top-level parse stopped' in issue for issue in result.issues)
    assert result.issues[0].startswith('JSON parse error:')


def test_invalid_utf8_after_stopped_root_parse_remains_visible(tmp_path: Path) -> None:
    path = tmp_path / 'encoding.maus'
    path.write_bytes(DOCUMENT.encode() + b' junk' + b' ' * 131072 + b'\xff')
    body = path.read_bytes()
    with pytest.raises(UnicodeDecodeError):
        repair_session(path)
    assert path.read_bytes() == body


@pytest.mark.parametrize('key', ['0', '1e2'])
def test_syntax_diagnostic_points_to_first_unquoted_property_character(
    tmp_path: Path, key: str
) -> None:
    path = tmp_path / 'unquoted-key.maus'
    prefix = DOCUMENT[:-1] + ','
    path.write_text(prefix + key + '"metadata":{}}', encoding='utf-8')
    result = repair_session(path)
    assert result.session == MausDataMap.from_json(DOCUMENT)
    assert result.issues[0] == (
        f'JSON parse error: Expected a JSON property name at character {len(prefix)}'
    )


def test_large_text_and_malformed_checksum_preserve_recovered_values(
    tmp_path: Path,
) -> None:
    data = json.loads(DOCUMENT)
    data['events'][0]['id'] = 'quote"slash\\\ud800\U0001f353' * 12000
    data['header']['checksum'] = None
    path = tmp_path / 'large-member.maus'
    path.write_text(json.dumps(data), encoding='utf-8-sig')
    body = path.read_bytes()
    # A surrogate ID is accepted without a checksum but cannot be RFC8785 signed.
    with pytest.raises(ValueError):
        repair_session(path)
    del data['header']['checksum']
    path.write_text(json.dumps(data), encoding='utf-8-sig')
    result = repair_session(path)
    assert result.session == MausDataMap.from_json(json.dumps(data))
    assert not result.issues
    assert body.startswith(b'\xef\xbb\xbf')


def test_large_repair_does_not_retain_decoded_events(tmp_path: Path) -> None:
    import tracemalloc

    count = 12000
    path = tmp_path / 'large.maus'
    with path.open('w', encoding='utf-8') as stream:
        stream.write('{"header":' + HEADER.replace('100', str(count)) + ',"events":[')
        for index in range(count):
            if index:
                stream.write(',')
            event = EVENT.replace('one', str(index)).replace(
                '"time":10', f'"time":{index}'
            )
            if index == 0:
                event = event.replace('"x":0.25', '"x":5')
            stream.write(event)
        stream.write(']}')
    tracemalloc.start()
    try:
        result = repair_session(path)
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert isinstance(result.session.events, PackedEvents), (retained, peak)
    assert len(result.session.events) == count - 1
    assert len(result.issues) == 1
    assert peak < 3_000_000
