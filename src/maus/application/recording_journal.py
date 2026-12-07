"""Append-only recording journal; recovery always returns an explicit candidate.

The first record fixes the recording header and metadata. Events stream to a
buffered binary file; each flush batch is fsynced. No event list is accumulated
while recording (only IDs for duplicate checks). A process interruption can lose
the unflushed batch; recovery never invents those missing observations.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path
from threading import RLock
from typing import Any

from maus.application.recovery_events import RecoveryEvents
from maus.domain.packed import IdentifierSet
from maus.domain.session import (
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    _integer,
    _json_number,
)

JOURNAL_FORMAT = 'maus-recording-journal/1'


def _first_fields(
    pairs: list[tuple[str, Any]], issues: list[str], context: str
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in pairs:
        if key in fields:
            issues.append(
                f'{context}: Duplicate field {key}; first occurrence retained'
            )
        else:
            fields[key] = value
    return fields


def _event(value: dict[str, Any]) -> Event:
    if not isinstance(value, dict):
        raise ValueError('Journal event must be an object')
    try:
        data = dict(value)
        data['grid'] = Grid(**data['grid'])
        data['action'] = Action(**data['action'])
        return Event(**data)
    except (TypeError, KeyError) as error:
        raise ValueError('Malformed journal event') from error


def _line(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, separators=(',', ':'), allow_nan=False) + '\n').encode(
        'utf-8'
    )


class RecordingJournal:
    """One exclusive recording file with bounded write buffering."""

    def __init__(
        self,
        path: Path,
        header: Header,
        metadata: Metadata,
        *,
        flush_every: int = 32,
        trusted_producer: bool = False,
    ) -> None:
        _integer(flush_every, 'flush_every', 1)
        if type(trusted_producer) is not bool:
            raise ValueError('trusted_producer must be a boolean')
        if header.checksum is not None:
            raise ValueError('Recording header cannot carry a prior events checksum')
        initial = MausDataMap(header, (), metadata)
        self._header = header
        self._flush_every = flush_every
        self._pending = 0
        # Only a producer that has already exact-validated all IDs, such as the
        # EventPipeline builder, may forward each immutable event once with this
        # opt-in. All public/default callers retain independent duplicate checks.
        # End counts and byte checksums remain enabled in either mode.
        self._ids = None if trusted_producer else IdentifierSet()
        self._last_time = 0
        self._count = 0
        self._digest = hashlib.sha256()
        self._lock = RLock()
        self._stream = Path(path).open('xb', buffering=65536)
        try:
            document = json.loads(initial.to_json())
            self._stream.write(
                _line(
                    {
                        'type': 'header',
                        'format': JOURNAL_FORMAT,
                        'header': document['header'],
                        'metadata': document['metadata'],
                    }
                )
            )
            self.flush()
        except BaseException as error:
            self._close_file(error)
            raise

    def _close_file(self, primary: BaseException | None = None) -> None:
        try:
            self._stream.close()
        except BaseException as error:
            if primary is None:
                raise
            primary.add_note(f'Recording journal close also failed: {error}')

    def append(self, event: Event) -> None:
        with self._lock:
            if self._stream.closed:
                raise ValueError('Recording journal is closed')
            if not isinstance(event, Event):
                raise ValueError('Journal append requires an Event')
            _event(asdict(event))
            if self._ids is not None and event.id in self._ids:
                raise ValueError('Duplicate journal event ID')
            if event.time < self._last_time:
                raise ValueError('Journal events must remain ordered')
            line = _line({'type': 'event', 'event': asdict(event)})
            self._stream.write(line)
            self._digest.update(line)
            if self._ids is not None:
                self._ids.add(event.id)
            self._last_time = event.time
            self._count += 1
            self._pending += 1
            if self._pending >= self._flush_every:
                self.flush()

    def flush(self) -> None:
        with self._lock:
            if self._stream.closed:
                raise ValueError('Recording journal is closed')
            self._stream.flush()
            os.fsync(self._stream.fileno())
            self._pending = 0

    def close(
        self, duration_ms: int | None = None, *, metadata: Metadata | None = None
    ) -> None:
        with self._lock:
            if self._stream.closed:
                return
            duration = (
                max(self._header.duration, self._last_time)
                if duration_ms is None
                else duration_ms
            )
            _integer(duration, 'duration_ms')
            if duration < self._last_time:
                raise ValueError('Journal duration must cover every event')
            if metadata is not None and not isinstance(metadata, Metadata):
                raise ValueError('Final journal metadata must be Metadata')
            footer: dict[str, Any] = {
                'type': 'end',
                'duration_ms': duration,
                'events': self._count,
                'sha256': self._digest.hexdigest(),
            }
            if metadata is not None:
                footer['metadata'] = asdict(metadata)
            failure: BaseException | None = None
            try:
                self._stream.write(_line(footer))
                self.flush()
            except BaseException as error:
                failure = error
                raise
            finally:
                self._close_file(failure)

    def abort(self) -> None:
        """Flush observed events without claiming a successful end record."""
        with self._lock:
            if not self._stream.closed:
                failure: BaseException | None = None
                try:
                    self.flush()
                except BaseException as error:
                    failure = error
                    raise
                finally:
                    self._close_file(failure)


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    session: MausDataMap
    issues: tuple[str, ...]


def read_recovery(path: Path) -> RecoveryResult:
    """Read journal candidates with line diagnostics; never modify source bytes.

    Valid events are stable-sorted by recorded time; the first valid occurrence
    of an ID wins. Every dropped record or reordered event is reported. Invalid
    headers and unknown journal versions fail rather than guessing context.
    """
    builder = RecoveryEvents()
    issues: list[str] = []
    digest = hashlib.sha256()
    count = 0
    duration: int | None = None
    previous = 0
    ended = False
    with Path(path).open('rb') as stream:
        first = stream.readline()
        try:
            record = json.loads(
                first,
                parse_float=_json_number,
                object_pairs_hook=partial(
                    _first_fields, issues=issues, context='Line 1'
                ),
            )
            if set(record) != {'type', 'format', 'header', 'metadata'}:
                raise ValueError('Malformed journal header')
            if record['type'] != 'header' or record['format'] != JOURNAL_FORMAT:
                raise ValueError('Unsupported recording journal version')
            initial = MausDataMap.from_dict(
                {
                    'header': record['header'],
                    'metadata': record['metadata'],
                    'events': [],
                }
            )
        except (KeyError, TypeError, UnicodeError) as error:
            raise ValueError('Valid recording journal header required') from error
        metadata = initial.metadata
        for number, raw in enumerate(stream, 2):
            try:
                record = json.loads(
                    raw,
                    parse_float=_json_number,
                    object_pairs_hook=partial(
                        _first_fields, issues=issues, context=f'Line {number}'
                    ),
                )
                if not isinstance(record, dict):
                    raise ValueError('Record must be an object')
                if ended:
                    raise ValueError('Record after end marker')
                if record.get('type') == 'event' and set(record) == {'type', 'event'}:
                    digest.update(raw)
                    count += 1
                    event = _event(record['event'])
                    if event.id in builder:
                        raise ValueError(
                            f'Duplicate event ID {event.id}; first retained'
                        )
                    if event.time < previous:
                        issues.append(f'Line {number}: out-of-order event re-indexed')
                    builder.append(event)
                    previous = event.time
                elif record.get('type') == 'end' and set(record) - {'metadata'} == {
                    'type',
                    'duration_ms',
                    'events',
                    'sha256',
                }:
                    _integer(record['duration_ms'], 'duration_ms')
                    _integer(record['events'], 'events')
                    if 'metadata' in record:
                        metadata = Metadata(**record['metadata'])
                    duration = record['duration_ms']
                    ended = True
                    if (
                        record['events'] != count
                        or record['sha256'] != digest.hexdigest()
                    ):
                        issues.append(
                            f'Line {number}: journal event count/checksum mismatch'
                        )
                else:
                    raise ValueError('Unknown or malformed record')
            except (ValueError, TypeError, KeyError, UnicodeError) as error:
                issues.append(f'Line {number}: {error}')
    if not ended:
        issues.append(
            'Missing end record; duration inferred from observed events/header'
        )
    events = builder.snapshot()
    del builder
    maximum = events.time_at(-1) if events else 0
    if duration is not None and duration < maximum:
        issues.append('End duration shorter than events; extended to last valid event')
    duration = max(maximum, initial.header.duration if duration is None else duration)
    recovered = MausDataMap(
        replace(initial.header, duration=duration), events, metadata
    )
    return RecoveryResult(recovered, tuple(issues))
