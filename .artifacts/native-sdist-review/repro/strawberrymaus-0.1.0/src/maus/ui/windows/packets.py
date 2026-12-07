"""Bounded C ABI serialization; Python retains exact document IDs and values."""

from __future__ import annotations

import ctypes as c
import math
import struct
from collections.abc import Sequence
from typing import Generic, TypeVar, cast

from maus.application.video_scene import VideoScene
from maus.domain.session import Event
from maus.ui.windows import abi

Record = TypeVar('Record', bound=c.Structure)
Value = int | float | bool | str | list[str] | list[int] | None
_ACTIONS = {
    'click': abi.MAUS_CLICK,
    'drag': abi.MAUS_DRAG,
    'release': abi.MAUS_RELEASE,
    'move': abi.MAUS_MOVE,
}
_BUTTONS = {'left': abi.MAUS_LEFT, 'right': abi.MAUS_RIGHT, 'middle': abi.MAUS_MIDDLE}
_MODIFIERS = {
    'shift': abi.MAUS_SHIFT,
    'ctrl': abi.MAUS_CTRL,
    'alt': abi.MAUS_ALT,
    'cmd': abi.MAUS_CMD,
}


def uint(value: int, bits: int = 64) -> int:
    if type(value) is not int or not 0 <= value < 2**bits:
        raise ValueError(f'Expected an unsigned {bits}-bit integer')
    return value


