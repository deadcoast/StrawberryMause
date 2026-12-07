"""Strict saved-session streaming, compared with the public JSON contract."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import pytest

from maus.application.storage import load_session
from maus.domain.packed import PackedEvents
from maus.domain.session import MausDataMap

HEADER = '{"version":"1.0","created":"test","duration":100,"resolution":[10,20]}'
EVENT = (
    '{"id":"one","time":10,"grid":{"x":0.25,"y":0.75},'
    '"action":{"type":"move","button":"left"}}'
)
DOCUMENT = '{"header":' + HEADER + ',"events":[' + EVENT + ']}'


class BoundedStream(StringIO):
    def __init__(self, text: str, limit: int) -> None:
        super().__init__(text)
        self.limit = limit

    def read(self, size: int | None = -1) -> str:
        assert size is not None and 0 < size <= 65536, (
            'The reader must request bounded chunks'
        )
        return super().read(min(size, self.limit))


@pytest.mark.parametrize('chunk', [1, 2, 3, 7, 64, 65536])
def test_chunk_boundaries_preserve_values_and_checksum(chunk: int) -> None:
    from maus.application.session_reader import read_session
    from maus.domain.session import with_checksum

    data = json.loads(DOCUMENT)
    data['events'][0]['id'] = 'quote"slash\\\n\ud800\U0001f353'
    data['metadata'] = {'tags': ['a', 'a', ''], 'description': '}]"\\\r\n\t'}
    original = MausDataMap.from_json(json.dumps(data))
    text = with_checksum(MausDataMap.from_json(DOCUMENT)).to_json()
    for wire in (json.dumps(data), text):
        loaded = read_session(BoundedStream(wire, chunk))
        assert isinstance(loaded.events, PackedEvents)
        assert loaded == MausDataMap.from_json(wire)
    assert read_session(BoundedStream(json.dumps(data), chunk)) == original


@pytest.mark.parametrize(
    'prefix',
    [
        '"header":null,',
        '"header":NaN,',
        '"header":Infinity,',
        '"header":[],',
        '"events":{},',
        '"events":[null],',
        '"events":[' + EVENT + ',' + EVENT + '],',
        '"metadata":null,"metadata":{},',
    ],
)
def test_later_root_occurrence_supersedes_schema_error(prefix: str) -> None:
    from maus.application.session_reader import read_session

    wire = '{' + prefix + DOCUMENT[1:]
    assert read_session(BoundedStream(wire, 3)) == MausDataMap.from_json(wire)


@pytest.mark.parametrize(
    'wire',
    [
        DOCUMENT,
        '{"events":[],"header":' + HEADER + ',"events":[' + EVENT + ']}',
        '{"events":[' + EVENT + '],"metadata":{},"hea\\u0064er":' + HEADER + '}',
        DOCUMENT.replace('100', '1e2').replace('10,20', '10.0,20.0'),
        DOCUMENT.replace('"time":10', '"time":1e1'),
        DOCUMENT.replace('"x":0.25', '"x":-0.0'),
        DOCUMENT.replace('"id":"one"', '"id":"first","id":"last"'),
        DOCUMENT.replace('"y":0.75', '"y":0.7500000000000001'),
        ' \r\n\t' + DOCUMENT + '\r\n ',
    ],
)
def test_streamed_contract_matches_public_decoder(wire: str) -> None:
    from maus.application.session_reader import read_session

    assert read_session(BoundedStream(wire, 1)) == MausDataMap.from_json(wire)


@pytest.mark.parametrize(
    'wire',
    [
        '',
        '[]',
        '{}',
        DOCUMENT + '{}',
        DOCUMENT + '\u00a0',
        DOCUMENT[:-1] + ',}',
        DOCUMENT.replace('"header":', '"header" '),
        DOCUMENT.replace(',"events"', ' "events"'),
        DOCUMENT.replace('[' + EVENT + ']', '[' + EVENT + ',]'),
        DOCUMENT.replace('[' + EVENT + ']', '[' + EVENT + ' ' + EVENT + ']'),
        DOCUMENT.replace('"time":10', '"time":10.0000000000000001'),
        DOCUMENT.replace('"time":10', '"time":1e'),
        DOCUMENT.replace('"time":10', '"time":01'),
        DOCUMENT.replace('"x":0.25', '"x":NaN'),
        DOCUMENT.replace('"x":0.25', '"x":Infinity'),
        DOCUMENT.replace('"events":', '"unknown":'),
        DOCUMENT.replace('"created":"test"', '"checksum":null,"created":"test"'),
        DOCUMENT.replace('"time":10', '"time":101'),
        '{"header":01,' + DOCUMENT[1:],
        '{"header":' + '9' * 5000 + ',' + DOCUMENT[1:],
        DOCUMENT[:-1] + ',"events":null}',
        DOCUMENT[:-1] + ',"header":null}',
        DOCUMENT[:-1] + ',"metadata":null}',
        DOCUMENT[:-1] + ',"unexpected":null}',
        DOCUMENT.replace('[' + EVENT + ']', '[' + EVENT + ',' + EVENT + ']'),
        DOCUMENT.replace(
            '[' + EVENT + ']',
            '['
            + EVENT
            + ','
            + EVENT.replace('one', 'two').replace('"time":10', '"time":9')
            + ']',
        ),
    ],
)
def test_invalid_documents_stay_invalid(wire: str) -> None:
    from maus.application.session_reader import read_session

    with pytest.raises(ValueError):
        MausDataMap.from_json(wire)
    with pytest.raises(ValueError):
        read_session(BoundedStream(wire, 7))


def test_every_truncated_prefix_is_rejected() -> None:
    from maus.application.session_reader import read_session

    for end in range(len(DOCUMENT)):
        with pytest.raises(ValueError):
            read_session(BoundedStream(DOCUMENT[:end], 3))


def test_file_open_preserves_bom_and_returns_compact_events(tmp_path: Path) -> None:
    path = tmp_path / 'saved.maus'
    path.write_text(DOCUMENT, encoding='utf-8-sig')
    loaded = load_session(path)
    assert isinstance(loaded.events, PackedEvents)
    assert loaded == MausDataMap.from_json(DOCUMENT)


def test_member_larger_than_input_chunk_preserves_exact_text() -> None:
    from maus.application.session_reader import read_session

    data = json.loads(DOCUMENT)
    data['events'][0]['id'] = 'a\\"\U0001f353' * 20000
    data['metadata'] = {'description': 'abc\\}]"\n' * 40000}
    wire = json.dumps(data, ensure_ascii=False)
    assert read_session(BoundedStream(wire, 65536)) == MausDataMap.from_json(wire)


def test_final_header_checks_final_events_only() -> None:
    from maus.application.session_reader import read_session
    from maus.domain.session import with_checksum

    wire = with_checksum(MausDataMap.from_json(DOCUMENT)).to_json()
    bad = wire.replace('"time": 10', '"time": 11')
    with pytest.raises(ValueError, match='checksum mismatch'):
        read_session(BoundedStream(bad, 7))
    # An earlier mismatched pair can be superseded in either property order.
    replaced = '{"events":[],' + wire[1:]
    assert read_session(BoundedStream(replaced, 7)) == MausDataMap.from_json(wire)


def test_opening_large_session_does_not_retain_decoded_graph(tmp_path: Path) -> None:
    import tracemalloc

    from maus.application.storage import save_session
    from maus.domain.session import Action, Event, Grid, Header, Metadata

    count = 12000
    path = tmp_path / 'large.maus'
    source = MausDataMap(
        Header('1.0', 'allocation-test', count, (1920, 1080)),
        PackedEvents(
            Event(str(index), index, Grid(0.25, 0.75), Action('move', 'left', ()))
            for index in range(count)
        ),
        Metadata((), '', ''),
    )
    save_session(path, source)
    del source
    tracemalloc.start()
    try:
        loaded = load_session(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert isinstance(loaded.events, PackedEvents)
    assert len(loaded.events) == count
    assert loaded.events[-1].id == str(count - 1)
    assert peak < 2_500_000
