"""Lossless length-delimited UTF16 transfer with bounded encoded chunks."""

from __future__ import annotations

import struct
from collections.abc import Iterator

from maus.ui.windows import abi


def text_chunks(text: str) -> Iterator[bytes]:
    # A non-BMP code point occupies four UTF16 bytes.
    for offset in range(0, len(text), abi.MAUS_MAX_PACKET_BYTES // 4):
        yield text[offset : offset + abi.MAUS_MAX_PACKET_BYTES // 4].encode(
            'utf-16-le', errors='surrogatepass'
        )


def text_size(text: str) -> int:
    return sum(len(chunk) for chunk in text_chunks(text))


def list_chunks(items: list[str]) -> Iterator[bytes]:
    yield struct.pack('<Q', len(items))
    for item in items:
        yield struct.pack('<Q', text_size(item) // 2)
        yield from text_chunks(item)


def list_size(items: list[str]) -> int:
    return 8 + sum(8 + text_size(item) for item in items)


def decode_text(raw: bytes) -> str:
    if len(raw) % 2:
        raise ValueError('Native UTF16 text has an odd byte length')
    return raw.decode('utf-16-le', errors='surrogatepass')


def decode_list(raw: bytes) -> list[str]:
    offset = 0

    def integer() -> int:
        nonlocal offset
        if len(raw) - offset < 8:
            raise ValueError('Truncated native text-list length')
        value = struct.unpack_from('<Q', raw, offset)[0]
        offset += 8
        return value

    count = integer()
    if count > (len(raw) - offset) // 8:
        raise ValueError('Truncated native text-list entries')
    result = []
    for _ in range(count):
        length = integer() * 2
        if length > len(raw) - offset:
            raise ValueError('Truncated native text-list item')
        result.append(decode_text(raw[offset : offset + length]))
        offset += length
    if offset != len(raw):
        raise ValueError('Trailing bytes in native text list')
    return result
