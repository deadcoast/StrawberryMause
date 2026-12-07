"""Explicit, diagnostic repair of session JSON; originals are never rewritten."""

from __future__ import annotations

import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from maus.domain.session import (
    Event,
    MausDataMap,
    _json_number,
    events_checksum,
    with_checksum,
)

from .recording_journal import RecoveryResult, _event, _first_fields


def _segments(text: str, start: int) -> tuple[list[str], int, bool]:
    """Split only at outer array boundaries, respecting quoted/nested JSON.

    Balanced malformed records can be isolated. An unclosed string/container
    consumes the remaining tail; guessing nested fragments as events is unsafe.
    """
    segments: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    beginning = start
    for position in range(start, len(text)):
        char = text[position]
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in '{[':
            depth += 1
        elif char == ']' and depth == 0:
            if text[beginning:position].strip():
                segments.append(text[beginning:position])
            return segments, position + 1, True
        elif char in '}]':
            depth -= 1
        elif char == ',' and depth == 0:
            segments.append(text[beginning:position])
            beginning = position + 1
    if text[beginning:].strip():
        segments.append(text[beginning:])
    return segments, len(text), False


def _document(text: str) -> tuple[dict[str, Any], list[str]]:
    position = 0
    fields: dict[str, Any] = {}
    issues: list[str] = []
    context = 'Document'
    decoder = json.JSONDecoder(
        parse_float=_json_number,
        object_pairs_hook=lambda pairs: _first_fields(pairs, issues, context),
    )
    try:
        json.loads(text)
    except ValueError as error:
        issues.append(f'JSON parse error: {error}')

    def whitespace() -> None:
        nonlocal position
        while position < len(text) and text[position].isspace():
            position += 1

    whitespace()
    if text[position : position + 1] != '{':
        raise ValueError('Repair requires a session JSON object')
    position += 1
    closed = False
    while position < len(text):
        whitespace()
        if text[position : position + 1] == '}':
            position += 1
            closed = True
            break
        try:
            key, position = decoder.raw_decode(text, position)
            if not isinstance(key, str):
                raise ValueError('Top-level property name must be text')
            context = key
            whitespace()
            if text[position : position + 1] != ':':
                raise ValueError('Missing property separator')
            position += 1
            whitespace()
            if key == 'events' and text[position : position + 1] == '[':
                value, position, complete = _segments(text, position + 1)
                if not complete:
                    issues.append('Truncated events array; incomplete tail isolated')
            else:
                value, position = decoder.raw_decode(text, position)
            if key in fields:
                issues.append(f'Duplicate field {key}; first occurrence retained')
            elif key not in ('header', 'events', 'metadata'):
                issues.append(f'Unknown field {key} excluded from repaired candidate')
            else:
                fields[key] = value
            whitespace()
            if text[position : position + 1] == ',':
                position += 1
            elif text[position : position + 1] not in ('}', ''):
                raise ValueError('Missing top-level field separator')
        except ValueError as error:
            issues.append(f'Top-level parse stopped at character {position}: {error}')
            break
    if not closed:
        issues.append(
            'Truncated session object; candidate uses recovered complete fields'
        )
    elif text[position:].strip():
        issues.append('Trailing data after session object excluded from candidate')
    return fields, issues


def repair_session(path: Path) -> RecoveryResult:
    """Return a repair candidate with every changed or lost segment reported.

    A valid known-version header remains mandatory. Malformed records and later
    duplicate IDs are excluded with diagnostics; valid events are stable-sorted.
    Any events checksum is checked and regenerated for the explicit candidate.
    This function never publishes; the caller must choose a different save path.
    """
    fields, issues = _document(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(fields.get('header'), dict):
        raise ValueError('Repair requires a complete valid header')
    if not isinstance(fields.get('events'), list):
        raise ValueError('Repair requires an identifiable events array')
    header = dict(fields['header'])
    supplied_checksum = 'checksum' in header
    checksum = header.pop('checksum', None)
    metadata = fields.get('metadata', {})
    initial = MausDataMap.from_dict({'header': header, 'events': []})
    try:
        initial = MausDataMap.from_dict(
            {'header': header, 'events': [], 'metadata': metadata}
        )
    except ValueError as error:
        issues.append(f'Invalid metadata excluded; empty defaults used ({error})')
    events: list[Event] = []
    ids: set[str] = set()
    previous = 0
    for number, raw in enumerate(fields['events'], 1):
        try:
            if not isinstance(raw, str):
                raise ValueError('Unrecoverable event segment')
            value = json.loads(
                raw,
                parse_float=_json_number,
                object_pairs_hook=partial(
                    _first_fields, issues=issues, context=f'Event {number}'
                ),
            )
            if not isinstance(value, dict):
                raise ValueError('Event must be an object')
            action = value.get('action')
            if isinstance(action, dict):
                action.setdefault('modifiers', [])
            event = _event(value)
            if event.id in ids:
                raise ValueError(f'Duplicate event ID {event.id}; first retained')
            if event.time < previous:
                issues.append(f'Event {number}: out-of-order timestamp re-indexed')
            events.append(event)
            ids.add(event.id)
            previous = event.time
        except (ValueError, TypeError, KeyError) as error:
            issues.append(f'Event {number}: excluded invalid segment ({error})')
    events.sort(key=lambda event: event.time)
    duration = max(initial.header.duration, events[-1].time if events else 0)
    if duration != initial.header.duration:
        issues.append('Header duration extended to cover last valid event')
    result = MausDataMap(
        replace(initial.header, duration=duration), tuple(events), initial.metadata
    )
    if supplied_checksum:
        if checksum != events_checksum(result.events):
            issues.append('Events checksum mismatch; recomputed for repaired candidate')
        result = with_checksum(result)
    return RecoveryResult(result, tuple(issues))
