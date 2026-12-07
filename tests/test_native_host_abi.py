"""Real compiled Windows ABI boundaries; offscreen frames never inject input."""

from __future__ import annotations

import ctypes as c
import os
import sys
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from maus.ui.windows import abi as a


@pytest.fixture(scope='module')
def native_dll() -> c.CDLL:
    if sys.platform != 'win32':
        pytest.skip('Windows compiled native boundary only')
    root = Path(__file__).resolve().parents[1]
    path = Path(
        os.environ.get(
            'MAUS_NATIVE_TEST_DLL', str(root / '.artifacts/native/frame.dll')
        )
    )
    if not path.is_file():
        pytest.skip('Compile native frame module before its offscreen ABI tests')
    dll = c.CDLL(str(path.resolve()))
    signatures = {
        'maus_frame_create': [c.POINTER(a.MausFrameOptionsV1), c.POINTER(c.c_void_p)],
        'maus_frame_render': [c.c_void_p, c.c_void_p, c.c_uint32],
        'maus_frame_get_info': [c.c_void_p, c.POINTER(a.MausFrameInfoV1)],
        'maus_frame_copy': [c.c_void_p, c.c_void_p, c.c_uint64, c.POINTER(c.c_uint64)],
        'maus_frame_destroy': [c.POINTER(c.c_void_p)],
    }
    for name, arguments in signatures.items():
        function = getattr(dll, name)
        function.argtypes = arguments
        function.restype = c.c_int32
    return dll


def options(pixel_format: int = a.MAUS_RGB8) -> a.MausFrameOptionsV1:
    return a.MausFrameOptionsV1(
        c.sizeof(a.MausFrameOptionsV1), a.MAUS_ABI_V1, 64, 64, pixel_format, 0, 0
    )


def scene(
    timestamp: int = 0,
    *,
    last: a.MausVisibleEventV1 | None = None,
    trail: tuple[a.MausVisibleEventV1, ...] = (),
) -> bytes:
    value = a.MausFrameSceneV1()
    value.struct_bytes, value.abi_version = c.sizeof(value), a.MAUS_ABI_V1
    value.timestamp_ms = timestamp
    value.trail = a.MausArrayV1(
        c.sizeof(value), len(trail), c.sizeof(a.MausVisibleEventV1), 0
    )
    value.rings = a.MausArrayV1(0, 0, c.sizeof(a.MausVisibleEventV1), 0)
    if last is not None:
        value.last_event = last
        value.flags, value.held_button_mask = a.MAUS_FRAME_HAS_LAST, 1
    return bytes(value) + b''.join(bytes(item) for item in trail)


def event(timestamp: int = 0, x: float = 0.25) -> a.MausVisibleEventV1:
    return a.MausVisibleEventV1(1, timestamp, x, 0.25, a.MAUS_CLICK, a.MAUS_LEFT, 0, 0)


def test_frame_lifecycle_and_owned_rgb_buffer(native_dll: Any) -> None:  # noqa: ANN401
    handle = c.c_void_p()
    assert (
        native_dll.maus_frame_create(c.byref(options()), c.byref(handle)) == a.MAUS_OK
    )
    try:
        info = a.MausFrameInfoV1(c.sizeof(a.MausFrameInfoV1), a.MAUS_ABI_V1)
        assert native_dll.maus_frame_get_info(handle, c.byref(info)) == a.MAUS_E_BUSY
        timestamp = 2**40 + 123
        body = scene(timestamp, last=event(timestamp))
        assert native_dll.maus_frame_render(handle, body, len(body)) == a.MAUS_OK
        assert native_dll.maus_frame_get_info(handle, c.byref(info)) == a.MAUS_OK
        assert (info.width, info.height, info.stride_bytes) == (64, 64, 192)
        assert info.timestamp_ms == timestamp
        assert info.required_bytes == 64 * 64 * 3
        assert info.owned_raster_bytes == 64 * 64 * 4
        output = (c.c_ubyte * info.required_bytes)()
        written = c.c_uint64()
        assert (
            native_dll.maus_frame_copy(handle, output, len(output), c.byref(written))
            == a.MAUS_OK
        )
        assert written.value == len(output)
        center = 16 * info.stride_bytes + 16 * 3
        assert bytes(output[center : center + 3]) == bytes((255, 107, 107))
        assert bytes(output[:3]) == bytes((21, 24, 32))
    finally:
        assert native_dll.maus_frame_destroy(c.byref(handle)) == a.MAUS_OK
    assert handle.value is None
    assert native_dll.maus_frame_destroy(c.byref(handle)) == a.MAUS_OK


