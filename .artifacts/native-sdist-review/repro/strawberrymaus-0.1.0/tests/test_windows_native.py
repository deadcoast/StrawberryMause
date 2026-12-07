from __future__ import annotations

import ctypes
import importlib.util
from collections.abc import Callable
from threading import Event as StopEvent
from types import SimpleNamespace
from typing import cast

import pytest

from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid
from maus.platforms import windows
from maus.platforms.base import NativeError, PermissionDenied


def test_windows_adapter_exists() -> None:
    assert importlib.util.find_spec('maus.platforms.windows') is not None


def test_x64_abi_layout() -> None:
    from maus.platforms.windows import INPUT, MOUSEINPUT, MSLLHOOKSTRUCT

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(INPUT) == 40
        assert ctypes.sizeof(MOUSEINPUT) == 32
        assert ctypes.sizeof(MSLLHOOKSTRUCT) == 32
        assert INPUT.payload.offset == 8
        assert MOUSEINPUT.dwExtraInfo.offset == 24


class FakeAPI:
    """Deterministic OS boundary; no function in this class calls native input."""

    def __init__(self) -> None:
        self.pressed: set[int] = set()
        self.sent: list[windows.INPUT] = []
        self.messages: list[tuple[int, int, int]] = []
        self.forwarded: list[int] = []
        self.unhooked: list[int] = []
        self.callback: Callable[[int, int, int], int] | None = None
        self.fail_send_at = -1
        self.fail_install = False
        self.fail_unhook = False
        self.waits: list[int] = []

    def key_down(self, key: int) -> bool:
        return key in self.pressed

    def virtual_screen(self) -> ScreenSpec:
        return ScreenSpec(3840, 1080, -1920)

    def send(self, packet: windows.INPUT) -> None:
        if len(self.sent) == self.fail_send_at:
            self.fail_send_at = -1
            raise PermissionDenied('SendInput test failure')
        self.sent.append(windows.INPUT.from_buffer_copy(packet))

    def install_hook(
        self, callback: Callable[[int, int, int], int]
    ) -> tuple[int, object]:
        if self.fail_install:
            raise PermissionDenied('Hook test failure')
        self.callback = callback
        return 42, callback

    def unhook(self, hook: int) -> None:
        if self.fail_unhook:
            raise NativeError('Unhook test failure')
        self.unhooked.append(hook)

    def next_hook(self, code: int, message: int, pointer: int) -> int:
        self.forwarded.append(message)
        return 77

    def pump(self) -> bool:
        assert self.callback is not None
        if not self.messages:
            return False
        code, message, flags = self.messages.pop(0)
        raw = windows.MSLLHOOKSTRUCT()
        raw.pt.x, raw.pt.y, raw.flags = -100, 250, flags
        assert self.callback(code, message, ctypes.addressof(raw)) == 77
        return True

    def wait_messages(self, timeout_ms: int) -> bool:
        self.waits.append(timeout_ms)
        return True


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> tuple[windows.WindowsBackend, FakeAPI]:
    api = FakeAPI()
    monkeypatch.setattr(windows, '_Win32', lambda: api)
    return windows.WindowsBackend(), api


def action(kind: str, modifiers: tuple[str, ...] = (), button: str = 'left') -> Event:
    return Event('test', 0, Grid(0.5, 0.5), Action(kind, button, modifiers))


@pytest.mark.parametrize(('result', 'ready'), [(0, True), (258, False)])
def test_message_wait_uses_input_available_and_bounded_timeout(
    result: int,
    ready: bool,
) -> None:
    calls: list[tuple[object, ...]] = []

    def wait(*args: object) -> int:
        calls.append(args)
        return result

    api = windows._Win32.__new__(windows._Win32)
    api.user = cast(ctypes.WinDLL, SimpleNamespace(MsgWaitForMultipleObjectsEx=wait))
    assert api.wait_messages(5) is ready
    assert calls == [(0, None, 5, 0x04FF, 0x0004)]


@pytest.mark.parametrize('result', [0xFFFFFFFF, 1, 0xC0])
def test_message_wait_rejects_failed_and_unexpected_native_results(result: int) -> None:
    api = windows._Win32.__new__(windows._Win32)
    api.user = cast(
        ctypes.WinDLL,
        SimpleNamespace(
            MsgWaitForMultipleObjectsEx=lambda *args: result,
        ),
    )
    with pytest.raises(NativeError, match='MsgWaitForMultipleObjectsEx'):
        api.wait_messages(5)


def test_failed_message_wait_reports_win32_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = windows._Win32.__new__(windows._Win32)
    api.user = cast(
        ctypes.WinDLL,
        SimpleNamespace(
            MsgWaitForMultipleObjectsEx=lambda *args: 0xFFFFFFFF,
        ),
    )
    monkeypatch.setattr(windows.c, 'get_last_error', lambda: 1234)
    with pytest.raises(NativeError, match='MsgWaitForMultipleObjectsEx failed: 1234'):
        api.wait_messages(5)


