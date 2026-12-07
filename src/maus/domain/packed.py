"""Lossless compact event sequences; snapshots share immutable column chunks.

Sealed chunks adapt integer widths, omit redundant UUID offsets and constant
action columns, and losslessly compress split-axis binary64 coordinate bytes.
Generic IDs retain their exact UTF-8 spelling. No values are quantized.
Only two decoded coordinate chunks are cached; time and ID lookups never decode
coordinates. Open-address ID
tables hold integer row indexes and compare original pooled IDs on collisions.
These are in-memory buffers, not another on-disk session format.
"""

from __future__ import annotations

import struct
import zlib
from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import overload

from .session import Action, Event, Grid


def _encode_id(identifier: str) -> bytes:
    if len(identifier) == 36 and all(identifier[i] == '-' for i in (8, 13, 18, 23)):
        hexadecimal = identifier.replace('-', '')
        try:
            encoded = bytes.fromhex(hexadecimal)
        except ValueError:
            pass
        else:
            if len(encoded) == 16 and encoded.hex() == hexadecimal:
                return b'\x01' + encoded
    return b'\x00' + identifier.encode('utf-8', errors='surrogatepass')


def _decode_id(encoded: bytes | bytearray) -> str:
    if encoded[0] == 1:
        value = encoded[1:].hex()
        return f'{value[:8]}-{value[8:12]}-{value[12:16]}-{value[16:20]}-{value[20:]}'
    return encoded[1:].decode('utf-8', errors='surrogatepass')


def _slot(data: bytes | memoryview, width: int, position: int) -> int:
    return struct.unpack_from('=I' if width == 4 else '=Q', data, position * width)[0]


def _lookup(
    identifier: str,
    size: int,
    slot: Callable[[int], int],
    get_id: Callable[[int], str],
) -> tuple[int, int | None]:
    position = hash(identifier) & (size - 1)
    while occupied := slot(position):
        if get_id(occupied - 1) == identifier:
            return position, occupied - 1
        position = (position + 1) & (size - 1)
    return position, None


class _IdIndex:
    def __init__(self) -> None:
        self.table = array('I', [0]) * 8
        self.count = 0
        self._shared = False

    def freeze(self) -> memoryview:
        self._shared = True
        return memoryview(self.table).cast('B').toreadonly()

    def find(self, identifier: str, get_id: Callable[[int], str]) -> int | None:
        return _lookup(identifier, len(self.table), self.table.__getitem__, get_id)[1]

    def add(self, identifier: str, get_id: Callable[[int], str]) -> None:
        if (self.count + 1) * 3 >= len(self.table) * 2:
            self.table = array(self.table.typecode, [0]) * (len(self.table) * 2)
            self._shared = False
            for index in range(self.count):
                position = _lookup(
                    get_id(index), len(self.table), self.table.__getitem__, get_id
                )[0]
                self.table[position] = index + 1
        elif self._shared:
            self.table = array(self.table.typecode, self.table)
            self._shared = False
        position, found = _lookup(
            identifier, len(self.table), self.table.__getitem__, get_id
        )
        if found is not None:
            raise ValueError('Duplicate event ID')
        if self.count == 0xFFFFFFFF and self.table.typecode == 'I':
            self.table = array('Q', self.table)
        self.table[position] = self.count + 1
        self.count += 1


class IdentifierSet:
    """Exact generic-ID duplicate tracking without one Python string per ID."""

    def __init__(self) -> None:
        self._data = bytearray()
        self._offsets = array('Q', [0])
        self._index = _IdIndex()

    def _id_at(self, index: int) -> str:
        return _decode_id(self._data[self._offsets[index] : self._offsets[index + 1]])

    def __contains__(self, identifier: str) -> bool:
        return self._index.find(identifier, self._id_at) is not None

    def add(self, identifier: str) -> None:
        encoded = _encode_id(identifier)
        self._index.add(identifier, self._id_at)
        self._data.extend(encoded)
        self._offsets.append(len(self._data))


def _integer_code(maximum: int) -> str:
    for limit, code in ((0xFF, 'B'), (0xFFFF, 'H'), (0xFFFFFFFF, 'I')):
        if maximum <= limit:
            return code
    return 'Q'


@lru_cache(maxsize=2)
def _decode_coordinates(encoded: bytes) -> bytes:
    """Bounded shared cache; retains bytes, never sessions or event objects."""
    return zlib.decompress(encoded)


