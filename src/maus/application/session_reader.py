"""Read strict .maus JSON into compact events with bounded input buffering.

Only the root object and its event array are traversed incrementally. Complete
member values still use the standard JSON decoder and the domain validators.
Peak working storage is the compact result plus one member value and a 64 KiB
input chunk. Root properties retain JSON's last-occurrence semantics.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import TextIO, TypeVar

from maus.domain.packed import PackedEventBuilder, PackedEvents
from maus.domain.session import Event, Header, MausDataMap, Metadata, _json_number

_WHITESPACE = ' \t\r\n'
_ATOM_END = re.compile(r'[ \t\r\n,\]}]')
_T = TypeVar('_T')


class _Reader:
    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.buffer = ''
        self.position = 0
        self.offset = 0

    def peek(self) -> str:
        if self.position == len(self.buffer):
            self.offset += self.position
            self.buffer = self.stream.read(65536)
            self.position = 0
        return self.buffer[self.position : self.position + 1]

    def whitespace(self) -> str:
        while (char := self.peek()) and char in _WHITESPACE:
            self.position += 1
        return char

    def expect(self, expected: str) -> None:
        if self.whitespace() != expected:
            self.fail(f'Expected {expected!r}')
        self.position += 1

    def fail(self, message: str) -> None:
        raise ValueError(f'{message} at character {self.offset + self.position}')

    def value(self) -> object:
        """Frame a whole value before decoding, including split numeric tokens."""
        first = self.whitespace()
        if not first:
            self.fail('Expected a JSON value')
        parts: list[str] = []
        start = self.position
        if first not in '{["':
            while True:
                end = _ATOM_END.search(self.buffer, self.position)
                if end is not None:
                    parts.append(self.buffer[start : end.start()])
                    self.position = end.start()
                    break
                parts.append(self.buffer[start:])
                self.position = len(self.buffer)
                if not self.peek():
                    break
                start = 0
        else:
            depth = 0 if first == '"' else 1
            quoted = first == '"'
            escaped = False
            self.position += 1
            finished = False
            while not finished:
                while self.position < len(self.buffer):
                    char = self.buffer[self.position]
                    self.position += 1
                    if quoted:
                        if escaped:
                            escaped = False
                        elif char == '\\':
                            escaped = True
                        elif char == '"':
                            quoted = False
                            if depth == 0:
                                finished = True
                    elif char == '"':
                        quoted = True
                    elif char in '{[':
                        depth += 1
                    elif char in '}]':
                        depth -= 1
                        if depth == 0:
                            finished = True
                    if finished:
                        break
                parts.append(self.buffer[start : self.position])
                if not finished:
                    if not self.peek():
                        self.fail('Unterminated JSON value')
                    start = 0
        # Decoding errors are fatal even if a later duplicate would supersede
        # this value. Schema errors alone may be deferred by the caller.
        return json.loads(''.join(parts), parse_float=_json_number)

    def events(self) -> PackedEvents | ValueError:
        if self.whitespace() != '[':
            self.value()
            return ValueError('events must be an array')
        self.position += 1
        builder: PackedEventBuilder | None = PackedEventBuilder()
        error: ValueError | None = None
        if self.whitespace() != ']':
            while True:
                raw = self.value()
                if builder is not None:
                    try:
                        builder.append(Event.from_dict(raw))
                    except ValueError as caught:
                        # Keep no traceback: it would retain the superseded
                        # builder and the decoded member while consuming input.
                        error = ValueError(str(caught))
                        builder = None
                del raw
                if self.whitespace() == ']':
                    break
                self.expect(',')
        self.expect(']')
        if builder is None:
            assert error is not None
            return error
        return builder.snapshot()


def _validate(value: object, decode: Callable[[object], _T]) -> _T | ValueError:
    try:
        return decode(value)
    except ValueError as error:
        return ValueError(str(error))


def read_session(stream: TextIO) -> MausDataMap:
    """Decode an already opened UTF-8 text stream; the caller owns its lifetime."""
    reader = _Reader(stream)
    reader.expect('{')
    header: Header | ValueError | None = None
    events: PackedEvents | ValueError | None = None
    metadata: Metadata | ValueError = Metadata((), '', '')
    if reader.whitespace() != '}':
        while True:
            if reader.whitespace() != '"':
                reader.fail('Expected a JSON property name')
            key = reader.value()
            reader.expect(':')
            if key == 'events':
                events = None  # Release a superseded collection before building.
                events = reader.events()
            elif key == 'header':
                header = None
                header = _validate(reader.value(), Header.from_dict)
            elif key == 'metadata':
                metadata = Metadata((), '', '')
                metadata = _validate(reader.value(), Metadata.from_dict)
            else:
                reader.fail('Unknown session field')
            if reader.whitespace() == '}':
                break
            reader.expect(',')
    reader.expect('}')
    if reader.whitespace():
        reader.fail('Unexpected data after session')
    if header is None or events is None:
        raise ValueError('Missing session fields')
    for value in (header, metadata, events):
        if isinstance(value, ValueError):
            raise value
    assert isinstance(header, Header)
    assert isinstance(events, PackedEvents)
    assert isinstance(metadata, Metadata)
    return MausDataMap(header, events, metadata)