@pytest.mark.parametrize('pixel_format', [a.MAUS_RGB8, a.MAUS_RGBA8_STRAIGHT])
def test_frame_copy_small_buffer_is_untouched(
    native_dll: Any,  # noqa: ANN401
    pixel_format: int,
) -> None:
    handle = c.c_void_p()
    assert (
        native_dll.maus_frame_create(c.byref(options(pixel_format)), c.byref(handle))
        == a.MAUS_OK
    )
    try:
        body = scene()
        assert native_dll.maus_frame_render(handle, body, len(body)) == a.MAUS_OK
        output = (c.c_ubyte * 20)(*([91] * 20))
        written = c.c_uint64(99)
        assert (
            native_dll.maus_frame_copy(handle, output, len(output), c.byref(written))
            == a.MAUS_E_BUFFER
        )
        assert bytes(output) == bytes([91] * 20)
        assert written.value == 0
    finally:
        native_dll.maus_frame_destroy(c.byref(handle))


@pytest.mark.parametrize(
    'malformed',
    [
        scene(last=event(x=float('nan'))),
        scene(last=event(1)),
        scene(5, trail=(event(4), event(3))),
        scene(2000, trail=(event(0),)),
        b'\0' * 119,
    ],
)
def test_failed_frame_invalidates_previous_output(
    native_dll: Any,  # noqa: ANN401
    malformed: bytes,
) -> None:
    handle = c.c_void_p()
    assert (
        native_dll.maus_frame_create(c.byref(options()), c.byref(handle)) == a.MAUS_OK
    )
    try:
        valid = scene()
        assert native_dll.maus_frame_render(handle, valid, len(valid)) == a.MAUS_OK
        assert native_dll.maus_frame_render(handle, malformed, len(malformed)) < 0
        info = a.MausFrameInfoV1(c.sizeof(a.MausFrameInfoV1), a.MAUS_ABI_V1)
        assert native_dll.maus_frame_get_info(handle, c.byref(info)) == a.MAUS_E_BUSY
    finally:
        native_dll.maus_frame_destroy(c.byref(handle))


def test_frame_rejects_wrong_owner_thread(native_dll: Any) -> None:  # noqa: ANN401
    handle = c.c_void_p()
    assert (
        native_dll.maus_frame_create(c.byref(options()), c.byref(handle)) == a.MAUS_OK
    )
    results: list[int] = []

    def wrong_thread() -> None:
        info = a.MausFrameInfoV1(c.sizeof(a.MausFrameInfoV1), a.MAUS_ABI_V1)
        results.append(native_dll.maus_frame_get_info(handle, c.byref(info)))
        results.append(native_dll.maus_frame_destroy(c.byref(handle)))

    thread = Thread(target=wrong_thread)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert results == [a.MAUS_E_THREAD, a.MAUS_E_THREAD]
    assert handle.value is not None
    assert native_dll.maus_frame_destroy(c.byref(handle)) == a.MAUS_OK


def test_frame_allocation_limit_is_explicit(native_dll: Any) -> None:  # noqa: ANN401
    handle = c.c_void_p(123)
    settings = options()
    settings.max_owned_raster_bytes = 64 * 64 * 4 - 1
    assert (
        native_dll.maus_frame_create(c.byref(settings), c.byref(handle))
        == a.MAUS_E_CAPACITY
    )
    assert handle.value is None