@dataclass(frozen=True, slots=True)
class _Chunk:
    times: bytes
    coordinates: bytes
    actions: bytes
    ids: bytes
    offsets: bytes
    count: int
    time_base: int
    time_code: str
    action_code: str
    constant_action: int | None
    offset_code: str
    uuid_only: bool
    compressed: bool

    @classmethod
    def seal(
        cls,
        times: array[int],
        coordinates: array[float],
        actions: array[int],
        ids: bytearray,
        offsets: array[int],
    ) -> _Chunk:
        time_base = times[0]
        time_code = _integer_code(times[-1] - time_base)
        deltas = array(time_code, (value - time_base for value in times))
        split = coordinates[::2].tobytes() + coordinates[1::2].tobytes()
        encoded = zlib.compress(split, level=1)
        compressed = len(encoded) < len(split)
        constant = actions[0] if all(code == actions[0] for code in actions) else None
        action_code = _integer_code(max(actions))
        uuid_only = all(
            offsets[index + 1] - offsets[index] == 17 and ids[offsets[index]] == 1
            for index in range(len(times))
        )
        offset_code = _integer_code(len(ids))
        return cls(
            times=deltas.tobytes(),
            coordinates=encoded if compressed else split,
            actions=b''
            if constant is not None
            else array(action_code, actions).tobytes(),
            ids=(
                b''.join(
                    ids[offsets[index] + 1 : offsets[index + 1]]
                    for index in range(len(times))
                )
                if uuid_only
                else bytes(ids)
            ),
            offsets=b'' if uuid_only else array(offset_code, offsets).tobytes(),
            count=len(times),
            time_base=time_base,
            time_code=time_code,
            action_code=action_code,
            constant_action=constant,
            offset_code=offset_code,
            uuid_only=uuid_only,
            compressed=compressed,
        )

    def __len__(self) -> int:
        return self.count

    def time_at(self, index: int) -> int:
        width = struct.calcsize('=' + self.time_code)
        return (
            self.time_base
            + struct.unpack_from('=' + self.time_code, self.times, index * width)[0]
        )

    def id_at(self, index: int) -> str:
        if self.uuid_only:
            return _decode_id(b'\x01' + self.ids[index * 16 : (index + 1) * 16])
        width = struct.calcsize('=' + self.offset_code)
        start, end = struct.unpack_from(
            '=' + self.offset_code * 2, self.offsets, index * width
        )
        return _decode_id(self.ids[start:end])

    def event(self, index: int, actions: Sequence[Action]) -> Event:
        coordinates = (
            _decode_coordinates(self.coordinates)
            if self.compressed
            else self.coordinates
        )
        x = struct.unpack_from('=d', coordinates, index * 8)[0]
        y = struct.unpack_from('=d', coordinates, (self.count + index) * 8)[0]
        action = self.constant_action
        if action is None:
            width = struct.calcsize('=' + self.action_code)
            action = struct.unpack_from(
                '=' + self.action_code, self.actions, index * width
            )[0]
        return Event(
            self.id_at(index), self.time_at(index), Grid(x, y), actions[action]
        )

    def replace_values(
        self, updates: Mapping[int, Event], action_codes: Mapping[Action, int]
    ) -> _Chunk:
        """Copy changed columns only; identity/time columns remain shared."""
        coordinates: bytearray | None = None
        codes: array[int] | None = None
        for index, event in updates.items():
            original = (
                _decode_coordinates(self.coordinates)
                if self.compressed
                else self.coordinates
            )
            for offset, value in (
                (index * 8, event.grid.x),
                ((self.count + index) * 8, event.grid.y),
            ):
                encoded = struct.pack('=d', value)
                if encoded != original[offset : offset + 8]:
                    if coordinates is None:
                        coordinates = bytearray(original)
                    coordinates[offset : offset + 8] = encoded
            previous = self.constant_action
            if previous is None:
                previous = struct.unpack_from(
                    '=' + self.action_code,
                    self.actions,
                    index * struct.calcsize('=' + self.action_code),
                )[0]
            code = action_codes[event.action]
            if code != previous:
                if codes is None:
                    codes = (
                        array('Q', [self.constant_action]) * self.count
                        if self.constant_action is not None
                        else array('Q', array(self.action_code, self.actions))
                    )
                codes[index] = code
        if coordinates is None and codes is None:
            return self
        coordinate_bytes, compressed = self.coordinates, self.compressed
        if coordinates is not None:
            candidate = zlib.compress(coordinates, level=1)
            compressed = len(candidate) < len(coordinates)
            coordinate_bytes = candidate if compressed else bytes(coordinates)
        action_bytes, action_code = self.actions, self.action_code
        constant = self.constant_action
        if codes is not None:
            constant = codes[0] if all(code == codes[0] for code in codes) else None
            action_code = _integer_code(max(codes))
            action_bytes = (
                b'' if constant is not None else array(action_code, codes).tobytes()
            )
        return replace(
            self,
            coordinates=coordinate_bytes,
            compressed=compressed,
            actions=action_bytes,
            action_code=action_code,
            constant_action=constant,
        )


