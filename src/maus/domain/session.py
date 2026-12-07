"""Immutable .maus 1.0 values; unknown JSON fields are rejected.

The optional header origin is a global display origin in pixels, default (0, 0).
Both 1.0 and its patch spelling 1.0.0 identify this schema. Integers are limited
to JavaScript's exact range for portable interchange. Exact integral JSON number
spellings (100.0 or 1e2) are accepted as integers, without string coercion.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, DecimalException
from typing import Any

import rfc8785

MAX_INTEGER = 2**53 - 1


def _json_number(text: str) -> int | float:
    try:
        value = Decimal(text)
        if value.copy_abs() <= MAX_INTEGER and value == value.to_integral_value():
            return int(value)
        return float(value)
    except DecimalException as error:
        raise ValueError('Invalid JSON number') from error


def _integer(value: object, name: str, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= MAX_INTEGER:
        raise ValueError(f'{name} must be an integer in {minimum}..{MAX_INTEGER}')


def _text(value: object, name: str, *, nonempty: bool = False) -> None:
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise ValueError(f'{name} must be {"nonempty " if nonempty else ""}text')


def _sequence(value: object, name: str) -> tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f'{name} must be an array')
    return tuple(value)


def _object(
    value: object, required: set[str], optional: set[str] | None = None
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object')
    keys = set(value)
    if not required <= keys or keys - required - (optional or set()):
        raise ValueError('Missing or unknown fields')
    return value


@dataclass(frozen=True, slots=True)
class Grid:
    x: float
    y: float

    def __post_init__(self) -> None:
        for value in (self.x, self.y):
            if (
                type(value) not in (int, float)
                or not 0 <= value <= 1
                or not math.isfinite(value)
            ):
                raise ValueError('Grid coordinates must be finite numbers in 0..1')


@dataclass(frozen=True, slots=True)
class Action:
    type: str
    button: str
    modifiers: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.type not in ('click', 'drag', 'release', 'move'):
            raise ValueError('Unknown action type')
        if self.button not in ('left', 'right', 'middle'):
            raise ValueError('Unknown mouse button')
        mods = _sequence(self.modifiers, 'modifiers')
        if any(mod not in ('shift', 'ctrl', 'alt', 'cmd') for mod in mods):
            raise ValueError('Unknown modifier')
        if len(set(mods)) != len(mods):
            raise ValueError('Duplicate modifier')
        object.__setattr__(self, 'modifiers', mods)


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    time: int
    grid: Grid
    action: Action

    def __post_init__(self) -> None:
        _text(self.id, 'id', nonempty=True)
        _integer(self.time, 'time')
        if not isinstance(self.grid, Grid) or not isinstance(self.action, Action):
            raise ValueError('Event requires Grid and Action values')

    @staticmethod
    def from_dict(data: object) -> Event:
        event = _object(data, {'id', 'time', 'grid', 'action'})
        grid = Grid(**_object(event['grid'], {'x', 'y'}))
        action = _object(event['action'], {'type', 'button'}, {'modifiers'})
        return Event(
            event['id'],
            event['time'],
            grid,
            Action(action['type'], action['button'], action.get('modifiers', ())),
        )


@dataclass(frozen=True, slots=True)
class Header:
    version: str
    created: str
    duration: int
    resolution: tuple[int, int]
    origin: tuple[int, int] = (0, 0)
    checksum: str | None = None

    def __post_init__(self) -> None:
        if self.version not in ('1.0', '1.0.0'):
            raise ValueError('Unsupported .maus version')
        if self.checksum is not None and (
            not isinstance(self.checksum, str)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', self.checksum)
        ):
            raise ValueError('Invalid events checksum')
        _text(self.created, 'created', nonempty=True)
        _integer(self.duration, 'duration')
        resolution = _sequence(self.resolution, 'resolution')
        origin = _sequence(self.origin, 'origin')
        if len(resolution) != 2 or len(origin) != 2:
            raise ValueError('Resolution and origin must each have two values')
        for value in resolution:
            _integer(value, 'resolution', 1)
        for value in origin:
            _integer(value, 'origin', -MAX_INTEGER)
        object.__setattr__(self, 'resolution', resolution)
        object.__setattr__(self, 'origin', origin)

    @staticmethod
    def from_dict(data: object) -> Header:
        header = _object(
            data,
            {'version', 'created', 'duration', 'resolution'},
            {'origin', 'checksum'},
        )
        if 'checksum' in header and header['checksum'] is None:
            raise ValueError('Explicit checksum must be text')
        return Header(**header)


@dataclass(frozen=True, slots=True)
class Metadata:
    tags: tuple[str, ...]
    description: str
    author: str

    def __post_init__(self) -> None:
        tags = _sequence(self.tags, 'tags')
        for tag in tags:
            _text(tag, 'tag')
        _text(self.description, 'description')
        _text(self.author, 'author')
        object.__setattr__(self, 'tags', tags)

    @staticmethod
    def from_dict(data: object) -> Metadata:
        meta = _object(data, set(), {'tags', 'description', 'author'})
        return Metadata(
            meta.get('tags', ()), meta.get('description', ''), meta.get('author', '')
        )


@dataclass(frozen=True, slots=True)
class MausDataMap:
    header: Header
    events: Sequence[Event]
    metadata: Metadata

    def __post_init__(self) -> None:
        if not isinstance(self.header, Header) or not isinstance(
            self.metadata, Metadata
        ):
            raise ValueError('Session requires Header and Metadata values')
        from .packed import PackedEvents

        if type(self.events) is PackedEvents:
            events = self.events
            previous = events.time_at(-1) if events else 0
            if self.header.duration < previous:
                raise ValueError('Duration must cover all event times')
            if (
                self.header.checksum is not None
                and self.header.checksum != events_checksum(events)
            ):
                raise ValueError('Events checksum mismatch')
            return
        events = _sequence(self.events, 'events')
        ids: set[str] = set()
        previous = 0
        for event in events:
            if not isinstance(event, Event):
                raise ValueError('Session events must be Event values')
            if event.id in ids:
                raise ValueError('Duplicate event ID')
            if event.time < previous:
                raise ValueError('Events must be ordered by time')
            previous = event.time
            ids.add(event.id)
        if self.header.duration < previous:
            raise ValueError('Duration must cover all event times')
        object.__setattr__(self, 'events', events)
        if self.header.checksum is not None and self.header.checksum != events_checksum(
            events
        ):
            raise ValueError('Events checksum mismatch')

    def to_json(self, *, indent: int | None = 2) -> str:
        data = {
            'header': asdict(self.header),
            'events': [asdict(event) for event in self.events],
            'metadata': asdict(self.metadata),
        }
        if self.header.checksum is None:
            del data['header']['checksum']
        return json.dumps(data, indent=indent, allow_nan=False)

    @staticmethod
    def from_json(text: str) -> MausDataMap:
        return MausDataMap.from_dict(json.loads(text, parse_float=_json_number))

    @staticmethod
    def from_dict(data: object) -> MausDataMap:
        """Validate decoded values without a lossy serialize/parse round-trip."""
        data = _object(
            data,
            {'header', 'events'},
            {'metadata'},
        )
        header = Header.from_dict(data['header'])
        metadata = Metadata.from_dict(data.get('metadata', {}))
        events = [Event.from_dict(raw) for raw in _sequence(data['events'], 'events')]
        return MausDataMap(header, tuple(events), metadata)


def events_checksum(events: Iterable[Event]) -> str:
    """SHA256 of RFC8785 UTF-8 canonical normalized event-array bytes.

    Defaults (notably modifiers=[]) are materialized before hashing. Array order
    and string code points are preserved; header and metadata are excluded. RFC
    8785 supplies the shared ECMAScript number spelling and UTF-16 key ordering:
    https://www.rfc-editor.org/rfc/rfc8785.html
    """
    # RFC8785 array framing is literal brackets and comma-separated canonical
    # members. Stream members to the digest to avoid a second full event graph.
    digest = hashlib.sha256(b'[')
    first = True
    for event in events:
        if not first:
            digest.update(b',')
        digest.update(rfc8785.dumps(asdict(event)))
        first = False
    digest.update(b']')
    return 'sha256:' + digest.hexdigest()


def with_checksum(session: MausDataMap) -> MausDataMap:
    """Return an immutable checksummed snapshot without modifying the source."""
    return replace(
        session,
        header=replace(session.header, checksum=events_checksum(session.events)),
    )
