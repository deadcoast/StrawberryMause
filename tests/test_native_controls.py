"""Real hidden Win32 ABI tests: no input injection, activation or cursor motion."""

from __future__ import annotations

import ctypes as c
import sys
from collections.abc import Iterator
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from maus.ui.windows import abi as a
from maus.ui.windows.packets import Payload, decode_packet, encode_packet


class Host:
    def __init__(self, dll: c.CDLL, *, queue: int = 256) -> None:
        self.dll = dll
        self.handle = c.c_void_p()
        self.callback = a.MausWakeFn(lambda _: a.MAUS_OK)
        title = 'StrawberryMaus hidden ABI test nonce-6814'.encode('utf-16-le')
        options = a.MausCreateV1(
            c.sizeof(a.MausCreateV1),
            a.MAUS_ABI_V1,
            self.callback,
            None,
            6814,
            queue,
            0,
            a.MausTextV1(0, len(title) // 2),
        )
        assert (
            dll.maus_ui_create(
                c.byref(options), title, len(title), c.byref(self.handle)
            )
            == a.MAUS_OK
        )

    def apply(self, kind: int, payload: bytes, doc: int = 1, view: int = 1) -> int:
        packet = encode_packet(kind, payload, document=doc, revision=view)
        return self.dll.maus_ui_apply(self.handle, packet, len(packet))

    def state(self, *, edit: int = 1, title: str = 'Hidden session') -> int:
        fixed = a.MausStateV1(
            edit_revision=edit,
            duration_ms=2**55 + 123,
            event_count=3,
            speed=1,
            overlay_opacity=0.5,
            node_size_dip=10,
            path_width_dip=2,
        )
        payload = Payload(fixed)
        fixed.title, fixed.status = payload.text(title), payload.text('Ready')
        return self.apply(a.MAUS_UPDATE_STATE, payload.finish())

    def diagnostic(self) -> a.MausDiagnosticsV1:
        info = a.MausDiagnosticsV1(c.sizeof(a.MausDiagnosticsV1), a.MAUS_ABI_V1)
        assert self.dll.maus_ui_get_diagnostics(self.handle, c.byref(info)) == a.MAUS_OK
        return info

    def close(self) -> None:
        assert self.dll.maus_ui_destroy(c.byref(self.handle)) == a.MAUS_OK


@pytest.fixture(scope='module')
def dll() -> c.CDLL:
    if sys.platform != 'win32':
        pytest.skip('Windows native boundary')
    path = Path(__file__).resolve().parents[1] / (
        'src/maus/ui/windows/bin/win_amd64/maus_host.dll'
    )
    if not path.is_file():
        pytest.skip('Build full native host first')
    library = c.CDLL(str(path))
    signatures = {
        'maus_ui_create': [
            c.POINTER(a.MausCreateV1),
            c.c_void_p,
            c.c_uint32,
            c.POINTER(c.c_void_p),
        ],
        'maus_ui_apply': [c.c_void_p, c.c_void_p, c.c_uint32],
        'maus_ui_get_diagnostics': [c.c_void_p, c.POINTER(a.MausDiagnosticsV1)],
        'maus_ui_next_command': [
            c.c_void_p,
            c.c_void_p,
            c.c_uint32,
            c.POINTER(c.c_uint32),
        ],
        'maus_ui_destroy': [c.POINTER(c.c_void_p)],
        'maus_ui_blob_begin': [
            c.c_void_p,
            c.POINTER(a.MausBlobInfoV1),
            c.POINTER(c.c_uint64),
        ],
        'maus_ui_blob_append': [
            c.c_void_p,
            c.c_uint64,
            c.c_uint64,
            c.c_void_p,
            c.c_uint32,
        ],
        'maus_ui_blob_seal': [c.c_void_p, c.c_uint64],
        'maus_ui_blob_info': [c.c_void_p, c.c_uint64, c.POINTER(a.MausBlobInfoV1)],
        'maus_ui_blob_read': [
            c.c_void_p,
            c.c_uint64,
            c.c_uint64,
            c.c_void_p,
            c.c_uint32,
            c.POINTER(c.c_uint32),
        ],
        'maus_ui_blob_release': [c.c_void_p, c.POINTER(c.c_uint64)],
    }
    for name, arguments in signatures.items():
        fn = getattr(library, name)
        fn.argtypes, fn.restype = arguments, c.c_int32
    return library


@pytest.fixture
def host(dll: c.CDLL) -> Iterator[Host]:
    host = Host(dll)
    try:
        yield host
    finally:
        host.close()


def user32() -> Any:  # noqa: ANN401
    library = c.WinDLL('user32', use_last_error=True)
    library.SendMessageW.argtypes = [c.c_void_p, c.c_uint32, c.c_size_t, c.c_ssize_t]
    library.SendMessageW.restype = c.c_ssize_t
    library.IsWindow.argtypes = [c.c_void_p]
    library.IsWindowVisible.argtypes = [c.c_void_p]
    return library


@pytest.mark.parametrize('dpi', [96, 144, 192])
def test_hidden_dpi_layout_minimum_and_font(host: Host, dpi: int) -> None:
    """Synthetic DPI messages inspect owned HWND geometry, without input."""
    from ctypes import wintypes as w

    class MinMax(c.Structure):
        _fields_ = [
            (name, w.POINT) for name in ('reserved', 'max', 'pos', 'min', 'track')
        ]

    os = user32()
    os.GetDlgItem.argtypes, os.GetDlgItem.restype = [c.c_void_p, c.c_int], c.c_void_p
    os.GetClientRect.argtypes = [c.c_void_p, c.POINTER(w.RECT)]
    os.GetWindowRect.argtypes = [c.c_void_p, c.POINTER(w.RECT)]
    os.MapWindowPoints.argtypes = [c.c_void_p, c.c_void_p, c.c_void_p, c.c_uint]
    hwnd = host.diagnostic().host_hwnd
    suggested = w.RECT(100, 100, 100 + 800 * dpi // 96, 100 + 600 * dpi // 96)
    os.SendMessageW(hwnd, 0x02E0, dpi | dpi << 16, c.addressof(suggested))
    limits = MinMax()
    os.SendMessageW(hwnd, 0x24, 0, c.addressof(limits))
    assert limits.min.x >= 740 * dpi // 96
    assert limits.min.y >= 500 * dpi // 96
    client = w.RECT()
    assert os.GetClientRect(hwnd, c.byref(client))
    for control in (
        a.MAUS_CONTROL_RECORD,
        a.MAUS_CONTROL_DISPLAY,
        a.MAUS_CONTROL_POSITION,
        a.MAUS_CONTROL_DURATION,
        a.MAUS_CONTROL_EVENT_COUNT,
        a.MAUS_CONTROL_CONTRAST,
        a.MAUS_CONTROL_DELETE,
        103,
    ):
        child = os.GetDlgItem(hwnd, control)
        rect = w.RECT()
        assert os.GetWindowRect(child, c.byref(rect))
        os.MapWindowPoints(None, hwnd, c.byref(rect), 2)
        assert 0 <= rect.left < rect.right <= client.right
        assert 0 <= rect.top < rect.bottom <= client.bottom
    timeline = os.GetDlgItem(hwnd, a.MAUS_CONTROL_TIMELINE)
    rect = w.RECT()
    assert os.GetClientRect(timeline, c.byref(rect))
    assert rect.bottom == 204 * dpi // 96
    font = os.SendMessageW(os.GetDlgItem(hwnd, a.MAUS_CONTROL_RECORD), 0x31, 0, 0)
    gdi = c.WinDLL('gdi32')
    gdi.GetObjectW.argtypes = [c.c_void_p, c.c_int, c.c_void_p]
    logfont = c.create_string_buffer(92)
    assert gdi.GetObjectW(font, 92, logfont) == 92
    assert c.c_int32.from_buffer(logfont).value == -14 * dpi // 96
    assert os.IsWindowVisible(hwnd) == 0


def test_hidden_lifecycle_thread_and_stale_state(host: Host) -> None:
    info = host.diagnostic()
    assert info.instance_token == 6814
    assert info.windows_visible == 0
    assert user32().IsWindowVisible(info.host_hwnd) == 0
    assert host.state() == a.MAUS_OK
    assert host.state(edit=0) == a.MAUS_E_STALE
    assert host.state(title='a\0b') == a.MAUS_E_TEXT
    assert host.diagnostic().view_revision == 1
    results: list[int] = []

    def wrong_thread() -> None:
        results.append(host.dll.maus_ui_destroy(c.byref(host.handle)))

    thread = Thread(target=wrong_thread)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert results == [a.MAUS_E_THREAD]
    assert host.handle.value
    host.close()
    assert user32().IsWindow(info.host_hwnd) == 0


def test_property_escape_routes_stop_and_restores_timeline(host: Host) -> None:
    from ctypes import wintypes as w

    os = user32()
    os.GetDlgItem.argtypes, os.GetDlgItem.restype = [c.c_void_p, c.c_int], c.c_void_p
    os.GetFocus.restype = c.c_void_p
    os.GetForegroundWindow.restype = c.c_void_p
    os.PostMessageW.argtypes = [c.c_void_p, c.c_uint, c.c_size_t, c.c_ssize_t]
    os.PeekMessageW.argtypes = [
        c.POINTER(w.MSG),
        c.c_void_p,
        c.c_uint,
        c.c_uint,
        c.c_uint,
    ]
    foreground = os.GetForegroundWindow()
    hwnd = host.diagnostic().host_hwnd
    field = os.GetDlgItem(hwnd, 101)
    assert os.PostMessageW(field, 0x100, 0x1B, 0)
    message = w.MSG()
    assert os.PeekMessageW(c.byref(message), field, 0x100, 0x100, 1)
    assert message.message == 0  # The actual WH_GETMESSAGE router consumed it.
    assert os.GetFocus() == os.GetDlgItem(hwnd, a.MAUS_CONTROL_TIMELINE)
    buffer, required = c.create_string_buffer(a.MAUS_MAX_COMMAND_BYTES), c.c_uint32()
    assert (
        host.dll.maus_ui_next_command(
            host.handle, buffer, len(buffer), c.byref(required)
        )
        == a.MAUS_OK
    )
    assert decode_packet(buffer.raw[: required.value])[0].kind == a.MAUS_COMMAND_STOP
    assert os.GetForegroundWindow() == foreground
    assert os.IsWindowVisible(hwnd) == 0


def test_queue_small_buffer_preserves_command_and_overflow_reserves_stop(
    dll: c.CDLL,
) -> None:
    host = Host(dll, queue=2)
    try:
        info = host.diagnostic()
        os = user32()
        os.SendMessageW(info.host_hwnd, 0x111, a.MAUS_COMMAND_SAVE, 0)
        required = c.c_uint32()
        small = c.create_string_buffer(b'z' * 8)
        assert (
            dll.maus_ui_next_command(host.handle, small, 8, c.byref(required))
            == a.MAUS_E_BUFFER
        )
        assert small.raw[:8] == b'z' * 8
        os.SendMessageW(info.host_hwnd, 0x111, a.MAUS_COMMAND_OPEN, 0)
        assert host.diagnostic().sticky_failure == a.MAUS_E_CAPACITY
        buffer = c.create_string_buffer(a.MAUS_MAX_COMMAND_BYTES)
        kinds: list[int] = []
        for _ in range(2):
            assert (
                dll.maus_ui_next_command(
                    host.handle, buffer, len(buffer), c.byref(required)
                )
                == a.MAUS_OK
            )
            kinds.append(decode_packet(buffer.raw[: required.value])[0].kind)
        assert kinds == [a.MAUS_COMMAND_STOP, a.MAUS_COMMAND_SAVE]
        assert (
            dll.maus_ui_next_command(
                host.handle, buffer, len(buffer), c.byref(required)
            )
            == a.MAUS_EMPTY
        )
        assert host.diagnostic().wake_armed == 0
    finally:
        host.close()


def batch(sequence: int, *, flags: int, offset: int = 0) -> bytes:
    fixed = a.MausEventBatchV1(
        edit_revision=1,
        batch_sequence=sequence,
        source_event_count=3,
        duration_ms=2**55 + 123,
        transaction_event_count=2,
        chunk_offset=offset,
        flags=flags | a.MAUS_BATCH_TIMELINE,
        first_source_index=offset,
    )
    payload = Payload(fixed)
    event = a.MausVisibleEventV1(
        offset, 2**55 + offset, 0.5, 0.5, a.MAUS_CLICK, a.MAUS_LEFT, 0, 0
    )
    fixed.events = payload.array([event], a.MausVisibleEventV1)
    return payload.finish()


def test_timeline_chunk_transaction_and_offscreen_receipt(host: Host) -> None:
    assert host.state() == a.MAUS_OK
    viewport = a.MausViewportV1(2**55, 1000, 10, 500, 0)
    assert host.apply(a.MAUS_UPDATE_VIEWPORT, bytes(viewport)) == a.MAUS_OK
    assert host.apply(a.MAUS_UPDATE_EVENTS, batch(1, flags=a.MAUS_BATCH_FIRST)) == 0
    receipt = host.diagnostic().timeline_receipt
    assert receipt.status == a.MAUS_RECEIPT_REBUILDING
    assert receipt.paint_count == 0
    assert host.apply(a.MAUS_UPDATE_EVENTS, batch(2, flags=a.MAUS_BATCH_FIRST)) == (
        a.MAUS_E_BUSY
    )
    assert (
        host.apply(a.MAUS_UPDATE_EVENTS, batch(1, flags=a.MAUS_BATCH_LAST, offset=1))
        == a.MAUS_OK
    )
    receipt = host.diagnostic().timeline_receipt
    assert receipt.batch_sequence == 1
    assert receipt.submitted_source_count == 2
    assert receipt.status == a.MAUS_RECEIPT_OFFSCREEN
    assert receipt.paint_count == 0


def test_large_exact_blob_roundtrip_and_failed_seal(host: Host) -> None:
    raw = ('a\0\ud800' * 100_000).encode('utf-16-le', errors='surrogatepass')
    spec = a.MausBlobInfoV1(
        c.sizeof(a.MausBlobInfoV1),
        a.MAUS_ABI_V1,
        0,
        91,
        7,
        len(raw),
        a.MAUS_BLOB_UTF16,
        0,
    )
    token = c.c_uint64()
    assert (
        host.dll.maus_ui_blob_begin(host.handle, c.byref(spec), c.byref(token))
        == a.MAUS_OK
    )
    assert host.dll.maus_ui_blob_seal(host.handle, token) == a.MAUS_E_ARGUMENT
    for offset in range(0, len(raw), 100_000):
        chunk = raw[offset : offset + 100_000]
        assert (
            host.dll.maus_ui_blob_append(host.handle, token, offset, chunk, len(chunk))
            == a.MAUS_OK
        )
    assert host.dll.maus_ui_blob_seal(host.handle, token) == a.MAUS_OK
    output = bytearray()
    buffer = c.create_string_buffer(100_000)
    copied = c.c_uint32()
    while len(output) < len(raw):
        assert (
            host.dll.maus_ui_blob_read(
                host.handle, token, len(output), buffer, len(buffer), c.byref(copied)
            )
            == a.MAUS_OK
        )
        output.extend(buffer.raw[: copied.value])
    assert bytes(output) == raw
    assert host.diagnostic().owned_blob_bytes >= len(raw)
    assert host.dll.maus_ui_blob_release(host.handle, c.byref(token)) == a.MAUS_OK
    assert token.value == 0
    assert host.diagnostic().owned_blob_bytes == 0


def owned_dialog(host: Host) -> int:
    """Enumerate only this test's thread; match ownership before using HWND."""
    os = user32()
    os.GetWindow.argtypes = [c.c_void_p, c.c_uint32]
    os.GetWindow.restype = c.c_void_p
    callback_type = c.WINFUNCTYPE(c.c_int32, c.c_void_p, c.c_ssize_t)
    os.EnumThreadWindows.argtypes = [c.c_uint32, callback_type, c.c_ssize_t]
    info = host.diagnostic()
    found: list[int] = []

    @callback_type
    def visit(hwnd: int, _: int) -> int:
        if os.GetWindow(hwnd, 4) == info.host_hwnd:
            # Only the host's modeless dialogs use this private prefix.
            text = c.create_unicode_buffer(256)
            os.GetClassNameW.argtypes = [c.c_void_p, c.c_wchar_p, c.c_int]
            os.GetClassNameW(hwnd, text, len(text))
            if text.value.startswith('MausDialog_'):
                found.append(hwnd)
        return 1

    assert os.EnumThreadWindows(info.owner_thread_id, visit, 0)
    assert len(found) == 1
    return found[0]


def dialog_payload(text: str = 'unchanged') -> bytes:
    fixed = a.MausDialogV1(
        dialog_id=905,
        input_revision=0,
        kind=a.MAUS_DIALOG_FORM,
        buttons=a.MAUS_DIALOG_BUTTON_ACCEPT | a.MAUS_DIALOG_BUTTON_CANCEL,
        default_result=a.MAUS_DIALOG_CANCEL,
        preferred_width_dip=500,
        preferred_height_dip=400,
    )
    payload = Payload(fixed)
    fixed.title = payload.text('Owned hidden ABI dialog 905')
    fixed.explanation = payload.text('Review before applying')
    field = a.MausDialogFieldV1(field_id=17)
    field.label = payload.text('Description')
    field.value = payload.value(text)
    field.choices = payload.array([], a.MausChoiceV1)
    fixed.fields = payload.array([field], a.MausDialogFieldV1)
    return payload.finish()


def preview_payload(revision: int) -> bytes:
    fixed = a.MausDialogPreviewV1(dialog_id=905, input_revision=revision, valid=1)
    payload = Payload(fixed)
    fixed.explanation = payload.value('Validated exact input')
    return payload.finish()


def test_dialog_exact_text_preview_gate_and_explicit_close(host: Host) -> None:
    assert host.state() == a.MAUS_OK
    assert host.apply(a.MAUS_UPDATE_DIALOG, dialog_payload()) == a.MAUS_OK
    hwnd = owned_dialog(host)
    os = user32()
    os.GetDlgItem.argtypes = [c.c_void_p, c.c_int]
    os.GetDlgItem.restype = c.c_void_p
    os.IsWindowEnabled.argtypes = [c.c_void_p]
    os.SetWindowTextW.argtypes = [c.c_void_p, c.c_wchar_p]
    apply = os.GetDlgItem(hwnd, 1)
    edit = os.GetDlgItem(hwnd, 1000)
    assert not os.IsWindowVisible(hwnd)
    assert not os.IsWindowEnabled(apply)
    assert host.apply(a.MAUS_UPDATE_DIALOG_PREVIEW, preview_payload(0)) == a.MAUS_OK
    assert os.IsWindowEnabled(apply)
    assert os.SetWindowTextW(edit, 'exact changed text')
    assert not os.IsWindowEnabled(apply)
    # A previous queued preview is ordinary typing, never an error.
    assert host.apply(a.MAUS_UPDATE_DIALOG_PREVIEW, preview_payload(0)) == a.MAUS_OK
    assert not os.IsWindowEnabled(apply)
    assert host.apply(a.MAUS_UPDATE_DIALOG_PREVIEW, preview_payload(2)) == (
        a.MAUS_E_STALE
    )
    assert host.apply(a.MAUS_UPDATE_DIALOG_PREVIEW, preview_payload(1)) == a.MAUS_OK
    assert os.IsWindowEnabled(apply)
    os.SendMessageW(hwnd, 0x111, 1, 0)
    assert os.IsWindow(hwnd)  # Accept never closes before Python validation.
    buffer = c.create_string_buffer(a.MAUS_MAX_COMMAND_BYTES)
    required = c.c_uint32()
    kinds: list[int] = []
    for _ in range(2):
        assert (
            host.dll.maus_ui_next_command(
                host.handle, buffer, len(buffer), c.byref(required)
            )
            == a.MAUS_OK
        )
        header, reader = decode_packet(buffer.raw[: required.value])
        kinds.append(header.kind)
        reply = reader.record(a.MausDialogReplyV1)
        assert (reply.dialog_id, reply.input_revision) == (905, 1)
        field = reader.array(reply.fields, a.MausDialogFieldV1)[0]
        assert field.field_id == 17
        assert field.flags & a.MAUS_FIELD_CHANGED
        assert field.value.kind == a.MAUS_VALUE_TEXT_TOKEN
        info = a.MausBlobInfoV1(c.sizeof(a.MausBlobInfoV1), a.MAUS_ABI_V1)
        token = c.c_uint64(field.value.data.u64)
        assert (
            host.dll.maus_ui_blob_info(host.handle, token, c.byref(info)) == a.MAUS_OK
        )
        assert (info.owner_id, info.owner_revision) == (905, 1)
        raw = c.create_string_buffer(info.total_bytes)
        copied = c.c_uint32()
        assert (
            host.dll.maus_ui_blob_read(
                host.handle, token, 0, raw, len(raw), c.byref(copied)
            )
            == a.MAUS_OK
        )
        assert raw.raw.decode('utf-16-le') == 'exact changed text'
        assert host.dll.maus_ui_blob_release(host.handle, c.byref(token)) == 0
    assert kinds == [a.MAUS_COMMAND_DIALOG_CHANGE, a.MAUS_COMMAND_DIALOG_RESULT]
    reply = a.MausDialogReplyV1(dialog_id=905)
    assert host.apply(a.MAUS_UPDATE_DIALOG_CLOSE, bytes(reply)) == a.MAUS_OK
    assert not os.IsWindow(hwnd)


def test_dialog_nul_rejection_does_not_create_window(host: Host) -> None:
    assert host.state() == a.MAUS_OK
    assert host.apply(a.MAUS_UPDATE_DIALOG, dialog_payload('a\0b')) == a.MAUS_E_TEXT
    assert host.diagnostic().sticky_failure == a.MAUS_OK
    assert host.apply(a.MAUS_UPDATE_DIALOG, dialog_payload('intact')) == a.MAUS_OK
    assert owned_dialog(host)


def combined_batch(
    sequence: int,
    *,
    offset: int = 0,
    flags: int,
    timestamp: int = 2**55,
    total: int = 1,
) -> bytes:
    fixed = a.MausEventBatchV1(
        edit_revision=1,
        batch_sequence=sequence,
        source_event_count=3,
        duration_ms=2**55 + 123,
        transaction_event_count=total,
        chunk_offset=offset,
        flags=flags | a.MAUS_BATCH_TIMELINE | a.MAUS_BATCH_OVERLAY,
        first_source_index=offset,
    )
    payload = Payload(fixed)
    events = (
        []
        if flags & a.MAUS_BATCH_ABORT
        else [
            a.MausVisibleEventV1(
                offset, timestamp, 0.5, 0.5, a.MAUS_CLICK, a.MAUS_LEFT, 0, 0
            )
        ]
    )
    fixed.events = payload.array(events, a.MausVisibleEventV1)
    return payload.finish()


def test_both_surfaces_preflight_before_mutation_and_abort_failed_chunk(
    host: Host,
) -> None:
    assert host.state() == a.MAUS_OK
    one = combined_batch(1, flags=a.MAUS_BATCH_FIRST | a.MAUS_BATCH_LAST)
    # Unconfigured overlay rejects before a successful timeline mutation.
    assert host.apply(a.MAUS_UPDATE_EVENTS, one) == a.MAUS_E_STALE
    assert host.diagnostic().timeline_receipt.batch_sequence == 0
    config = a.MausOverlayV1(
        physical_width=64,
        physical_height=64,
        display_scale=1,
        opacity=0.5,
        node_size_dip=10,
        path_width_dip=2,
    )
    assert host.apply(a.MAUS_UPDATE_OVERLAY, bytes(config)) == a.MAUS_OK
    assert host.apply(a.MAUS_UPDATE_EVENTS, one) == a.MAUS_OK
    for receipt in (
        host.diagnostic().timeline_receipt,
        host.diagnostic().overlay_receipt,
    ):
        assert receipt.batch_sequence == 1
        assert receipt.submitted_source_count == 1
    assert (
        host.apply(
            a.MAUS_UPDATE_EVENTS, combined_batch(2, flags=a.MAUS_BATCH_FIRST, total=2)
        )
        == a.MAUS_OK
    )
    assert (
        host.apply(
            a.MAUS_UPDATE_EVENTS,
            combined_batch(
                2, offset=1, flags=a.MAUS_BATCH_LAST, timestamp=2**55 - 1, total=2
            ),
        )
        == a.MAUS_E_ARGUMENT
    )
    assert host.diagnostic().timeline_receipt.status == a.MAUS_RECEIPT_FAILED
    assert host.diagnostic().overlay_receipt.status == a.MAUS_RECEIPT_FAILED
    assert (
        host.apply(
            a.MAUS_UPDATE_EVENTS, combined_batch(2, flags=a.MAUS_BATCH_ABORT, total=0)
        )
        == a.MAUS_OK
    )
    assert (
        host.apply(
            a.MAUS_UPDATE_EVENTS,
            combined_batch(3, flags=a.MAUS_BATCH_FIRST | a.MAUS_BATCH_LAST),
        )
        == a.MAUS_OK
    )


def test_capture_watermark_uses_complete_source_count_after_sparse_rebuild(
    host: Host,
) -> None:
    assert host.state() == a.MAUS_OK
    config = a.MausOverlayV1(
        physical_width=64,
        physical_height=64,
        display_scale=1,
        opacity=0.5,
        node_size_dip=10,
        path_width_dip=2,
    )
    assert host.apply(a.MAUS_UPDATE_OVERLAY, bytes(config)) == a.MAUS_OK

    def records(
        sequence: int, start: int, stop: int, source: int, *, capture: bool = False
    ) -> bytes:
        fixed = a.MausEventBatchV1(
            edit_revision=1,
            batch_sequence=sequence,
            first_source_index=start,
            source_event_count=source,
            duration_ms=1000,
            transaction_event_count=stop - start,
            flags=a.MAUS_BATCH_FIRST
            | a.MAUS_BATCH_LAST
            | a.MAUS_BATCH_TIMELINE
            | a.MAUS_BATCH_OVERLAY
            | (a.MAUS_BATCH_APPEND if capture else 0),
        )
        payload = Payload(fixed)
        fixed.events = payload.array(
            [
                a.MausVisibleEventV1(i, i, 0.5, 0.5, a.MAUS_MOVE, a.MAUS_LEFT, 0, 0)
                for i in range(start, stop)
            ],
            a.MausVisibleEventV1,
        )
        return payload.finish()

    assert host.apply(a.MAUS_UPDATE_EVENTS, records(1, 10, 21, 100)) == a.MAUS_OK
    for start in (99, 102):
        assert (
            host.apply(
                a.MAUS_UPDATE_CAPTURE,
                records(2, start, start + 2, start + 2, capture=True),
            )
            == a.MAUS_E_ARGUMENT
        )
    assert (
        host.apply(a.MAUS_UPDATE_CAPTURE, records(2, 100, 102, 102, capture=True))
        == a.MAUS_OK
    )
    assert host.diagnostic().overlay_receipt.submitted_source_count == 102


def test_invalid_range_and_control_array_fail_before_any_control_change(
    host: Host,
) -> None:
    assert host.state() == a.MAUS_OK
    invalid = a.MausStateV1(
        edit_revision=1,
        duration_ms=100,
        range_start_ms=90,
        range_end_ms=50,
        flags=a.MAUS_RANGE_SET,
        speed=1,
        overlay_opacity=0.5,
        node_size_dip=10,
        path_width_dip=2,
    )
    assert host.apply(a.MAUS_UPDATE_STATE, bytes(invalid)) == a.MAUS_E_ARGUMENT
    payload = Payload(a.MausArrayV1())
    first = a.MausControlV1(
        control_id=a.MAUS_CONTROL_STATUS,
        flags=a.MAUS_CONTROL_ENABLED | a.MAUS_CONTROL_VISIBLE,
    )
    first.label = payload.text('Must remain unpublished')
    second = a.MausControlV1(
        control_id=a.MAUS_CONTROL_POSITION,
        flags=a.MAUS_CONTROL_ENABLED | a.MAUS_CONTROL_VISIBLE,
    )
    second.value = payload.value('bad\0text')
    payload.fixed = payload.array([first, second], a.MausControlV1)
    assert host.apply(a.MAUS_UPDATE_CONTROLS, payload.finish()) == a.MAUS_E_TEXT
    os = user32()
    os.GetDlgItem.argtypes = [c.c_void_p, c.c_int]
    os.GetDlgItem.restype = c.c_void_p
    os.GetWindowTextW.argtypes = [c.c_void_p, c.c_wchar_p, c.c_int]
    status = os.GetDlgItem(host.diagnostic().host_hwnd, a.MAUS_CONTROL_STATUS)
    text = c.create_unicode_buffer(100)
    os.GetWindowTextW(status, text, len(text))
    assert text.value == 'Ready'