@dataclass(frozen=True, slots=True, init=False, eq=False)
class PackedEvents(Sequence[Event]):
    _chunks: tuple[_Chunk, ...]
    _ends: tuple[int, ...]
    _actions: tuple[Action, ...]
    _index: memoryview
    _index_width: int

    def __init__(self, events: Iterable[Event] = ()) -> None:
        built = PackedEventBuilder(events).snapshot()
        for field in ('_chunks', '_ends', '_actions', '_index', '_index_width'):
            object.__setattr__(self, field, getattr(built, field))

    def __len__(self) -> int:
        return self._ends[-1] if self._ends else 0

    def _locate(self, index: int) -> tuple[_Chunk, int]:
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError('Event index out of range')
        chunk = bisect_right(self._ends, index)
        return self._chunks[chunk], index - (self._ends[chunk - 1] if chunk else 0)

    def time_at(self, index: int) -> int:
        chunk, local = self._locate(index)
        return chunk.time_at(local)

    def _id_at(self, index: int) -> str:
        chunk, local = self._locate(index)
        return chunk.id_at(local)

    def index_for_id(self, identifier: str) -> int | None:
        return _lookup(
            identifier,
            len(self._index) // self._index_width,
            lambda position: _slot(self._index, self._index_width, position),
            self._id_at,
        )[1]

    def replace_at(self, updates: Mapping[int, Event]) -> PackedEvents:
        """Replace coordinates/actions without rebuilding the session.

        Keys are nonnegative exact integer source indices. IDs and times must
        remain unchanged; changing either requires a separately ordered rebuild.
        Unchanged chunks, identity/time columns and ID index are shared. New
        actions extend the immutable pool without renumbering existing codes.
        A failed request cannot mutate this snapshot or any earlier snapshot.
        """
        if not isinstance(updates, Mapping):
            raise ValueError('Event replacements require an index mapping')
        if not updates:
            return self
        grouped: dict[int, dict[int, Event]] = {}
        actions = list(self._actions)
        action_codes = {action: code for code, action in enumerate(actions)}
        for index, event in updates.items():
            if type(index) is not int:
                raise ValueError('Replacement index must be an integer')
            if not 0 <= index < len(self):
                raise IndexError('Replacement index out of range')
            if not isinstance(event, Event):
                raise ValueError('Replacement requires an Event')
            chunk_index = bisect_right(self._ends, index)
            local = index - (self._ends[chunk_index - 1] if chunk_index else 0)
            chunk = self._chunks[chunk_index]
            if event.id != chunk.id_at(local) or event.time != chunk.time_at(local):
                raise ValueError('Replacement must preserve event ID and time')
            grouped.setdefault(chunk_index, {})[local] = event
            if event.action not in action_codes:
                action_codes[event.action] = len(actions)
                actions.append(event.action)
        chunks = list(self._chunks)
        changed = False
        for position, replacements in grouped.items():
            chunk = self._chunks[position]
            chunks[position] = chunk.replace_values(replacements, action_codes)
            changed |= chunks[position] is not chunk
        if not changed:
            return self
        result = object.__new__(PackedEvents)
        object.__setattr__(result, '_chunks', tuple(chunks))
        object.__setattr__(result, '_ends', self._ends)
        object.__setattr__(
            result,
            '_actions',
            self._actions if len(actions) == len(self._actions) else tuple(actions),
        )
        object.__setattr__(result, '_index', self._index)
        object.__setattr__(result, '_index_width', self._index_width)
        return result

    @overload
    def __getitem__(self, index: int) -> Event: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[Event, ...]: ...

    def __getitem__(self, index: int | slice) -> Event | tuple[Event, ...]:
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        chunk, local = self._locate(index)
        return chunk.event(local, self._actions)

    def __iter__(self) -> Iterator[Event]:
        for chunk in self._chunks:
            for index in range(len(chunk)):
                yield chunk.event(index, self._actions)

    def __eq__(self, other: object) -> bool:
        if self is other:
            return True
        if not isinstance(other, Sequence):
            return NotImplemented
        if (
            isinstance(other, PackedEvents)
            and self._ends == other._ends
            and all(
                left == right
                for left, right in zip(self._actions, other._actions, strict=False)
            )
        ):
            # A shared chunk is valid in both snapshots, so every stored action
            # code fits both pools. Equal common prefixes therefore give shared
            # chunks identical meanings even after one pool has been extended.
            # Different chunks are still compared using their respective pools.
            return all(
                left is right
                or all(
                    left.event(index, self._actions)
                    == right.event(index, other._actions)
                    for index in range(left.count)
                )
                for left, right in zip(self._chunks, other._chunks, strict=True)
            )
        return len(self) == len(other) and all(
            a == b for a, b in zip(self, other, strict=True)
        )

    def __hash__(self) -> int:
        return hash(tuple(self))