@pytest.mark.parametrize('timeout_ms', [0, -1, 6, True, float('nan')])
def test_message_wait_rejects_unbounded_or_invalid_timeouts(timeout_ms: object) -> None:
    api = windows._Win32.__new__(windows._Win32)
    api.user = cast(ctypes.WinDLL, SimpleNamespace())
    with pytest.raises(ValueError):
        api.wait_messages(cast(int, timeout_ms))


def test_stop_during_message_wait_removes_hook(
    backend: tuple[windows.WindowsBackend, FakeAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native, api = backend
    stop = StopEvent()
    api.messages = [(0, 0x200, 0), (0, 0x200, 0)]
    received: list[RawMouseEvent] = []

    def wait(timeout_ms: int) -> bool:
        api.waits.append(timeout_ms)
        stop.set()
        return False

    monkeypatch.setattr(api, 'wait_messages', wait)
    native.capture(received.append, stop)
    assert api.waits == [5]
    assert len(received) == 1
    assert api.unhooked == [42] and not native._hook_refs


def test_wait_error_removes_hook_and_preserves_failure(
    backend: tuple[windows.WindowsBackend, FakeAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native, api = backend
    api.messages = [(0, 0x200, 0)]

    def fail(timeout_ms: int) -> bool:
        raise NativeError('Controlled message wait failure')

    monkeypatch.setattr(api, 'wait_messages', fail)
    with pytest.raises(NativeError, match='Controlled message wait failure'):
        native.capture(lambda event: None, StopEvent())
    assert api.unhooked == [42] and not native._hook_refs


def test_message_wait_is_clipped_to_remaining_capture_duration(
    backend: tuple[windows.WindowsBackend, FakeAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native, api = backend
    now = [0.0]
    api.messages = [(0, 0x200, 0), (0, 0x200, 0)]
    monkeypatch.setattr(windows.time, 'monotonic', lambda: now[0])

    def wait(timeout_ms: int) -> bool:
        api.waits.append(timeout_ms)
        now[0] += timeout_ms / 1000
        return False

    monkeypatch.setattr(api, 'wait_messages', wait)
    received: list[RawMouseEvent] = []
    native.capture(received.append, StopEvent(), duration_ms=3)
    assert api.waits == [3]
    assert len(received) == 1
    assert api.unhooked == [42] and not native._hook_refs


def test_capture_translates_buttons_drags_modifiers_and_always_forwards(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    api.pressed.update((0x10, 0x5C))
    api.messages = [
        (-1, 0x201, 0),
        (0, 0x201, 1),
        (0, 0x201, 0),
        (0, 0x200, 0),
        (0, 0x202, 0),
        (0, 0x200, 0),
        (0, 0x20A, 0),
    ]
    received: list[RawMouseEvent] = []
    native.capture(received.append, StopEvent())
    assert [event.type for event in received] == ['click', 'drag', 'release', 'move']
    assert all(event.modifiers == ('shift', 'cmd') for event in received)
    assert all((event.x, event.y) == (-100, 250) for event in received)
    assert len(api.forwarded) == 7
    assert api.unhooked == [42]
    assert received[0].timestamp_ms <= received[-1].timestamp_ms


def test_capture_callback_failure_forwards_and_removes_hook(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    api.messages = [(0, 0x201, 0)]

    def fail(event: RawMouseEvent) -> None:
        raise RuntimeError('queue full')

    with pytest.raises(NativeError, match='queue full'):
        native.capture(fail, StopEvent())
    assert api.forwarded == [0x201]
    assert api.unhooked == [42]


def test_capture_allows_explicit_injected_loopback(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    native.ignore_injected = False
    api.messages = [(0, 0x204, 1), (0, 0x205, 1)]
    events: list[RawMouseEvent] = []
    native.capture(events.append, StopEvent())
    assert [(event.button, event.type) for event in events] == [
        ('right', 'click'),
        ('right', 'release'),
    ]


def test_capture_cancellation_does_not_install(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    stop = StopEvent()
    stop.set()
    native.capture(lambda event: None, stop)
    native.capture(lambda event: None, StopEvent(), duration_ms=0)
    assert api.callback is None


def test_capture_install_failure_has_no_fallback(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    api.fail_install = True
    with pytest.raises(PermissionDenied, match='Hook'):
        native.capture(lambda event: None, StopEvent())
    assert not api.unhooked


def test_dispatch_tracks_owned_input_and_cleanup_is_idempotent(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    screen = ScreenSpec(1920, 1080, -1920)
    native.dispatch(action('click', ('shift',)), screen)
    native.dispatch(action('drag', ('shift',)), screen)
    native.dispatch(action('release', ('shift',)), screen)
    native.release_all()
    count = len(api.sent)
    native.release_all()
    assert len(api.sent) == count == 5
    assert api.sent[0].ki.wVk == 0x10
    assert api.sent[0].ki.dwFlags == 0
    assert [item.mi.dwFlags & 6 for item in api.sent[1:4]] == [2, 0, 4]
    assert api.sent[1].mi.dwFlags & 0xC001 == 0xC001
    assert api.sent[-1].ki.dwFlags == 2
    # The left monitor center is one quarter of the virtual desktop, not halfway.
    assert api.sent[1].mi.dx * 3840 // 65536 == 960


def test_preexisting_physical_input_is_never_released(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    api.pressed.update((1, 0x10))
    screen = ScreenSpec(1920, 1080)
    with pytest.raises(NativeError, match='physically held'):
        native.dispatch(action('click', ('shift',)), screen)
    native.dispatch(action('release'), screen)
    native.release_all()
    assert len(api.sent) == 1
    assert all(item.type == 0 and item.mi.dwFlags & 6 == 0 for item in api.sent)


def test_send_failure_releases_previously_acquired_modifier(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    api.fail_send_at = 1
    with pytest.raises(PermissionDenied, match='SendInput'):
        native.dispatch(action('click', ('ctrl',)), ScreenSpec(100, 100))
    assert len(api.sent) == 2
    assert api.sent[0].ki.wVk == api.sent[1].ki.wVk == 0x11
    assert api.sent[0].ki.dwFlags == 0
    assert api.sent[1].ki.dwFlags == 2


def test_escape_cancels_and_releases_owned_input(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    native.dispatch(action('click'), ScreenSpec(100, 100))
    api.pressed.add(0x1B)
    assert native.stop_requested()
    with pytest.raises(NativeError, match='Escape'):
        native.dispatch(action('drag'), ScreenSpec(100, 100))
    assert api.sent[-1].mi.dwFlags == 4


def test_free_move_with_owned_button_is_rejected(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    native.dispatch(action('click'), ScreenSpec(100, 100))
    with pytest.raises(NativeError, match='move'):
        native.dispatch(action('move'), ScreenSpec(100, 100))
    assert api.sent[-1].mi.dwFlags == 4


@pytest.mark.native
@pytest.mark.skipif(__import__('sys').platform != 'win32', reason='Windows only')
def test_native_readonly_displays_and_hook_lifecycle() -> None:
    native = windows.WindowsBackend()
    displays = native.displays()
    assert displays
    assert any(display.primary for display in displays)
    assert all(display.screen.width > 0 and display.scale > 0 for display in displays)
    # This installs/removes a passive hook; it never injects mouse or keyboard input.
    native.capture(lambda event: None, StopEvent(), duration_ms=30)


def test_cleanup_failure_retains_ownership_for_retry(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    native.dispatch(action('click', ('alt',)), ScreenSpec(100, 100))
    api.fail_send_at = 2
    with pytest.raises(NativeError, match='SendInput'):
        native.release_all()
    # Key release was still attempted even though mouse release failed.
    assert api.sent[-1].ki.wVk == 0x12 and api.sent[-1].ki.dwFlags == 2
    native.release_all()
    assert api.sent[-1].mi.dwFlags == 4


def test_stop_during_callback_is_prompt_and_removes_hook(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    stop = StopEvent()
    api.messages = [(0, 0x207, 0), (0, 0x208, 0)]
    events: list[RawMouseEvent] = []

    def emit(event: RawMouseEvent) -> None:
        events.append(event)
        stop.set()

    native.capture(emit, stop)
    assert len(events) == 1 and events[0].button == 'middle'
    assert api.unhooked == [42]


@pytest.mark.skipif(__import__('sys').platform != 'win32', reason='WinDLL boundary')
def test_native_sendinput_zero_count_is_reported_without_injecting() -> None:
    from types import SimpleNamespace
    from typing import cast

    native = windows._Win32.__new__(windows._Win32)
    native.user = cast(ctypes.WinDLL, SimpleNamespace(SendInput=lambda *args: 0))
    with pytest.raises(PermissionDenied, match='0/1'):
        native.send(windows.INPUT())


def test_unhook_failure_keeps_callback_alive_and_is_retryable(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    api.fail_unhook = True
    with pytest.raises(NativeError, match='Unhook'):
        native.capture(lambda event: None, StopEvent())
    assert native._hook_refs
    api.fail_unhook = False
    native.release_all()
    assert not native._hook_refs
    assert api.unhooked == [42]


def test_absolute_mapping_selects_each_addressable_virtual_pixel(
    backend: tuple[windows.WindowsBackend, FakeAPI],
) -> None:
    native, api = backend
    for offset in range(3840):
        native._mouse(0, (offset - 1920, 0))
        # Windows divides the 65536 absolute positions over the virtual extent.
        recovered = api.sent[-1].mi.dx * 3840 // 65536
        assert recovered == offset
