"""Passive Win32 mouse capture and owned SendInput playback.

ABI contracts: Microsoft LowLevelMouseProc, MSLLHOOKSTRUCT, INPUT, SendInput,
SetProcessDpiAwarenessContext, and GetScaleFactorForMonitor documentation.
The native DLL boundary is isolated in _Win32 so failure tests never inject input.
"""

from __future__ import annotations

import ctypes as c
import math
import sys
import time
from collections.abc import Callable
from threading import Event as StopEvent
from threading import Lock, RLock

from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec, normalized_to_pixel
from maus.domain.session import Event, _integer
from maus.platforms.base import (
    Display,
    NativeError,
    NativeUnavailable,
    PermissionDenied,
)

DWORD = c.c_uint32
LONG = c.c_int32
WORD = c.c_uint16
ULONG_PTR = c.c_size_t
LRESULT = c.c_ssize_t
CALLBACK = getattr(c, 'WINFUNCTYPE', c.CFUNCTYPE)


class POINT(c.Structure):
    _fields_ = [('x', LONG), ('y', LONG)]


class RECT(c.Structure):
    _fields_ = [('left', LONG), ('top', LONG), ('right', LONG), ('bottom', LONG)]


class MSLLHOOKSTRUCT(c.Structure):
    _fields_ = [
        ('pt', POINT),
        ('mouseData', DWORD),
        ('flags', DWORD),
        ('time', DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class MOUSEINPUT(c.Structure):
    _fields_ = [
        ('dx', LONG),
        ('dy', LONG),
        ('mouseData', DWORD),
        ('dwFlags', DWORD),
        ('time', DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class KEYBDINPUT(c.Structure):
    _fields_ = [
        ('wVk', WORD),
        ('wScan', WORD),
        ('dwFlags', DWORD),
        ('time', DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class HARDWAREINPUT(c.Structure):
    _fields_ = [('uMsg', DWORD), ('wParamL', WORD), ('wParamH', WORD)]


class _Payload(c.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT), ('hi', HARDWAREINPUT)]


class INPUT(c.Structure):
    _anonymous_ = ('payload',)
    _fields_ = [('type', DWORD), ('payload', _Payload)]


class _MonitorInfo(c.Structure):
    _fields_ = [
        ('cbSize', DWORD),
        ('rcMonitor', RECT),
        ('rcWork', RECT),
        ('dwFlags', DWORD),
        ('szDevice', c.c_wchar * 32),
    ]


class _Message(c.Structure):
    _fields_ = [
        ('hwnd', c.c_void_p),
        ('message', DWORD),
        ('wParam', ULONG_PTR),
        ('lParam', LRESULT),
        ('time', DWORD),
        ('pt', POINT),
        ('lPrivate', DWORD),
    ]


_HOOKPROC = CALLBACK(LRESULT, c.c_int, ULONG_PTR, LRESULT)
_MONITORPROC = CALLBACK(c.c_int, c.c_void_p, c.c_void_p, c.POINTER(RECT), LRESULT)
_BUTTONS = {
    'left': (1, 0x0002, 0x0004),
    'right': (2, 0x0008, 0x0010),
    'middle': (4, 0x0020, 0x0040),
}
_MODIFIERS = {'shift': (0x10,), 'ctrl': (0x11,), 'alt': (0x12,), 'cmd': (0x5B, 0x5C)}
_MOUSE_MESSAGES = {
    0x201: ('left', 'click'),
    0x202: ('left', 'release'),
    0x204: ('right', 'click'),
    0x205: ('right', 'release'),
    0x207: ('middle', 'click'),
    0x208: ('middle', 'release'),
}


class _Win32:
    """ctypes functions have explicit ABI signatures before the first call."""

    def __init__(self) -> None:
        if sys.platform != 'win32':
            raise NativeUnavailable('Windows desktop APIs are unavailable')
        try:
            self.user = c.WinDLL('user32', use_last_error=True)
            self.kernel = c.WinDLL('kernel32', use_last_error=True)
            self.shcore = c.WinDLL('shcore', use_last_error=True)
            self._bind()
        except (OSError, AttributeError) as error:
            raise NativeUnavailable(
                f'Windows 10 desktop API unavailable: {error}'
            ) from error
        self.configure_dpi()

    def _bind(self) -> None:
        self.user.SetWindowsHookExW.argtypes = [c.c_int, _HOOKPROC, c.c_void_p, DWORD]
        self.user.SetWindowsHookExW.restype = c.c_void_p
        self.user.CallNextHookEx.argtypes = [c.c_void_p, c.c_int, ULONG_PTR, LRESULT]
        self.user.CallNextHookEx.restype = LRESULT
        self.user.UnhookWindowsHookEx.argtypes = [c.c_void_p]
        self.user.UnhookWindowsHookEx.restype = c.c_int
        self.kernel.GetModuleHandleW.argtypes = [c.c_wchar_p]
        self.kernel.GetModuleHandleW.restype = c.c_void_p
        self.user.PeekMessageW.argtypes = [
            c.POINTER(_Message),
            c.c_void_p,
            DWORD,
            DWORD,
            DWORD,
        ]
        self.user.PeekMessageW.restype = c.c_int
        self.user.MsgWaitForMultipleObjectsEx.argtypes = [
            DWORD,
            c.POINTER(c.c_void_p),
            DWORD,
            DWORD,
            DWORD,
        ]
        self.user.MsgWaitForMultipleObjectsEx.restype = DWORD
        self.user.TranslateMessage.argtypes = [c.POINTER(_Message)]
        self.user.TranslateMessage.restype = c.c_int
        self.user.DispatchMessageW.argtypes = [c.POINTER(_Message)]
        self.user.DispatchMessageW.restype = LRESULT
        self.user.GetAsyncKeyState.argtypes = [c.c_int]
        self.user.GetAsyncKeyState.restype = c.c_int16
        self.user.SendInput.argtypes = [c.c_uint, c.POINTER(INPUT), c.c_int]
        self.user.SendInput.restype = c.c_uint
        self.user.GetSystemMetrics.argtypes = [c.c_int]
        self.user.GetSystemMetrics.restype = c.c_int
        self.user.EnumDisplayMonitors.argtypes = [
            c.c_void_p,
            c.POINTER(RECT),
            _MONITORPROC,
            LRESULT,
        ]
        self.user.EnumDisplayMonitors.restype = c.c_int
        self.user.GetMonitorInfoW.argtypes = [c.c_void_p, c.POINTER(_MonitorInfo)]
        self.user.GetMonitorInfoW.restype = c.c_int
        self.user.SetProcessDpiAwarenessContext.argtypes = [c.c_void_p]
        self.user.SetProcessDpiAwarenessContext.restype = c.c_int
        self.user.GetThreadDpiAwarenessContext.argtypes = []
        self.user.GetThreadDpiAwarenessContext.restype = c.c_void_p
        self.user.GetAwarenessFromDpiAwarenessContext.argtypes = [c.c_void_p]
        self.user.GetAwarenessFromDpiAwarenessContext.restype = c.c_int
        self.shcore.GetScaleFactorForMonitor.argtypes = [c.c_void_p, c.POINTER(c.c_int)]
        self.shcore.GetScaleFactorForMonitor.restype = LONG

    def configure_dpi(self) -> None:
        if self.user.SetProcessDpiAwarenessContext(c.c_void_p(-4)):
            return
        context = self.user.GetThreadDpiAwarenessContext()
        if self.user.GetAwarenessFromDpiAwarenessContext(context) != 2:
            raise NativeUnavailable(
                'Per-monitor DPI awareness required; initialize the backend before UI'
            )

    def monitors(self) -> tuple[Display, ...]:
        displays: list[Display] = []
        errors: list[Exception] = []

        def visit(monitor: int, dc: int, rect: object, data: int) -> int:
            try:
                info = _MonitorInfo()
                info.cbSize = c.sizeof(info)
                if not self.user.GetMonitorInfoW(monitor, c.byref(info)):
                    raise NativeError(f'GetMonitorInfoW failed: {c.get_last_error()}')
                scale = c.c_int()
                result = self.shcore.GetScaleFactorForMonitor(monitor, c.byref(scale))
                if result != 0 or scale.value <= 0:
                    raise NativeError(f'Monitor scale query failed: HRESULT {result}')
                bounds = info.rcMonitor
                displays.append(
                    Display(
                        info.szDevice,
                        info.szDevice,
                        ScreenSpec(
                            bounds.right - bounds.left,
                            bounds.bottom - bounds.top,
                            bounds.left,
                            bounds.top,
                        ),
                        scale.value / 100,
                        bool(info.dwFlags & 1),
                    )
                )
                return 1
            except Exception as error:
                errors.append(error)
                return 0

        callback = _MONITORPROC(visit)
        success = self.user.EnumDisplayMonitors(None, None, callback, 0)
        if errors:
            raise errors[0]
        if not success or not displays:
            raise NativeError(f'No accessible displays: {c.get_last_error()}')
        return tuple(displays)

    def install_hook(
        self, callback: Callable[[int, int, int], int]
    ) -> tuple[int, object]:
        proc = _HOOKPROC(callback)
        module = self.kernel.GetModuleHandleW(None)
        hook = self.user.SetWindowsHookExW(14, proc, module, 0)
        if not hook:
            raise PermissionDenied(
                f'Mouse hook installation failed: {c.get_last_error()}'
            )
        return int(hook), proc

    def unhook(self, hook: int) -> None:
        if not self.user.UnhookWindowsHookEx(hook):
            raise NativeError(f'Mouse hook removal failed: {c.get_last_error()}')

    def next_hook(self, code: int, message: int, pointer: int) -> int:
        return int(self.user.CallNextHookEx(None, code, message, pointer))

    def pump(self) -> bool:
        message = _Message()
        # Bound each drain so stop is checked even under continuous input.
        for _ in range(128):
            if not self.user.PeekMessageW(c.byref(message), None, 0, 0, 1):
                return True
            if message.message == 0x12:  # WM_QUIT
                return False
            self.user.TranslateMessage(c.byref(message))
            self.user.DispatchMessageW(c.byref(message))
        return True

    def wait_messages(self, timeout_ms: int) -> bool:
        """Wake on messages instead of adding a polling delay to native input.

        MWMO_INPUTAVAILABLE also observes input seen but not removed by PeekMessage.
        No handles/alertable wait are used, so only input (0) or timeout (258) succeeds.
        The 5 ms cap preserves bounded Python stop-event and duration checks.
        https://learn.microsoft.com/windows/win32/api/winuser/
        nf-winuser-msgwaitformultipleobjectsex
        """
        _integer(timeout_ms, 'timeout_ms', 1)
        if timeout_ms > 5:
            raise ValueError('Message wait must not exceed 5 milliseconds')
        result = self.user.MsgWaitForMultipleObjectsEx(
            0,
            None,
            timeout_ms,
            0x04FF,
            0x0004,  # QS_ALLINPUT, MWMO_INPUTAVAILABLE
        )
        if result == 0:
            return True
        if result == 258:
            return False
        if result == 0xFFFFFFFF:
            raise NativeError(
                f'MsgWaitForMultipleObjectsEx failed: {c.get_last_error()}'
            )
        raise NativeError(f'Unexpected MsgWaitForMultipleObjectsEx result: {result}')

    def key_down(self, key: int) -> bool:
        return bool(self.user.GetAsyncKeyState(key) & 0x8000)

    def virtual_screen(self) -> ScreenSpec:
        return ScreenSpec(
            self.user.GetSystemMetrics(78),
            self.user.GetSystemMetrics(79),
            self.user.GetSystemMetrics(76),
            self.user.GetSystemMetrics(77),
        )

    def send(self, packet: INPUT) -> None:
        c.set_last_error(0)
        count = self.user.SendInput(1, c.byref(packet), c.sizeof(INPUT))
        if count != 1:
            raise PermissionDenied(
                f'SendInput inserted {count}/1 events (error {c.get_last_error()}); '
                'desktop access or target integrity may block playback'
            )


class WindowsBackend:
    """Initialize before QApplication; call capture on a dedicated worker thread."""

    def __init__(self, ignore_injected: bool = True) -> None:
        self._api = _Win32()
        self.ignore_injected = ignore_injected
        self._owned_buttons: set[str] = set()
        self._owned_modifiers: set[str] = set()
        self._playback_lock = RLock()
        self._capture_lock = Lock()
        self._hook_refs: dict[int, object] = {}

    def displays(self) -> tuple[Display, ...]:
        return self._api.monitors()

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        if duration_ms is not None:
            _integer(duration_ms, 'duration_ms')
        if stop.is_set() or duration_ms == 0:
            return
        if not self._capture_lock.acquire(blocking=False):
            raise NativeError('Capture is already running')
        try:
            self._remove_hooks()
            self._capture(emit, stop, duration_ms)
        finally:
            self._capture_lock.release()

    def _capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None,
    ) -> None:
        held = [
            name for name, codes in _BUTTONS.items() if self._api.key_down(codes[0])
        ]
        errors: list[BaseException] = []

        def callback(code: int, message: int, pointer: int) -> int:
            try:
                if code >= 0 and not stop.is_set():
                    raw = c.cast(pointer, c.POINTER(MSLLHOOKSTRUCT)).contents
                    if not (self.ignore_injected and raw.flags & 1):
                        action = _MOUSE_MESSAGES.get(message)
                        if message == 0x200:
                            action = (held[-1], 'drag') if held else ('left', 'move')
                        if action is not None:
                            button, kind = action
                            if kind == 'click' and button not in held:
                                held.append(button)
                            elif kind == 'release' and button in held:
                                held.remove(button)
                            modifiers = tuple(
                                name
                                for name, keys in _MODIFIERS.items()
                                if any(self._api.key_down(k) for k in keys)
                            )
                            emit(
                                RawMouseEvent(
                                    raw.pt.x,
                                    raw.pt.y,
                                    button,
                                    kind,
                                    modifiers,
                                    int(time.monotonic() * 1000),
                                )
                            )
            except BaseException as error:
                errors.append(error)
                stop.set()
            # Never suppress input, including on exceptions and negative hook codes.
            return self._api.next_hook(code, message, pointer)

        hook, proc = self._api.install_hook(callback)
        self._hook_refs[hook] = proc
        deadline = (
            None if duration_ms is None else time.monotonic() + duration_ms / 1000
        )
        try:
            while not stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                if not self._api.pump():
                    break
                if stop.is_set():
                    break
                wait_ms = 5
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    wait_ms = min(wait_ms, math.ceil(remaining * 1000))
                self._api.wait_messages(wait_ms)
        except BaseException as error:
            errors.append(error)
        finally:
            try:
                self._remove_hooks()
            except NativeError as error:
                errors.append(error)
        if errors:
            detail = '; '.join(str(error) for error in errors)
            raise NativeError(f'Capture failed: {detail}') from errors[0]

    def _remove_hooks(self) -> None:
        # Retain callback memory if Windows refuses removal; retry on cleanup.
        for hook in tuple(self._hook_refs):
            self._api.unhook(hook)
            del self._hook_refs[hook]

    def _key(self, modifier: str, release: bool) -> None:
        packet = INPUT()
        packet.type = 1
        packet.ki.wVk = _MODIFIERS[modifier][0]
        packet.ki.dwFlags = 2 if release else 0
        if modifier == 'cmd':
            packet.ki.dwFlags |= 1  # Windows key is an extended key.
        self._api.send(packet)

    def _mouse(self, flags: int, position: tuple[int, int] | None = None) -> None:
        packet = INPUT()
        if position is not None:
            desktop = self._api.virtual_screen()
            x, y = position
            if not desktop.contains(x, y):
                raise NativeError('Playback coordinate is outside the current desktop')
            # Target the center of each pixel's absolute-input interval.
            packet.mi.dx = min(
                65535, int((x - desktop.origin_x + 0.5) * 65536 / desktop.width)
            )
            packet.mi.dy = min(
                65535, int((y - desktop.origin_y + 0.5) * 65536 / desktop.height)
            )
            flags |= 0xE001  # ABSOLUTE | VIRTUALDESK | MOVE_NOCOALESCE | MOVE
        packet.mi.dwFlags = flags
        self._api.send(packet)

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        with self._playback_lock:
            try:
                if self.stop_requested():
                    raise NativeError('Playback cancelled by Escape')
                requested = set(event.action.modifiers)
                for modifier in tuple(self._owned_modifiers - requested):
                    self._key(modifier, True)
                    self._owned_modifiers.remove(modifier)
                for modifier in event.action.modifiers:
                    keys = _MODIFIERS[modifier]
                    if modifier not in self._owned_modifiers and not any(
                        self._api.key_down(key) for key in keys
                    ):
                        self._key(modifier, False)
                        self._owned_modifiers.add(modifier)
                button = event.action.button
                key, down, up = _BUTTONS[button]
                kind = event.action.type
                if (
                    kind in ('click', 'drag')
                    and button not in self._owned_buttons
                    and self._api.key_down(key)
                ):
                    raise NativeError(f'Cannot acquire physically held {button} button')
                if kind == 'move' and self._owned_buttons:
                    raise NativeError(
                        'Cannot perform a free move while a button is held'
                    )
                flags = 0
                acquire = (
                    kind in ('click', 'drag')
                    and button not in self._owned_buttons
                    and not self._api.key_down(key)
                )
                release = kind == 'release' and button in self._owned_buttons
                if acquire:
                    flags = down
                elif release:
                    flags = up
                self._mouse(
                    flags, normalized_to_pixel(event.grid.x, event.grid.y, screen)
                )
                if acquire:
                    self._owned_buttons.add(button)
                if release:
                    self._owned_buttons.remove(button)
            except BaseException as error:
                try:
                    self.release_all()
                except NativeError as cleanup:
                    raise NativeError(
                        f'{error}; cleanup also failed: {cleanup}'
                    ) from error
                raise

    def release_all(self) -> None:
        with self._playback_lock:
            errors: list[NativeError] = []
            for button in tuple(self._owned_buttons):
                try:
                    self._mouse(_BUTTONS[button][2])
                    self._owned_buttons.remove(button)
                except NativeError as error:
                    errors.append(error)
            for modifier in tuple(self._owned_modifiers):
                try:
                    self._key(modifier, True)
                    self._owned_modifiers.remove(modifier)
                except NativeError as error:
                    errors.append(error)
            if self._capture_lock.acquire(blocking=False):
                try:
                    self._remove_hooks()
                except NativeError as error:
                    errors.append(error)
                finally:
                    self._capture_lock.release()
            if errors:
                raise NativeError('; '.join(str(error) for error in errors))

    def stop_requested(self) -> bool:
        return self._api.key_down(0x1B)
