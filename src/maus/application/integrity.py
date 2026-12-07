"""Explicit, diagnostic repair of session JSON; originals are never rewritten."""

from __future__ import annotations

import json
from dataclasses import replace
from functools import partial
from pathlib import Path

from maus.domain.session import (
    MausDataMap,
    _json_number,
    events_checksum,
    with_checksum,
)

from .recording_journal import RecoveryResult, _event, _first_fields
from .recovery_events import RecoveryEvents
from .repair_reader import read_repair_document


def repair_session(path: Path) -> RecoveryResult:
    """Return a repair candidate with every changed or lost segment reported.

    A valid known-version header remains mandatory. Malformed records and later
    duplicate IDs are excluded with diagnostics; valid events are stable-sorted.
    Any events checksum is checked and regenerated for the explicit candidate.
    This function never publishes; the caller must choose a different save path.
    """
    builder: RecoveryEvents | None = RecoveryEvents()
    event_issues: list[str] = []
    previous = 0

    def accept(number: int, raw: str) -> None:
        nonlocal previous
        assert builder is not None
        try:
            value = json.loads(
                raw,
                parse_float=_json_number,
                object_pairs_hook=partial(
                    _first_fields, issues=event_issues, context=f'Event {number}'
                ),
            )
            if not isinstance(value, dict):
                raise ValueError('Event must be an object')
            action = value.get('action')
            if isinstance(action, dict):
                action.setdefault('modifiers', [])
            event = _event(value)
            if event.id in builder:
                raise ValueError(f'Duplicate event ID {event.id}; first retained')
            if event.time < previous:
                event_issues.append(
                    f'Event {number}: out-of-order timestamp re-indexed'
                )
            builder.append(event)
            previous = event.time
        except (ValueError, TypeError, KeyError) as error:
            event_issues.append(f'Event {number}: excluded invalid segment ({error})')

    with Path(path).open(encoding='utf-8-sig') as stream:
        fields, issues = read_repair_document(stream, accept)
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
    issues.extend(event_issues)
    assert builder is not None
    events = builder.snapshot()
    builder = None
    duration = max(initial.header.duration, events.time_at(-1) if events else 0)
    if duration != initial.header.duration:
        issues.append('Header duration extended to cover last valid event')
    result = MausDataMap(
        replace(initial.header, duration=duration), events, initial.metadata
    )
    if supplied_checksum:
        if checksum != events_checksum(result.events):
            issues.append('Events checksum mismatch; recomputed for repaired candidate')
        result = with_checksum(result)
    return RecoveryResult(result, tuple(issues))
