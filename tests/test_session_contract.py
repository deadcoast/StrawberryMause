from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata

FIXTURE = Path(__file__).parents[1] / 'examples/minimal.maus.json'
INVALID = Path(__file__).parent / 'fixtures/session-invalid.json'
CASES = json.loads(INVALID.read_text(encoding='utf-8'))


def test_optional_checksum_uses_rfc8785_and_detects_tampering() -> None:
    from maus.domain.session import events_checksum, with_checksum

    empty = MausDataMap(
        Header('1.0', 'created', 0, (100, 100)), (), Metadata((), '', '')
    )
    assert events_checksum(empty.events) == (
        'sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'
    )
    original = MausDataMap.from_json(FIXTURE.read_text(encoding='utf-8'))
    signed = with_checksum(original)
    assert signed.header.checksum is not None
    assert MausDataMap.from_json(signed.to_json()) == signed
    assert 'checksum' not in json.loads(original.to_json())['header']
    tampered = json.loads(signed.to_json())
    tampered['events'][0]['grid']['x'] = 0.123
    with pytest.raises(ValueError, match='checksum'):
        MausDataMap.from_json(json.dumps(tampered))


@pytest.mark.parametrize('checksum', [None, '', 'sha256:bad', 'md5:' + '0' * 64])
def test_rejects_malformed_wire_checksum(checksum: str | None) -> None:
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    data['header']['checksum'] = checksum
    with pytest.raises(ValueError):
        MausDataMap.from_json(json.dumps(data))


def test_shared_checksum_fixture_matches_literal_canonical_bytes() -> None:
    import hashlib

    import rfc8785

    path = Path(__file__).parent / 'fixtures/session-checksum.json'
    signed = MausDataMap.from_json(path.read_text(encoding='utf-8'))
    literal = (
        '[{"action":{"button":"left","modifiers":["ctrl"],"type":"drag"},'
        '"grid":{"x":1e-7,"y":0},"id":"mouse-\U0001f42d",'
        '"time":9007199254740991}]'
    ).encode('utf-8')
    assert signed.header.checksum == (
        'sha256:36f1cd919cf3517b0ef80e24fcf29b21b915d483e95490df4fbb419ab9306718'
    )
    assert signed.header.checksum == 'sha256:' + hashlib.sha256(literal).hexdigest()
    assert rfc8785.dumps(json.loads(signed.to_json())['events']) == literal


@pytest.mark.parametrize('case', CASES, ids=[case['name'] for case in CASES])
def test_rejects_shared_malformed_cases(case: dict[str, Any]) -> None:
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    target = data
    for part in case['path'][:-1]:
        target = target[part]
    target[case['path'][-1]] = case['value']
    with pytest.raises(ValueError):
        MausDataMap.from_json(json.dumps(data))


@pytest.mark.parametrize('coordinate', [float('nan'), float('inf'), -float('inf')])
def test_rejects_nonfinite_coordinate(coordinate: float) -> None:
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    data['events'][0]['grid']['x'] = coordinate
    with pytest.raises(ValueError):
        MausDataMap.from_json(json.dumps(data))


def test_roundtrip_equality_and_public_compatibility() -> None:
    from maus.python.core.maus_data_map import MausDataMap as LegacyMap

    assert LegacyMap is MausDataMap
    session = MausDataMap.from_json(FIXTURE.read_text(encoding='utf-8'))
    assert MausDataMap.from_json(session.to_json()) == session
    assert session.events[0].grid == Grid(0.5, 0.5)
    assert isinstance(session.events, tuple)
    assert isinstance(session.events[0].action.modifiers, tuple)
    with pytest.raises(FrozenInstanceError):
        session.header.duration = 1000  # type: ignore[misc]
    assert not hasattr(session.events[0], '__dict__')


def test_constructor_copies_mutable_collections() -> None:
    mods = ['shift']
    tags = ['example']
    # Legacy lists remain accepted at runtime and are detached during construction.
    action = Action('click', 'left', mods)  # type: ignore[arg-type]
    event = Event('one', 0, Grid(0.5, 0.5), action)
    events = [event]
    session = MausDataMap(
        Header('1.0', '0', 0, (100, 100)),
        events,  # type: ignore[arg-type]
        Metadata(tags, '', ''),  # type: ignore[arg-type]
    )
    mods.clear()
    tags.clear()
    events.clear()
    assert session.events == (event,)
    assert event.action.modifiers == ('shift',)
    assert session.metadata.tags == ('example',)


def test_defaults_and_supported_patch_spelling() -> None:
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    data['header']['version'] = '1.0.0'
    del data['header']['origin']
    del data['metadata']
    del data['events'][0]['action']['modifiers']
    session = MausDataMap.from_json(json.dumps(data))
    assert session.header.origin == (0, 0)
    assert session.metadata == Metadata((), '', '')
    assert session.events[0].action.modifiers == ()


@pytest.mark.parametrize('field', ['header', 'events'])
def test_rejects_missing_required_fields(field: str) -> None:
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    del data[field]
    with pytest.raises(ValueError):
        MausDataMap.from_json(json.dumps(data))


def test_integral_json_number_spellings_match_javascript() -> None:
    # JSON has one number type: these exact values are mathematical integers.
    text = FIXTURE.read_text(encoding='utf-8')
    text = text.replace('"time": 100', '"time": 1e2')
    text = text.replace('"duration": 250', '"duration": 250.0')
    session = MausDataMap.from_json(text)
    assert session.events[0].time == 100
    assert type(session.events[0].time) is int
    assert type(session.header.duration) is int
