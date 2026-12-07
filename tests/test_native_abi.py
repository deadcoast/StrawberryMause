"""Production ctypes declarations agree with independently compiled C layouts."""

import ctypes as c
import hashlib
from pathlib import Path

from maus.ui.windows import abi
from scripts.native.abi_layout_probe import layouts


def test_native_binding_matches_every_independent_c_layout() -> None:
    expected = layouts()
    actual = {}
    for cls in abi.STRUCTURES:
        actual[cls.__name__] = {
            'size': c.sizeof(cls),
            'alignment': c.alignment(cls),
            'fields': {
                field[0]: {
                    'offset': getattr(cls, field[0]).offset,
                    'size': c.sizeof(field[1]),
                }
                for field in cls._fields_
            },
        }
    assert actual == expected
    header = Path('src/maus/native/windows/abi.h').read_bytes()
    assert abi.ABI_HEADER_SHA256 == hashlib.sha256(header).hexdigest()


def test_binding_preserves_wide_values_and_exact_binary64() -> None:
    original = 0.12345678901234567
    event = abi.MausVisibleEventV1(
        event_index=2**53 - 1,
        time_ms=2**53 - 1,
        normalized_x=original,
        normalized_y=1.0,
        action=abi.MAUS_RELEASE,
        button=abi.MAUS_RIGHT,
    )
    restored = abi.MausVisibleEventV1.from_buffer_copy(bytes(event))
    assert restored.event_index == restored.time_ms == 2**53 - 1
    assert restored.normalized_x.hex() == original.hex()
    assert restored.button == 2 and restored.action == 3