class PackedEventBuilder(Sequence[Event]):
    """Mutable capture buffer; append and ID/time lookups avoid full Event caches.

    snapshot seals the current tail, shares all column chunks, and freezes only
    the compact ID index. A GUI may read its own builder directly during capture
    and take the immutable snapshot once the recording stops.
    """

    def __init__(self, events: Iterable[Event] = ()) -> None:
        self._chunks: list[_Chunk] = []
        self._ends: list[int] = []
        self._actions: list[Action] = []
        self._action_codes: dict[Action, int] = {}
        self._index = _IdIndex()
        self._reset_tail()
        for event in events:
            self.append(event)

    def _reset_tail(self) -> None:
        self._times = array('Q')
        self._coordinates = array('d')
        self._codes = array('H')
        self._ids = bytearray()
        self._offsets = array('Q', [0])

    def __len__(self) -> int:
        return (self._ends[-1] if self._ends else 0) + len(self._times)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(
            a == b for a, b in zip(self, other, strict=True)
        )

    def _locate(self, index: int) -> tuple[_Chunk | None, int]:
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError('Event index out of range')
        chunk = bisect_right(self._ends, index)
        local = index - (self._ends[chunk - 1] if chunk else 0)
        return (self._chunks[chunk] if chunk < len(self._chunks) else None), local

    def time_at(self, index: int) -> int:
        chunk, local = self._locate(index)
        return chunk.time_at(local) if chunk else self._times[local]

    def _id_at(self, index: int) -> str:
        chunk, local = self._locate(index)
        if chunk:
            return chunk.id_at(local)
        return _decode_id(self._ids[self._offsets[local] : self._offsets[local + 1]])

    def index_for_id(self, identifier: str) -> int | None:
        return self._index.find(identifier, self._id_at)

    @overload
    def __getitem__(self, index: int) -> Event: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[Event, ...]: ...

    def __getitem__(self, index: int | slice) -> Event | tuple[Event, ...]:
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        chunk, local = self._locate(index)
        if chunk:
            return chunk.event(local, self._actions)
        return Event(
            self._id_at(index),
            self._times[local],
            Grid(self._coordinates[local * 2], self._coordinates[local * 2 + 1]),
            self._actions[self._codes[local]],
        )

    def append(self, event: Event) -> None:
        if not isinstance(event, Event):
            raise ValueError('Capture buffer requires an Event')
        if self and event.time < self.time_at(-1):
            raise ValueError('Capture buffer events must remain ordered')
        encoded = _encode_id(event.id)
        self._index.add(event.id, self._id_at)
        code = self._action_codes.get(event.action)
        if code is None:
            code = len(self._actions)
            self._actions.append(event.action)
            self._action_codes[event.action] = code
        self._times.append(event.time)
        self._coordinates.extend((event.grid.x, event.grid.y))
        self._codes.append(code)
        self._ids.extend(encoded)
        self._offsets.append(len(self._ids))
        if len(self._times) >= 4096:
            self._seal()

    def _seal(self) -> None:
        if self._times:
            self._chunks.append(
                _Chunk.seal(
                    self._times,
                    self._coordinates,
                    self._codes,
                    self._ids,
                    self._offsets,
                )
            )
            self._ends.append(len(self))
            self._reset_tail()

    def snapshot(self) -> PackedEvents:
        self._seal()
        result = object.__new__(PackedEvents)
        object.__setattr__(result, '_chunks', tuple(self._chunks))
        object.__setattr__(result, '_ends', tuple(self._ends))
        object.__setattr__(result, '_actions', tuple(self._actions))
        object.__setattr__(result, '_index', self._index.freeze())
        object.__setattr__(result, '_index_width', self._index.table.itemsize)
        return result

    def insert_ordered(self, event: Event) -> None:
        if not self or event.time >= self.time_at(-1):
            self.append(event)
            return
        if self.index_for_id(event.id) is not None:
            raise ValueError('Duplicate event ID')
        previous = self.snapshot()
        rebuilt = PackedEventBuilder()
        inserted = False
        for existing in previous:
            if not inserted and existing.time > event.time:
                rebuilt.append(event)
                inserted = True
            rebuilt.append(existing)
        self.__dict__.update(rebuilt.__dict__)
