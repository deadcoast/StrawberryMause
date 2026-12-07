"""Bounded JSON syntax inspection and conservative first-field repair framing.

The two passes share one seekable text stream. Syntax uses the standard numeric
decoder; repair uses exact domain numbers and retains first object fields. Only
one root member or event segment is framed at once, never the events array.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, TextIO

from maus.application.recording_journal import _first_fields
from maus.domain.session import _json_number

_JSON_SPACE = ' \t\r\n'


class _Cursor:
    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.buffer = ''
        self.position = 0
        self.offset = 0
        self.syntax_issue: str | None = None

    @property
    def location(self) -> int:
        return self.offset + self.position

    def peek(self) -> str:
        if self.position == len(self.buffer):
            self.offset += self.position
            self.buffer = self.stream.read(65536)
            self.position = 0
        return self.buffer[self.position : self.position + 1]

    def syntax(self, message: str, position: int) -> None:
        if self.syntax_issue is None:
            message = message.removesuffix(' at')
            self.syntax_issue = f'JSON parse error: {message} at character {position}'

    def whitespace(self, *, audit: bool = False) -> str:
        while (char := self.peek()) and char.isspace():
            if audit and char not in _JSON_SPACE:
                self.syntax('Invalid JSON whitespace', self.location)
            self.position += 1
        return char

    def drain(self, *, trailing: bool = False) -> bool:
        extra = False
        while self.peek():
            rest = self.buffer[self.position :]
            if trailing:
                extra = extra or bool(rest.strip())
                if self.syntax_issue is None:
                    for index, char in enumerate(rest):
                        if char not in _JSON_SPACE:
                            self.syntax(
                                'Unexpected data after session', self.location + index
                            )
                            break
            self.position = len(self.buffer)
        return extra

    def frame(self) -> tuple[str, int]:
        """Frame a scalar/container; root repair may retain its decoded prefix."""
        first = self.peek()
        origin = self.location
        parts: list[str] = []
        start = self.position
        quoted = first == '"'
        container = first in ('{', '[')
        depth = 1 if container else 0
        escaped = False
        if quoted or container:
            self.position += 1
        while True:
            if self.position == len(self.buffer):
                parts.append(self.buffer[start : self.position])
                if not self.peek():
                    return ''.join(parts), origin
                start = self.position
            char = self.buffer[self.position]
            if not container and first != '"':
                if char.isspace() or char in ',:]}':
                    parts.append(self.buffer[start : self.position])
                    return ''.join(parts), origin
                self.position += 1
                continue
            self.position += 1
            if quoted:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == '"':
                    quoted = False
                    if not container:
                        break
            elif char == '"':
                quoted = True
            elif char in '{[':
                depth += 1
            elif char in '}]':
                depth -= 1
                if depth == 0:
                    break
        parts.append(self.buffer[start : self.position])
        return ''.join(parts), origin

    def prefix(self, decoder: json.JSONDecoder) -> object:
        raw, origin = self.frame()
        try:
            value, end = decoder.raw_decode(raw)
        except json.JSONDecodeError as error:
            raise ValueError(
                f'{error.msg.removesuffix(" at")} at character {origin + error.pos}'
            ) from error
        if end < len(raw):
            # raw_decode retains a valid scalar prefix before malformed root
            # separators. The subsequent root check must see the unused suffix.
            self.buffer = raw[end:] + self.buffer[self.position :]
            self.offset = origin + end
            self.position = 0
        return value

    def check_value(self, raw: str, origin: int) -> object:
        if self.syntax_issue is not None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as error:
            self.syntax(error.msg, origin + error.pos)
        except ValueError as error:
            self.syntax(f'Invalid value beginning here ({error})', origin)
        return None

    def segments(
        self, receive: Callable[[int, str], None] | None, *, audit: bool = False
    ) -> bool:
        """Consume an events array, isolating only outer comma boundaries."""
        self.position += 1  # Opening bracket already identified by the caller.
        parts: list[str] = []
        start, origin = self.position, self.location
        depth = 0
        quoted = escaped = False
        number = 0
        last_comma: int | None = None

        def deliver(raw: str) -> None:
            nonlocal number
            number += 1
            if audit:
                self.check_value(raw, origin)
            if receive is not None:
                receive(number, raw)

        while True:
            if self.position == len(self.buffer):
                parts.append(self.buffer[start : self.position])
                if not self.peek():
                    raw = ''.join(parts)
                    if raw.strip():
                        deliver(raw)
                    if audit:
                        self.syntax('Unterminated events array', self.location)
                    return False
                start = self.position
            char = self.buffer[self.position]
            if not quoted and depth == 0 and char in ',]':
                parts.append(self.buffer[start : self.position])
                raw = ''.join(parts)
                if char == ',' or raw.strip():
                    deliver(raw)
                elif audit:
                    for index, space in enumerate(raw):
                        if space not in _JSON_SPACE:
                            self.syntax('Invalid JSON whitespace', origin + index)
                            break
                    if last_comma is not None:
                        self.syntax('Trailing comma in events array', last_comma)
                parts.clear()
                del raw
                last_comma = self.location
                self.position += 1
                if char == ']':
                    return True
                start, origin = self.position, self.location
                continue
            self.position += 1
            if quoted:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char in '{[':
                depth += 1
            elif char in '}]':
                depth -= 1


def _inspect_syntax(stream: TextIO) -> str | None:
    cursor = _Cursor(stream)
    if cursor.whitespace(audit=True) != '{':
        cursor.syntax('Expected a session object', cursor.location)
        cursor.drain()
        return cursor.syntax_issue
    cursor.position += 1
    closed = False
    comma: int | None = None
    while cursor.whitespace(audit=True):
        if cursor.peek() == '}':
            if comma is not None:
                cursor.syntax('Trailing comma in session object', comma)
            cursor.position += 1
            closed = True
            break
        if cursor.peek() != '"':
            cursor.syntax('Expected a JSON property name', cursor.location)
            break
        raw, origin = cursor.frame()
        key = cursor.check_value(raw, origin)
        del raw
        if not isinstance(key, str):
            cursor.syntax('Expected a JSON property name', origin)
        if cursor.syntax_issue is not None:
            break
        if cursor.whitespace(audit=True) != ':':
            cursor.syntax('Missing property separator', cursor.location)
            break
        cursor.position += 1
        cursor.whitespace(audit=True)
        if key == 'events' and cursor.peek() == '[':
            cursor.segments(None, audit=True)
        else:
            cursor.check_value(*cursor.frame())
        if cursor.syntax_issue is not None:
            break
        following = cursor.whitespace(audit=True)
        comma = None
        if following == ',':
            comma = cursor.location
            cursor.position += 1
        elif following not in ('}', ''):
            cursor.syntax('Missing top-level field separator', cursor.location)
            break
    if not closed:
        cursor.syntax('Unterminated session object', cursor.location)
    cursor.drain(trailing=closed)
    return cursor.syntax_issue


def _recover_fields(
    stream: TextIO, on_event: Callable[[int, str], None]
) -> tuple[dict[str, Any], list[str]]:
    cursor = _Cursor(stream)
    fields: dict[str, Any] = {}
    issues: list[str] = []
    context = 'Document'
    decoder = json.JSONDecoder(
        parse_float=_json_number,
        object_pairs_hook=lambda pairs: _first_fields(pairs, issues, context),
    )
    if cursor.whitespace() != '{':
        raise ValueError('Repair requires a session JSON object')
    cursor.position += 1
    closed = False
    while cursor.peek():
        cursor.whitespace()
        if cursor.peek() == '}':
            cursor.position += 1
            closed = True
            break
        position = cursor.location
        try:
            key = cursor.prefix(decoder)
            position = cursor.location
            if not isinstance(key, str):
                raise ValueError('Top-level property name must be text')
            context = key
            if cursor.whitespace() != ':':
                position = cursor.location
                raise ValueError('Missing property separator')
            cursor.position += 1
            cursor.whitespace()
            position = cursor.location
            if key == 'events' and cursor.peek() == '[':
                complete = cursor.segments(on_event if key not in fields else None)
                value: object = []  # Marks an identifiable, already consumed array.
                if not complete:
                    issues.append('Truncated events array; incomplete tail isolated')
            else:
                value = cursor.prefix(decoder)
            if key in fields:
                issues.append(f'Duplicate field {key}; first occurrence retained')
            elif key not in ('header', 'events', 'metadata'):
                issues.append(f'Unknown field {key} excluded from repaired candidate')
            else:
                fields[key] = value
            del value
            following = cursor.whitespace()
            position = cursor.location
            if following == ',':
                cursor.position += 1
            elif following not in ('}', ''):
                raise ValueError('Missing top-level field separator')
        except ValueError as error:
            issues.append(f'Top-level parse stopped at character {position}: {error}')
            break
    if not closed:
        issues.append(
            'Truncated session object; candidate uses recovered complete fields'
        )
    if cursor.drain(trailing=closed) and closed:
        issues.append('Trailing data after session object excluded from candidate')
    return fields, issues


def read_repair_document(
    stream: TextIO, on_event: Callable[[int, str], None]
) -> tuple[dict[str, Any], list[str]]:
    """Read a seekable UTF-8 text stream; caller owns the stream and candidates."""
    beginning = stream.tell()
    syntax_issue = _inspect_syntax(stream)
    stream.seek(beginning)
    fields, issues = _recover_fields(stream, on_event)
    if syntax_issue is not None:
        issues.insert(0, syntax_issue)
    return fields, issues