class Payload(Generic[Record]):
    """Fixed POD plus aligned trailing spans, limited before allocating copies."""

    def __init__(self, fixed: Record) -> None:
        self.fixed = fixed
        self._tail = bytearray()

    def append(self, raw: bytes, *, alignment: int = 8) -> int:
        offset = c.sizeof(self.fixed) + len(self._tail)
        padding = (-offset) % alignment
        if offset + padding + len(raw) > abi.MAUS_MAX_PACKET_BYTES - c.sizeof(
            abi.MausPacketV1
        ):
            raise ValueError(
                'Native packet capacity exceeded; use a chunked blob token'
            )
        self._tail.extend(bytes(padding))
        self._tail.extend(raw)
        return offset + padding

    def text(self, value: str) -> abi.MausTextV1:
        if not isinstance(value, str):
            raise ValueError('Native text must be a string')
        if not value:
            return abi.MausTextV1()
        # Bound before encoding; UTF16 can take up to two units per code point.
        if len(value) > abi.MAUS_MAX_PACKET_BYTES // 2:
            raise ValueError('Native text requires a chunked blob token')
        raw = value.encode('utf-16-le', errors='surrogatepass')
        return abi.MausTextV1(self.append(raw, alignment=2), len(raw) // 2)

    def array(
        self, values: Sequence[c.Structure], kind: type[c.Structure]
    ) -> abi.MausArrayV1:
        size = c.sizeof(kind)
        if len(values) * size > abi.MAUS_MAX_PACKET_BYTES:
            raise ValueError('Native array requires bounded batches')
        if any(type(value) is not kind for value in values):
            raise ValueError('Native array element type mismatch')
        offset = (
            self.append(
                b''.join(bytes(value) for value in values), alignment=c.alignment(kind)
            )
            if values
            else 0
        )
        return abi.MausArrayV1(offset, len(values), size, 0)

    def value(self, value: Value) -> abi.MausValueV1:
        result = abi.MausValueV1()
        if value is None:
            return result
        if type(value) is bool:
            result.kind, result.data.u64 = abi.MAUS_VALUE_BOOL, int(value)
        elif type(value) is int:
            if value >= 0:
                result.kind, result.data.u64 = abi.MAUS_VALUE_U64, uint(value)
            else:
                if value < -(2**63):
                    raise ValueError('Native signed integer out of range')
                result.kind, result.data.i64 = abi.MAUS_VALUE_I64, value
        elif type(value) is float:
            if not math.isfinite(value):
                raise ValueError('Native scalar must be finite')
            result.kind, result.data.f64 = abi.MAUS_VALUE_F64, value
        elif isinstance(value, str):
            result.kind, result.data.text = abi.MAUS_VALUE_TEXT, self.text(value)
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            spans = [self.text(item) for item in cast(list[str], value)]
            result.kind = abi.MAUS_VALUE_TEXT_LIST
            result.data.array = self.array(spans, abi.MausTextV1)
        elif isinstance(value, list) and all(type(item) is int for item in value):
            if len(value) * 8 > abi.MAUS_MAX_PACKET_BYTES:
                raise ValueError('Native integer array too large')
            raw = b''.join(
                struct.pack('<Q', uint(item)) for item in cast(list[int], value)
            )
            result.kind = abi.MAUS_VALUE_U64_LIST
            result.data.array = abi.MausArrayV1(self.append(raw), len(value), 8, 0)
        else:
            raise ValueError('Unsupported native value')
        return result

    def finish(self) -> bytes:
        return bytes(self.fixed) + self._tail


class Reader:
    def __init__(self, payload: bytes) -> None:
        if len(payload) > abi.MAUS_MAX_PACKET_BYTES:
            raise ValueError('Native payload exceeds capacity')
        self.payload = payload

    def _span(self, offset: int, length: int, alignment: int) -> bytes:
        uint(offset)
        uint(length)
        if offset % alignment or offset + length > len(self.payload):
            raise ValueError('Native span is misaligned or outside the packet')
        return self.payload[offset : offset + length]

    def record(self, kind: type[Record], offset: int = 0) -> Record:
        return kind.from_buffer_copy(
            self._span(offset, c.sizeof(kind), c.alignment(kind))
        )

    def text(self, span: abi.MausTextV1) -> str:
        return self._span(span.offset_bytes, span.length_units * 2, 2).decode(
            'utf-16-le', errors='surrogatepass'
        )

    def array(self, span: abi.MausArrayV1, kind: type[Record]) -> list[Record]:
        if span.reserved != 0 or span.stride_bytes != c.sizeof(kind):
            raise ValueError('Native array stride or reserved field is invalid')
        raw = self._span(
            span.offset_bytes, span.count * span.stride_bytes, c.alignment(kind)
        )
        return [
            kind.from_buffer_copy(raw, index * span.stride_bytes)
            for index in range(span.count)
        ]

    def value(self, value: abi.MausValueV1) -> Value:
        if value.reserved:
            raise ValueError('Native value reserved field must be zero')
        kind, data = value.kind, value.data
        if kind == abi.MAUS_VALUE_NONE:
            return None
        if kind == abi.MAUS_VALUE_U64:
            return data.u64
        if kind == abi.MAUS_VALUE_I64:
            return data.i64
        if kind == abi.MAUS_VALUE_F64:
            if not math.isfinite(data.f64):
                raise ValueError('Native scalar must be finite')
            return data.f64
        if kind == abi.MAUS_VALUE_BOOL:
            if data.u64 not in (0, 1):
                raise ValueError('Native boolean must be zero or one')
            return bool(data.u64)
        if kind == abi.MAUS_VALUE_TEXT:
            return self.text(data.text)
        if kind == abi.MAUS_VALUE_TEXT_LIST:
            return [self.text(span) for span in self.array(data.array, abi.MausTextV1)]
        if kind == abi.MAUS_VALUE_U64_LIST:
            span = data.array
            if span.reserved or span.stride_bytes != 8:
                raise ValueError('Native integer array stride is invalid')
            raw = self._span(span.offset_bytes, span.count * 8, 8)
            return [item[0] for item in struct.iter_unpack('<Q', raw)]
        raise ValueError('Native value kind needs an explicit handler')


def encode_packet(
    kind: int, payload: bytes, *, document: int = 0, revision: int = 0, request: int = 0
) -> bytes:
    header = abi.MausPacketV1(
        abi.MAUS_ABI_V1,
        c.sizeof(abi.MausPacketV1),
        uint(request),
        uint(document),
        uint(revision),
        uint(kind, 32),
        len(payload),
    )
    if c.sizeof(header) + len(payload) > abi.MAUS_MAX_PACKET_BYTES:
        raise ValueError('Native packet exceeds capacity')
    return bytes(header) + payload


def decode_packet(
    packet: bytes, *, limit: int = abi.MAUS_MAX_COMMAND_BYTES
) -> tuple[abi.MausPacketV1, Reader]:
    size = c.sizeof(abi.MausPacketV1)
    if not size <= len(packet) <= limit:
        raise ValueError('Native packet length is invalid')
    header = abi.MausPacketV1.from_buffer_copy(packet)
    if header.abi_version != abi.MAUS_ABI_V1 or header.struct_bytes != size:
        raise ValueError('Native packet ABI does not match')
    if header.payload_bytes != len(packet) - size:
        raise ValueError('Native packet payload length does not match')
    return header, Reader(packet[size:])


def visible_event(
    event: Event, index: int = 0, *, flags: int = 0
) -> abi.MausVisibleEventV1:
    modifiers = sum(_MODIFIERS[name] for name in event.action.modifiers)
    return abi.MausVisibleEventV1(
        uint(index),
        uint(event.time),
        event.grid.x,
        event.grid.y,
        _ACTIONS[event.action.type],
        _BUTTONS[event.action.button],
        modifiers,
        flags,
    )


def frame_scene(scene: VideoScene) -> bytes:
    if (
        len(scene.trail) > abi.MAUS_FRAME_MAX_TRAIL
        or len(scene.rings) > abi.MAUS_FRAME_MAX_RINGS
    ):
        raise ValueError('Native frame scene exceeds bounded trail/ring samples')
    fixed = abi.MausFrameSceneV1(
        struct_bytes=c.sizeof(abi.MausFrameSceneV1),
        abi_version=abi.MAUS_ABI_V1,
        timestamp_ms=uint(scene.timestamp_ms),
        held_button_mask=sum(1 << (_BUTTONS[button] - 1) for button in scene.held),
    )
    payload = Payload(fixed)
    fixed.caption, fixed.footer = (
        payload.text(scene.caption),
        payload.text(scene.footer),
    )
    fixed.trail = payload.array(
        [visible_event(e) for e in scene.trail], abi.MausVisibleEventV1
    )
    fixed.rings = payload.array(
        [visible_event(e) for e in scene.rings], abi.MausVisibleEventV1
    )
    if scene.last is not None:
        fixed.last_event = visible_event(scene.last)
        fixed.flags = abi.MAUS_FRAME_HAS_LAST
    return payload.finish()
