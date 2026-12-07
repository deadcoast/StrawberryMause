"""Opt-in Windows overlay geometry/hit proof against process-owned windows.

Default mode never injects input. --stimulus additionally performs one guarded
left-button node drag, releases owned input and restores the original cursor.
Run separately from all other desktop trials. Evidence includes before/after
source hashes; missing hardware coverage is reported rather than inferred.
"""

from __future__ import annotations

import argparse
import ctypes as c
import hashlib
import json
import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QByteArray,
    QEvent,
    QObject,
    QPointF,
    Qt,
)
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from maus.domain.geometry import ScreenSpec, normalized_to_pixel, pixel_to_normalized
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.platforms.base import NativeError
from maus.platforms.windows import (
    INPUT,
    MSLLHOOKSTRUCT,
    POINT,
    RECT,
    WindowsBackend,
    _Message,
    _Win32,
)
from maus.ui.overlay import BerryOverlay

HIT_POINTS = ('press_center', 'press_halo', 'release_center', 'grid_dot',
              'path', 'empty', 'outside_halo')
INPUT_KEYS = (1, 2, 4, 0x10, 0x11, 0x12, 0x5B, 0x5C)


class WINDOWPOS(c.Structure):
    _fields_ = [('hwnd', c.c_void_p), ('hwndInsertAfter', c.c_void_p),
                ('x', c.c_int32), ('y', c.c_int32), ('cx', c.c_int32),
                ('cy', c.c_int32), ('flags', c.c_uint32)]


def copy_window_position(pointer: int) -> dict[str, int]:
    if not pointer:
        raise NativeError('WINDOWPOS pointer is null')
    value = c.cast(pointer, c.POINTER(WINDOWPOS)).contents
    return dict(hwnd=int(value.hwnd or 0), insert_after=int(value.hwndInsertAfter or 0),
                x=value.x, y=value.y, width=value.cx, height=value.cy,
                flags=value.flags)


class CallMarkers:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.count = 0

    def mark(self, label: str, hwnd: int = 0) -> None:
        self.count += 1
        if len(self.events) < 128:
            self.events.append(dict(label=label, hwnd=hwnd,
                                    observed_at_ns=time.perf_counter_ns()))


class DiagnosticOverlay(BerryOverlay):
    """Bracket the existing sync call; leave its behavior unchanged."""

    def __init__(self, markers: CallMarkers) -> None:
        self.markers = markers
        super().__init__()

    def _sync_hit_surface(self) -> None:
        self.markers.mark('overlay.sync.before', int(self.effectiveWinId()))
        try:
            super()._sync_hit_surface()
        finally:
            self.markers.mark('overlay.sync.after', int(self.effectiveWinId()))


_failed_mouse_hooks: list[PassiveMouseTrace] = []


def inside_regions(point: tuple[int, int], regions: list[ScreenSpec]) -> bool:
    return any(r.origin_x <= point[0] < r.origin_x + r.width
               and r.origin_y <= point[1] < r.origin_y + r.height for r in regions)


class PassiveMouseTrace:
    """Observe mouse provenance; retain no positions outside owned rectangles."""

    def __init__(self, api: _Win32, regions: list[ScreenSpec], nonce: int) -> None:
        self.api, self.regions, self.nonce = api, regions, nonce
        self.samples: list[dict[str, Any]] = []
        self.counts = dict(inside=0, outside=0, dropped=0, errors=0)
        self.handle: int | None = None
        self.callback_ref: object | None = None
        self.removed = True

    def start(self) -> None:
        if self.handle is not None:
            raise NativeError('Passive mouse trace already installed')
        self.handle, self.callback_ref = self.api.install_hook(self._callback)
        self.removed = False

    def _callback(self, code: int, message: int, pointer: int) -> int:
        try:
            if code >= 0:
                if not pointer:
                    raise NativeError('Mouse provenance pointer is null')
                raw = c.cast(pointer, c.POINTER(MSLLHOOKSTRUCT)).contents
                inside = inside_regions((raw.pt.x, raw.pt.y), self.regions)
                self.counts['inside' if inside else 'outside'] += 1
                if inside:
                    if len(self.samples) < 512:
                        self.samples.append(dict(
                            message=message, point=[raw.pt.x, raw.pt.y],
                            native_time_ms=raw.time, flags=raw.flags,
                            injected=bool(raw.flags & 1),
                            lower_integrity_injected=bool(raw.flags & 2),
                            nonce=raw.dwExtraInfo,
                            authored=raw.dwExtraInfo == self.nonce,
                            observed_at_ns=time.perf_counter_ns(),
                        ))
                    else:
                        self.counts['dropped'] += 1
        except Exception:
            self.counts['errors'] += 1
        # Observational even for malformed/negative-code callbacks.
        return self.api.next_hook(code, message, pointer)

    def close(self) -> None:
        if self.handle is None:
            return
        try:
            self.api.unhook(self.handle)
        except Exception:
            # Never let an installed native callback become a freed Python object.
            if self not in _failed_mouse_hooks:
                _failed_mouse_hooks.append(self)
            raise
        self.handle, self.callback_ref, self.removed = None, None, True
        if self in _failed_mouse_hooks:
            _failed_mouse_hooks.remove(self)


def source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    files = (Path(__file__).resolve(), root / 'pyproject.toml', root / 'uv.lock',
             *sorted((root / 'src' / 'maus').rglob('*.py')))
    return {str(path.relative_to(root)).replace('\\', '/'):
            hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def validate_hit(
    *, hwnd: int, root_hwnd: int, owner_pid: int, expected_hwnd: int,
    expected_pid: int, title: str, expected_title: str,
) -> None:
    """Fail closed before any packet if an exact owned target cannot be proved."""
    if (not hwnd or root_hwnd != expected_hwnd or owner_pid != expected_pid
            or not expected_title or title != expected_title):
        raise NativeError('Own-window HWND/PID/nonce guard failed; no packet sent')


class NativeWindows:
    def __init__(self) -> None:
        self.user = c.WinDLL('user32', use_last_error=True)
        for name, arguments, result in (
            ('WindowFromPoint', [POINT], c.c_void_p),
            ('GetAncestor', [c.c_void_p, c.c_uint], c.c_void_p),
            ('GetWindowThreadProcessId', [c.c_void_p, c.POINTER(c.c_ulong)], c.c_ulong),
            ('GetWindowTextW', [c.c_void_p, c.c_wchar_p, c.c_int], c.c_int),
            ('GetWindowRect', [c.c_void_p, c.POINTER(RECT)], c.c_int),
            ('GetClientRect', [c.c_void_p, c.POINTER(RECT)], c.c_int),
            ('ClientToScreen', [c.c_void_p, c.POINTER(POINT)], c.c_int),
            ('GetCursorPos', [c.POINTER(POINT)], c.c_int),
            ('SetCursorPos', [c.c_int, c.c_int], c.c_int),
            ('GetCapture', [], c.c_void_p),
            ('GetForegroundWindow', [], c.c_void_p),
            ('GetActiveWindow', [], c.c_void_p),
            ('GetMessageExtraInfo', [], c.c_ssize_t),
            ('SetForegroundWindow', [c.c_void_p], c.c_int),
            ('GetWindow', [c.c_void_p, c.c_uint], c.c_void_p),
            ('GetTopWindow', [c.c_void_p], c.c_void_p),
            ('GetWindowLongPtrW', [c.c_void_p, c.c_int], c.c_ssize_t),
        ):
            function = getattr(self.user, name)
            function.argtypes, function.restype = arguments, result

    def rectangle(self, hwnd: int, *, client: bool = False) -> ScreenSpec:
        bounds = RECT()
        method = self.user.GetClientRect if client else self.user.GetWindowRect
        if not method(hwnd, c.byref(bounds)):
            raise NativeError('Native owned-window rectangle query failed')
        origin = POINT(bounds.left, bounds.top)
        if client and not self.user.ClientToScreen(hwnd, c.byref(origin)):
            raise NativeError('Native client origin query failed')
        return ScreenSpec(bounds.right - bounds.left, bounds.bottom - bounds.top,
                          origin.x, origin.y)

    def client_point(self, hwnd: int, x: int, y: int) -> tuple[int, int]:
        point = POINT(x, y)
        if not self.user.ClientToScreen(hwnd, c.byref(point)):
            raise NativeError('Owned client point query failed')
        return point.x, point.y

    def hit(self, point: tuple[int, int]) -> dict[str, Any]:
        hwnd = int(self.user.WindowFromPoint(POINT(*point)) or 0)
        root = int(self.user.GetAncestor(hwnd, 2) or 0)
        pid = c.c_ulong()
        self.user.GetWindowThreadProcessId(hwnd, c.byref(pid))
        title = c.create_unicode_buffer(256)
        self.user.GetWindowTextW(root, title, len(title))
        return {'hwnd': hwnd, 'root_hwnd': root, 'owner_pid': pid.value,
                'title': title.value, 'physical_point': list(point)}

    def guard(
        self, point: tuple[int, int], windows: dict[int, str], *,
        pid: int | None = None,
    ) -> dict[str, Any]:
        hit = self.hit(point)
        root = hit['root_hwnd']
        validate_hit(hwnd=hit['hwnd'], root_hwnd=root, owner_pid=hit['owner_pid'],
                     expected_hwnd=root if root in windows else -1,
                     expected_pid=os.getpid() if pid is None else pid,
                     title=hit['title'],
                     expected_title=windows.get(root, ''))
        return hit

    def snapshot(self, windows: dict[int, str]) -> dict[str, Any]:
        """Record known window state; omit foreign titles/handles from z order."""
        rows = []
        for hwnd, expected_title in windows.items():
            pid = c.c_ulong()
            self.user.GetWindowThreadProcessId(hwnd, c.byref(pid))
            title = c.create_unicode_buffer(256)
            self.user.GetWindowTextW(hwnd, title, len(title))
            owner = int(self.user.GetWindow(hwnd, 4) or 0)
            bounds = RECT()
            valid = bool(self.user.GetWindowRect(hwnd, c.byref(bounds)))
            rows.append(dict(
                hwnd=hwnd, pid=pid.value,
                identity_matches=title.value == expected_title,
                owner_hwnd=owner if owner in windows else 0,
                has_other_owner=bool(owner and owner not in windows),
                style=self.user.GetWindowLongPtrW(hwnd, -16),
                exstyle=self.user.GetWindowLongPtrW(hwnd, -20),
                rectangle=[bounds.left, bounds.top, bounds.right, bounds.bottom]
                if valid and title.value == expected_title else None,
            ))
        order, visited = [], set()
        hwnd = int(self.user.GetTopWindow(None) or 0)
        while hwnd and hwnd not in visited and len(visited) < 512:
            visited.add(hwnd)
            if hwnd in windows:
                order.append(hwnd)
            hwnd = int(self.user.GetWindow(hwnd, 2) or 0)
        foreground = int(self.user.GetForegroundWindow() or 0)
        active = int(self.user.GetActiveWindow() or 0)
        return dict(windows=rows, owned_z_order=order, z_order_complete=not hwnd,
                    foreground_hwnd=foreground if foreground in windows else 0,
                    foreground_is_other=bool(foreground and foreground not in windows),
                    active_hwnd=active if active in windows else 0)


class TaggedWindows(_Win32):
    def __init__(self, nonce: int) -> None:
        super().__init__()
        self.nonce = nonce
        self.packets = 0
        self.packet_log: list[dict[str, Any]] = []

    def send(self, packet: INPUT) -> None:
        if packet.type != 0:
            raise NativeError('This check permits only mouse packets')
        packet.mi.dwExtraInfo = self.nonce
        entry = {'flags': packet.mi.dwFlags, 'dx': packet.mi.dx, 'dy': packet.mi.dy,
                 'nonce': self.nonce, 'accepted': False,
                 'sent_at_ns': time.perf_counter_ns()}
        self.packet_log.append(entry)
        super().send(packet)
        entry['accepted'] = True
        self.packets += 1


class EventTrace(QObject):
    """Observe actual Qt delivery without accepting or redirecting input."""

    def __init__(self, native: NativeWindows | None = None,
                 regions: list[ScreenSpec] | None = None) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []
        self.native, self.regions = native, regions
        self.outside_count = 0
        self.dropped = 0
        self.errors = 0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(watched, QWidget) and event.type() in (
            QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseMove, QEvent.Type.FocusIn, QEvent.Type.FocusOut,
            QEvent.Type.GrabMouse, QEvent.Type.UngrabMouse,
            QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate,
        ):
            entry: dict[str, Any] = {
                'event': event.type().name, 'hwnd': int(watched.effectiveWinId()),
                'title': watched.windowTitle(),
                'observed_at_ns': time.perf_counter_ns(),
            }
            if isinstance(event, QMouseEvent):
                if self.native is not None and self.regions is not None:
                    scale = watched.devicePixelRatioF()
                    try:
                        point = self.native.client_point(
                            int(watched.effectiveWinId()),
                            round(event.position().x() * scale),
                            round(event.position().y() * scale),
                        )
                    except Exception:
                        self.errors += 1
                        return False
                    if not inside_regions(point, self.regions):
                        self.outside_count += 1
                        return False
                entry['position'] = [event.position().x(), event.position().y()]
                entry['button'] = event.button().name
                entry['buttons'] = event.buttons().value
            if len(self.events) < 512:
                self.events.append(entry)
            else:
                self.dropped += 1
        return False


class NativeTrace(QAbstractNativeEventFilter):
    """Observe only this probe's HWNDs; never alter native message handling."""

    def __init__(self, native: NativeWindows, windows: dict[int, str],
                 regions: list[ScreenSpec] | None = None) -> None:
        super().__init__()
        self.native, self.windows = native, windows
        self.events: list[dict[str, Any]] = []
        self.counts: dict[str, int] = {}
        self.errors = 0
        self.regions = regions
        self.outside_count = 0

    def nativeEventFilter(
        self, eventType: QByteArray | bytes | bytearray | memoryview,
        message: int, /,
    ) -> bool:
        event_type = (eventType.data() if isinstance(eventType, QByteArray)
                      else eventType)
        if bytes(event_type) != b'windows_generic_MSG':
            return False
        msg = c.cast(int(message), c.POINTER(_Message)).contents
        names = {0x21: 'WM_MOUSEACTIVATE', 0x84: 'WM_NCHITTEST',
                 0x201: 'WM_LBUTTONDOWN', 0x202: 'WM_LBUTTONUP',
                 0x200: 'WM_MOUSEMOVE', 0x6: 'WM_ACTIVATE',
                 0x46: 'WM_WINDOWPOSCHANGING', 0x47: 'WM_WINDOWPOSCHANGED',
                 0x215: 'WM_CAPTURECHANGED'}
        if msg.hwnd in self.windows and msg.message in names:
            name = names[msg.message]
            self.counts[name] = self.counts.get(name, 0) + 1
            if self.regions is not None and msg.message in (0x84, 0x200, 0x201, 0x202):
                point = (c.c_int16(msg.lParam & 0xFFFF).value,
                         c.c_int16((msg.lParam >> 16) & 0xFFFF).value)
                try:
                    if msg.message != 0x84:
                        point = self.native.client_point(msg.hwnd, *point)
                    if not inside_regions(point, self.regions):
                        self.outside_count += 1
                        return False
                except Exception:
                    self.errors += 1
                    return False
            if len(self.events) >= 512:
                return False
            entry = {
                'message': names[msg.message], 'hwnd': msg.hwnd,
                'title': self.windows[msg.hwnd], 'wparam': msg.wParam,
                'lparam': msg.lParam, 'observed_at_ns': time.perf_counter_ns(),
                'native_time_ms': msg.time,
                'message_extra_info': self.native.user.GetMessageExtraInfo(),
            }
            try:
                if msg.message in (0x46, 0x47):
                    position = copy_window_position(msg.lParam)
                    insert_after = position['insert_after']
                    # Preserve special HWND_TOP/BOTTOM/TOPMOST/NOTOPMOST values.
                    special = {0, 1, c.c_void_p(-1).value, c.c_void_p(-2).value}
                    entry['insert_after_is_other'] = (
                        insert_after not in self.windows and insert_after not in special
                    )
                    if entry['insert_after_is_other']:
                        position['insert_after'] = 0
                    entry['window_position'] = position
                if msg.message in (0x46, 0x47, 0x6, 0x21, 0x201, 0x202):
                    entry['window_state'] = self.native.snapshot(self.windows)
            except Exception as error:
                self.errors += 1
                entry['observation_error'] = type(error).__name__
            self.events.append(entry)
        return False


class Target(QWidget):
    def __init__(self, title: str) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle(title)
        self.received: list[str] = []

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.received.append('press')

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.received.append('release')


def validate_child_ready(
    ready: dict[str, Any], *, pid: int, parent_pid: int, token: str, script_hash: str,
) -> None:
    if (ready.get('kind') != 'ready' or ready.get('pid') != pid
            or ready.get('parent_pid') != parent_pid or ready.get('token') != token
            or ready.get('title') != f'Maus owned child sentinel {token}'
            or ready.get('script_hash') != script_hash
            or type(ready.get('hwnd')) is not int or ready['hwnd'] <= 0):
        raise NativeError('Child sentinel parent/PID/HWND/nonce/source guard failed')


class SentinelProcess:
    """Direct owned child with bounded startup, receipt channel and shutdown."""

    def __init__(self, app: QApplication, token: str, geometry: list[int]) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix='maus-owned-sentinel-')
        configuration = Path(self.directory.name) / 'sentinel.json'
        configuration.write_text(json.dumps({
            'parent_pid': os.getpid(), 'token': token, 'geometry': geometry,
        }), encoding='utf-8')
        self.process = subprocess.Popen(
            [getattr(sys, '_base_executable', sys.executable),
             str(Path(__file__).resolve()), '--sentinel-child',
             str(configuration)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path)},
        )
        self.messages: list[dict[str, Any]] = []
        self.pending: queue.Queue[dict[str, Any]] = queue.Queue()
        self.closed = False
        self.forced = False

        def read() -> None:
            assert self.process.stdout is not None
            for line in self.process.stdout:
                try:
                    value = json.loads(line)
                    if not isinstance(value, dict):
                        raise ValueError('Expected object')
                    self.pending.put(value)
                except ValueError as error:
                    self.pending.put({'kind': 'error', 'error': str(error)})

        self.reader = threading.Thread(target=read, daemon=True,
                                       name='owned-sentinel-read')
        self.reader.start()
        try:
            await_delivery(app.processEvents, lambda: bool(self.poll()), timeout=3)
            self.ready = self.messages[0]
            validate_child_ready(
                self.ready, pid=self.process.pid, parent_pid=os.getpid(), token=token,
                script_hash=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            )
        except BaseException:
            self.close()
            raise

    def poll(self) -> list[dict[str, Any]]:
        while True:
            try:
                self.messages.append(self.pending.get_nowait())
            except queue.Empty:
                return self.messages

    def input_receipts(self) -> list[dict[str, Any]]:
        return [message for message in self.poll() if message.get('kind') == 'input']

    def close(self) -> dict[str, Any]:
        if not self.closed:
            self.closed = True
            try:
                if self.process.stdin is not None:
                    self.process.stdin.write('CLOSE\n')
                    self.process.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.forced = True
                self.process.terminate()
                self.process.wait(timeout=2)
            self.reader.join(1)
            self.poll()
            self.directory.cleanup()
        return {'pid': self.process.pid, 'exit_code': self.process.returncode,
                'forced_termination': self.forced, 'messages': self.messages,
                'passed': self.process.returncode == 0 and not self.forced}


class NativeButtonMatcher:
    """Consume native button messages once, in order, at the Qt event's point."""

    def __init__(self) -> None:
        self.next_index = 0
        self.held = False

    def consume(
        self, events: list[dict[str, Any]], hwnd: int, action: str,
        point: tuple[int, int], button: str,
    ) -> dict[str, Any] | None:
        if button != 'LeftButton' or action not in ('press', 'release'):
            return None
        if (action == 'press') == self.held:
            return None
        wanted = 'WM_LBUTTONDOWN' if action == 'press' else 'WM_LBUTTONUP'
        for index in range(self.next_index, len(events)):
            event = events[index]
            if (event['hwnd'] != hwnd or event['message'] not in
                    ('WM_LBUTTONDOWN', 'WM_LBUTTONUP')):
                continue
            packed = event['lparam']
            native_point = (c.c_short(packed & 0xFFFF).value,
                            c.c_short((packed >> 16) & 0xFFFF).value)
            if event['message'] != wanted or native_point != point:
                return None
            self.next_index, self.held = index + 1, action == 'press'
            return dict(event, trace_index=index)
        return None


def validate_child_input(
    receipt: dict[str, Any], *, action: str, nonce: int, pid: int, hwnd: int,
    token: str,
) -> None:
    native = receipt.get('native_message') or {}
    expected_message = 'WM_LBUTTONDOWN' if action == 'press' else 'WM_LBUTTONUP'
    packed = native.get('lparam', 0)
    point = [c.c_short(packed & 0xFFFF).value,
             c.c_short((packed >> 16) & 0xFFFF).value]
    if (receipt.get('action') != action or receipt.get('nonce') != nonce
            or receipt.get('pid') != pid or receipt.get('hwnd') != hwnd
            or receipt.get('token') != token or receipt.get('button') != 'LeftButton'
            or native.get('message') != expected_message or native.get('hwnd') != hwnd
            or native.get('message_extra_info') != nonce
            or type(native.get('trace_index')) is not int
            or receipt.get('physical_client_point') != point):
        raise NativeError('Owned child input receipt native provenance mismatch')


def node_button_provenance(
    native_events: list[dict[str, Any]], qt_events: list[dict[str, Any]],
    *, hwnd: int, nonce: int, scale: float,
) -> bool:
    """Require one authored down/up pair and its exact Qt point/button delivery."""
    messages = [event for event in native_events if event['hwnd'] == hwnd
                and event['message'] in ('WM_LBUTTONDOWN', 'WM_LBUTTONUP')]
    translated = [event for event in qt_events if event['hwnd'] == hwnd
                  and event['event'] in ('MouseButtonPress', 'MouseButtonRelease')]
    if len(messages) != 2 or len(translated) != 2:
        return False
    matcher = NativeButtonMatcher()
    for event, action, event_name in zip(
        translated, ('press', 'release'), ('MouseButtonPress', 'MouseButtonRelease'),
        strict=True,
    ):
        point = tuple(round(value * scale) for value in event['position'])
        if len(point) != 2 or event['event'] != event_name:
            return False
        message = matcher.consume(native_events, hwnd, action,
                                  (point[0], point[1]), event['button'])
        if (message is None or message['message_extra_info'] != nonce
                or message['observed_at_ns'] > event['observed_at_ns']):
            return False
    return True


def sentinel_child(configuration: Path) -> int:
    """No injection in child; only show its own receipt-reporting sentinel."""
    config = json.loads(configuration.read_text(encoding='utf-8'))
    token = config['token']
    if (sys.platform != 'win32' or config['parent_pid'] != os.getppid()
            or not isinstance(token, str) or len(token) != 32):
        raise NativeError('Sentinel must be the configured direct child')
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    _Win32()  # Establish physical DPI awareness before Qt creates a window.
    app, native = QApplication([]), NativeWindows()
    trace: NativeTrace | None = None
    matcher = NativeButtonMatcher()

    class ReceiptTarget(Target):
        def report(self, action: str, event: QMouseEvent) -> None:
            point = (round(event.position().x() * self.devicePixelRatioF()),
                     round(event.position().y() * self.devicePixelRatioF()))
            message = matcher.consume(trace.events, int(self.winId()), action, point,
                                      event.button().name or '') if trace else None
            print(json.dumps({'kind': 'input', 'action': action,
                              'pid': os.getpid(), 'hwnd': int(self.winId()),
                              'token': token,
                              'nonce': (message['message_extra_info']
                                        if message else None),
                              'native_message': message,
                              'physical_client_point': list(point),
                              'button': event.button().name,
                              'qt_callback_extra_info':
                                  native.user.GetMessageExtraInfo(),
                              'capture_hwnd': int(native.user.GetCapture() or 0)}),
                  flush=True)

        def mousePressEvent(self, event: QMouseEvent) -> None:
            super().mousePressEvent(event)
            self.report('press', event)

        def mouseReleaseEvent(self, event: QMouseEvent) -> None:
            super().mouseReleaseEvent(event)
            self.report('release', event)

    target = ReceiptTarget(f'Maus owned child sentinel {token}')
    target.setGeometry(*config['geometry'])
    target.show()
    pump(app)
    trace = NativeTrace(native, {int(target.winId()): target.windowTitle()},
                        [native.rectangle(int(target.winId()), client=True)])
    app.installNativeEventFilter(trace)
    script_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    native_screen = asdict(native.rectangle(int(target.winId()), client=True))
    print(json.dumps({'kind': 'ready', 'pid': os.getpid(), 'parent_pid': os.getppid(),
                      'token': token, 'hwnd': int(target.winId()),
                      'title': target.windowTitle(),
                      'script_hash': script_hash, 'screen': native_screen}),
          flush=True)
    closed = threading.Event()

    def commands() -> None:
        sys.stdin.readline()  # Explicit close or parent pipe EOF.
        closed.set()

    threading.Thread(target=commands, daemon=True, name='sentinel-close').start()
    deadline = time.monotonic() + 15
    try:
        while not closed.is_set() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.002)
    finally:
        target.close()
        app.processEvents()
        app.removeNativeEventFilter(trace)
        print(json.dumps({'kind': 'closed', 'pid': os.getpid(), 'token': token,
                          'hidden': not target.isVisible(),
                          'native_messages': trace.events}), flush=True)
    return 0 if closed.is_set() else 1


def pump(app: QApplication, seconds: float = .12) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.002)


def await_delivery(
    process_events: Callable[[], None], ready: Callable[[], bool],
    *, timeout: float = .75,
) -> float:
    """Wait for observed delivery; never retry or resend a native input packet."""
    started = time.monotonic()
    while True:
        process_events()
        elapsed = time.monotonic() - started
        if ready():
            return elapsed * 1000
        if elapsed >= timeout:
            raise NativeError(
                f'Native Qt delivery timed out after {elapsed * 1000:.1f} ms'
            )
        time.sleep(.002)


def summarize(report: dict[str, Any]) -> bool:
    """Every enumerated monitor and matrix sample must pass; empty proof fails."""
    monitors, hits = report.get('monitors', []), report.get('hits', [])
    expected = {(mode, point) for mode in ('record', 'edit') for point in HIT_POINTS}
    return bool(
        report.get('source_stable') and monitors and len(hits) == 14
        and {(row.get('mode'), row.get('point')) for row in hits} == expected
        and len(monitors) == report.get('native_monitor_count')
        and {row.get('native_identifier') for row in monitors}
        == set(report.get('native_monitor_identifiers', ()))
        and all(row.get('aligned') and row.get('projection_matches')
                for row in monitors)
        and all(row.get('matched') for row in hits)
        and report.get('cleanup_passed') is True
        and (not report.get('stimulus_requested') or
             (report.get('stimulus', {}).get('passed') is True
              and report.get('cursor_restored') is True))
        and not report.get('error')
    )


def check(
    *, stimulus: bool = False, foreground: str = 'unchanged', preposition: bool = False,
) -> dict[str, Any]:
    if sys.platform != 'win32':
        raise NativeError('This check requires Windows')
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    hashes = source_hashes()
    backend = WindowsBackend()
    displays = backend.displays()
    instance = QApplication.instance()
    app = instance if isinstance(instance, QApplication) else QApplication([])
    if app.platformName() != 'windows':
        raise NativeError('Native evidence requires the Windows Qt platform plugin')
    native = NativeWindows()
    token = secrets.token_hex(16)
    markers = CallMarkers()
    overlay = DiagnosticOverlay(markers)
    target = Target(f'Maus owned target {token}')
    sentinel = Target(f'Maus owned foreground sentinel {token}')
    child: SentinelProcess | None = None
    native_trace: NativeTrace | None = None
    mouse_trace: PassiveMouseTrace | None = None
    trace: EventTrace | None = None
    overlay.setWindowTitle(f'Maus visual overlay {token}')
    report: dict[str, Any] = {
        'verified_at': datetime.now(UTC).isoformat(), 'pid': os.getpid(),
        'trial_nonce': token, 'source_sha256': hashes, 'monitors': [], 'hits': [],
        'native_monitor_count': len(displays),
        'native_monitor_identifiers': [display.identifier for display in displays],
        'stimulus_requested': stimulus,
        'call_markers': markers.events,
        'stimulus_configuration': {'foreground': foreground,
                                  'preposition': preposition},
        'limitations': ['WindowFromPoint is native hit evidence, not a physical click.',
                        'No performance or assistive-technology claim.'],
    }
    saved_cursor = POINT()
    restore_cursor = False
    try:
        for screen in app.screens():
            qt = screen.geometry()
            display = next((d for d in displays if
                            (d.screen.origin_x, d.screen.origin_y) == (qt.x(), qt.y())),
                           None)
            overlay.set_screen(
                screen, native_screen=display.screen if display else None
            )
            overlay.show()
            pump(app)
            actual = native.rectangle(int(overlay.winId()))
            projections = []
            for grid in (Grid(0, 0), Grid(.25, .75), Grid(1, 1)):
                point = overlay._point(grid)
                ratio = screen.devicePixelRatio()
                observed = (actual.origin_x + round(point.x() * ratio),
                            actual.origin_y + round(point.y() * ratio))
                expected = (normalized_to_pixel(grid.x, grid.y, display.screen)
                            if display else None)
                projections.append(observed == expected)
            report['monitors'].append({
                'qt_name': screen.name(), 'qt_dpr': screen.devicePixelRatio(),
                'qt_geometry': [qt.x(), qt.y(), qt.width(), qt.height()],
                'native_identifier': display.identifier if display else None,
                'native_spec': asdict(display.screen) if display else None,
                'overlay_get_window_rect': asdict(actual),
                'aligned': display is not None and actual == display.screen,
                'projection_matches': all(projections),
            })
        overlay.hide()
        primary = app.primaryScreen()
        if primary is None:
            raise NativeError('No Qt primary screen')
        area = primary.availableGeometry()
        target.setGeometry(area.x() + 100, area.y() + 100, 500, 500)
        target.show()
        markers.mark('target.raise.before', int(target.winId()))
        target.raise_()
        markers.mark('target.raise.after', int(target.winId()))
        pump(app)
        spec = native.rectangle(int(target.winId()), client=True)
        overlay.set_screen(primary, native_screen=spec)
        overlay.setGeometry(target.geometry())
        nodes = (Event('press', 0, Grid(.2, .2), Action('click', 'left', ())),
                 Event('drag', 50, Grid(.4, .2), Action('drag', 'left', ())),
                 Event('release', 100, Grid(.6, .2), Action('release', 'left', ())))
        overlay.set_session(MausDataMap(Header('1.0', '2026-09-14', 100,
                                              (spec.width, spec.height)),
                                       nodes, Metadata((), '', '')))
        overlay.show()
        scale = overlay.devicePixelRatioF()

        def physical(local: QPointF) -> tuple[int, int]:
            return spec.origin_x + round(local.x() * scale), \
                spec.origin_y + round(local.y() * scale)

        for editing in (False, True):
            overlay.set_editing(editing)
            surface = overlay._hit_surface
            if surface is not None:
                surface.setWindowTitle(f'Maus node hit surface {token}')
            pump(app)
            press = overlay._point(nodes[0].grid)
            release = overlay._point(nodes[-1].grid)
            visual = overlay.grab().toImage()
            path_y = round(press.y() * scale)
            path_x = next((x for x in range(round((press.x() + 20) * scale),
                                           round(overlay._point(nodes[1].grid).x()
                                                 * scale) - 20)
                           if visual.pixelColor(x, path_y).alpha() > 5), None)
            if path_x is None:
                raise NativeError('No painted drag-path sample found')
            cases = [('press_center', press, True),
                     ('press_halo', press + QPointF(9, 0), True),
                     ('release_center', release, True),
                     ('grid_dot', QPointF(32, 32), False),
                     ('path', QPointF(path_x / scale, path_y / scale), False),
                     ('empty', QPointF(20, 20), False),
                     ('outside_halo', press + QPointF(20, 0), False)]
            for name, point, node_hit in cases:
                expected = surface if editing and node_hit else target
                assert expected is not None
                hit = native.hit(physical(point))
                matched = (hit['root_hwnd'] == int(expected.winId())
                           and hit['owner_pid'] == os.getpid()
                           and hit['title'] == expected.windowTitle())
                report['hits'].append(dict(hit, mode='edit' if editing else 'record',
                                           point=name,
                                           expected_hwnd=int(expected.winId()),
                                           visual_alpha=visual.pixelColor(
                                               round(point.x() * scale),
                                               round(point.y() * scale)).alpha(),
                                           matched=matched))
        if stimulus:
            if not all(row['matched'] for row in report['hits']):
                raise NativeError('Hit matrix failed; no stimulus permitted')
            if any(backend._api.key_down(key) for key in INPUT_KEYS):
                raise NativeError('Physical mouse/modifier held; no stimulus permitted')
            if not native.user.GetCursorPos(c.byref(saved_cursor)):
                raise NativeError('Cannot preserve original cursor')
            restore_cursor = True
            api = TaggedWindows(secrets.randbits(31) | 1)
            backend._api = api
            surface = overlay._hit_surface
            assert surface is not None
            allowed = {int(target.winId()): target.windowTitle(),
                       int(surface.winId()): surface.windowTitle()}
            regions = [spec]
            trace_windows = dict(allowed)
            trace_windows[int(overlay.winId())] = overlay.windowTitle()
            native_trace = NativeTrace(native, trace_windows, regions)
            app.installNativeEventFilter(native_trace)
            report['native_setup_messages'] = native_trace.events
            mouse_trace = PassiveMouseTrace(api, regions, api.nonce)
            report['mouse_provenance'] = dict(samples=mouse_trace.samples,
                                             counts=mouse_trace.counts)
            mouse_trace.start()
            markers.mark('mouse_hook.installed')
            if foreground == 'child':
                child = SentinelProcess(app, token,
                                        [area.x() + 650, area.y() + 100, 240, 180])
                ready = child.ready
                child_hwnd, child_pid = ready['hwnd'], child.process.pid
                child_windows = {child_hwnd: ready['title']}
                child_spec = native.rectangle(child_hwnd, client=True)
                if asdict(child_spec) != ready['screen']:
                    raise NativeError('Child native rectangle changed before setup')
                regions.append(child_spec)
                trace_windows[child_hwnd] = ready['title']
                guard_point = (child_spec.origin_x + child_spec.width // 2,
                               child_spec.origin_y + child_spec.height // 2)
                report['foreground_setup'] = {
                    'method': 'one guarded direct-child empty-window setup click',
                    'child_ready': ready, 'child_messages': child.messages,
                    'guards': [], 'setup_packets': api.packet_log,
                }
                setup = report['foreground_setup']
                for index, kind in enumerate(('click', 'release'), start=1):
                    if child.process.poll() is not None:
                        raise NativeError('Owned child exited before setup dispatch')
                    setup['guards'].append(native.guard(guard_point, child_windows,
                                                        pid=child_pid))
                    backend.dispatch(Event(
                        f'child-foreground-{kind}', 0,
                        Grid(*pixel_to_normalized(*guard_point, child_spec)),
                        Action(kind, 'left', ())), child_spec)
                    await_delivery(
                        app.processEvents,
                        lambda count=index: len(child.input_receipts()) >= count,
                    )
                    receipt = child.input_receipts()[index - 1]
                    expected_action = 'press' if kind == 'click' else 'release'
                    validate_child_input(
                        receipt, action=expected_action, nonce=api.nonce,
                        pid=child_pid, hwnd=child_hwnd, token=token,
                    )
                setup['setup_packets'] = list(api.packet_log)
                setup['setup_events'] = list(child.input_receipts())
                if int(native.user.GetForegroundWindow() or 0) != child_hwnd:
                    raise NativeError('Owned child did not obtain actual foreground')
                markers.mark('child_setup.surface.raise.before', int(surface.winId()))
                surface.raise_()
                markers.mark('child_setup.surface.raise.after', int(surface.winId()))
                pump(app)
                if int(native.user.GetForegroundWindow() or 0) != child_hwnd:
                    raise NativeError('Node surface raise stole child foreground')
            elif foreground != 'unchanged':
                if foreground == 'sentinel':
                    sentinel.setGeometry(area.x() + 650, area.y() + 100, 240, 180)
                    sentinel.show()
                    foreground_window = sentinel
                    regions.append(native.rectangle(int(sentinel.winId()), client=True))
                    trace_windows[int(sentinel.winId())] = sentinel.windowTitle()
                else:
                    foreground_window = target
                foreground_window.activateWindow()
                pump(app)
                foreground_spec = native.rectangle(int(foreground_window.winId()),
                                                   client=True)
                guard_point = (foreground_spec.origin_x + foreground_spec.width // 2,
                               foreground_spec.origin_y + foreground_spec.height // 2)
                foreground_guard = native.guard(guard_point, {
                    int(foreground_window.winId()): foreground_window.windowTitle()
                })
                report['foreground_setup'] = {
                    'guard': foreground_guard,
                    'native_request_accepted': bool(native.user.SetForegroundWindow(
                        int(foreground_window.winId()))),
                    'setup_packets': [], 'setup_events': [],
                }
                pump(app)
                if int(native.user.GetForegroundWindow() or 0) != int(
                    foreground_window.winId()
                ):
                    setup = report['foreground_setup']
                    setup['method'] = 'one guarded empty-window setup click'
                    packet_start = len(api.packet_log)
                    event_start = len(foreground_window.received)
                    setup['setup_packets'] = api.packet_log
                    setup['setup_events'] = foreground_window.received
                    for setup_index, kind in enumerate(('click', 'release'), start=1):
                        native.guard(guard_point, {
                            int(foreground_window.winId()):
                            foreground_window.windowTitle()
                        })
                        backend.dispatch(Event(
                            f'foreground-{kind}', 0,
                            Grid(*pixel_to_normalized(*guard_point, foreground_spec)),
                            Action(kind, 'left', ())), foreground_spec)
                        await_delivery(app.processEvents,
                                       lambda count=setup_index:
                                       len(foreground_window.received)
                                       >= event_start + count)
                    setup['setup_packets'] = api.packet_log[packet_start:]
                    setup['setup_events'] = foreground_window.received[event_start:]
                if int(native.user.GetForegroundWindow() or 0) != int(
                    foreground_window.winId()
                ):
                    raise NativeError('Requested owned foreground state not obtained')
                # Target activation can reorder topmost windows. Restore the
                # node surface above its owned underlay without activating it.
                markers.mark('owned_setup.surface.raise.before', int(surface.winId()))
                surface.raise_()
                markers.mark('owned_setup.surface.raise.after', int(surface.winId()))
                pump(app)
            target_button_baseline = len(target.received)
            selections, moves = [], []
            trace = EventTrace(native, regions)
            for widget in (surface, overlay, target, sentinel):
                widget.installEventFilter(trace)
            trial: dict[str, Any] = {
                'native_packet_nonce': api.nonce, 'packets': api.packet_log,
                'qt_events': trace.events, 'guards': [], 'phases': [],
                'native_messages': native_trace.events,
                'delivery_waits': [],
                'selection': [], 'moves': [],
                'underlying_target_button_events': [], 'passed': False,
            }
            report['stimulus'] = trial
            overlay.selectionChanged.connect(selections.append)
            overlay.nodeMoved.connect(lambda key, grid: moves.append((key, grid)))

            def observe(phase: str) -> None:
                markers.mark(phase)
                grabber = QWidget.mouseGrabber()
                focus = app.focusWidget()
                trial['selection'] = [sorted(ids) for ids in selections]
                trial['moves'] = [(key, asdict(grid)) for key, grid in moves]
                trial['underlying_target_button_events'] = (
                    target.received[target_button_baseline:]
                )
                trial['phases'].append({
                    'phase': phase, 'capture_hwnd': int(native.user.GetCapture() or 0),
                    'expected_capture_hwnd': int(surface.winId()),
                    'qt_grabber_hwnd': int(grabber.winId()) if grabber else None,
                    'qt_focus_hwnd': int(focus.winId()) if focus else None,
                    'foreground_hwnd': int(native.user.GetForegroundWindow() or 0),
                    'active_hwnd': int(native.user.GetActiveWindow() or 0),
                    'left_down': backend._api.key_down(1),
                    'owned_buttons': sorted(backend._owned_buttons),
                    'overlay_drag_id': overlay._drag_id,
                    'window_state': native.snapshot(trace_windows),
                })

            start = overlay._point(nodes[-1].grid)
            destination = start + QPointF(40, 40)
            guards = trial['guards']
            if foreground != 'unchanged' or preposition:
                # Controlled initial hover over our underlay, not an unrelated
                # application. Each mode gets exactly one subsequent press.
                setup_points = [('initial_hover', QPointF(80, 350))]
                if preposition:
                    setup_points.append(('node_hover', start))
                for phase, point in setup_points:
                    coordinates = physical(point)
                    guards.append(native.guard(coordinates, allowed))
                    previous_count = len(native_trace.events)
                    grid = Grid(*pixel_to_normalized(*coordinates, spec))
                    backend.dispatch(Event(phase, 0,
                                           grid,
                                           Action('move', 'left', ())), spec)

                    def hover_received(
                        coordinates: tuple[int, int] = coordinates,
                        previous_count: int = previous_count,
                    ) -> bool:
                        cursor = POINT()
                        return bool(native.user.GetCursorPos(c.byref(cursor))
                                    and (cursor.x, cursor.y) == coordinates
                                    and any(event['message'] == 'WM_MOUSEMOVE' for event
                                            in native_trace.events[previous_count:]))

                    elapsed = await_delivery(app.processEvents, hover_received)
                    trial['delivery_waits'].append(
                        {'phase': phase, 'elapsed_ms': elapsed, 'completed': True}
                    )
                    observe(f'after_{phase}')
            for index, (kind, point) in enumerate((('click', start),
                                                 ('drag', destination),
                                                 ('release', destination))):
                coordinates = physical(point)
                guards.append(native.guard(coordinates, allowed))
                observe(f'before_{kind}')
                if kind != 'click':
                    capture = int(native.user.GetCapture() or 0)
                    if capture != int(surface.winId()):
                        raise NativeError('Owned node mouse capture was lost')
                if backend.stop_requested():
                    raise NativeError('Escape aborted overlay stimulus')
                backend.dispatch(Event(str(index), index,
                                       Grid(*pixel_to_normalized(*coordinates, spec)),
                                       Action(kind, 'left', ())), spec)
                expected_grid = Grid(*pixel_to_normalized(*coordinates, spec))

                def delivered(kind: str = kind, expected: Grid = expected_grid) -> bool:
                    if kind == 'click':
                        return (overlay._drag_id == 'release'
                                and int(native.user.GetCapture() or 0)
                                == int(surface.winId()) and backend._api.key_down(1))
                    if kind == 'drag':
                        return overlay._drag_point == expected
                    return bool(moves) and not backend._api.key_down(1)

                wait = {'phase': kind, 'started_at_ns': time.perf_counter_ns(),
                        'completed': False, 'timeout_ms': 750}
                trial['delivery_waits'].append(wait)
                try:
                    wait['elapsed_ms'] = await_delivery(app.processEvents, delivered)
                    wait['completed'] = True
                finally:
                    wait['finished_at_ns'] = time.perf_counter_ns()
                    wait['observed_elapsed_ms'] = (
                        wait['finished_at_ns'] - wait['started_at_ns']) / 1e6
                    observe(f'after_{kind}')
            backend.release_all()
            released = not backend._api.key_down(1)
            moved = (len(moves) == 1 and moves[0][0] == 'release'
                     and normalized_to_pixel(moves[0][1].x, moves[0][1].y, spec)
                     == physical(destination))
            provenance = node_button_provenance(
                native_trace.events, trace.events, hwnd=int(surface.winId()),
                nonce=api.nonce, scale=surface.devicePixelRatioF(),
            )
            trial.update({
                'native_packet_nonce': api.nonce, 'packets_sent': api.packets,
                'guards': guards, 'selection': [sorted(ids) for ids in selections],
                'moves': [(key, asdict(grid)) for key, grid in moves],
                'roundtrip_matches': moved, 'owned_button_released': released,
                'native_qt_button_provenance': provenance,
                'underlying_target_button_events':
                    target.received[target_button_baseline:],
                'passed': moved and released and provenance
                and selections == [frozenset({'release'})]
                and len(target.received) == target_button_baseline,
            })
    except Exception as error:
        report['error'] = f'{type(error).__name__}: {error}'
    finally:
        try:
            backend.release_all()
        except Exception as error:
            report['error'] = f'Input cleanup failed: {type(error).__name__}: {error}'
        finally:
            if mouse_trace is not None:
                try:
                    mouse_trace.close()
                    markers.mark('mouse_hook.removed')
                except Exception as error:
                    report['error'] = f'Mouse hook cleanup failed: {error}'
        try:
            if restore_cursor:
                restore_succeeded = bool(native.user.SetCursorPos(
                    saved_cursor.x, saved_cursor.y))
                restored = POINT()
                read_succeeded = bool(native.user.GetCursorPos(c.byref(restored)))
                report['cursor_restored'] = (
                    restore_succeeded and read_succeeded
                    and (restored.x, restored.y) == (saved_cursor.x, saved_cursor.y)
                )
                report['cursor_before'] = [saved_cursor.x, saved_cursor.y]
                report['cursor_after'] = [restored.x, restored.y]
                if not report['cursor_restored']:
                    report['error'] = 'Original cursor could not be restored'
        except Exception as error:
            report['error'] = f'Cleanup failed: {type(error).__name__}: {error}'
        finally:
            overlay.close()
            target.close()
            sentinel.close()
            if child is not None:
                report['child_cleanup'] = child.close()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            if native_trace is not None:
                app.removeNativeEventFilter(native_trace)
            report['cleanup'] = {
                'hit_surface_released': overlay._hit_surface is None,
                'windows_hidden': (not overlay.isVisible() and not target.isVisible()
                                   and not sentinel.isVisible()),
                'owned_buttons': sorted(backend._owned_buttons),
                'owned_modifiers': sorted(backend._owned_modifiers),
                'input_keys_released': (not restore_cursor or
                                       not any(backend._api.key_down(key)
                                               for key in INPUT_KEYS)),
                'child_closed': child is None or report['child_cleanup']['passed'],
                'passive_mouse_hook_removed': (
                    mouse_trace is None or mouse_trace.removed),
            }
            cleanup = report['cleanup']
            report['cleanup_passed'] = (
                cleanup['hit_surface_released'] and cleanup['windows_hidden']
                and not cleanup['owned_buttons'] and not cleanup['owned_modifiers']
                and cleanup['input_keys_released']
                and cleanup['child_closed']
                and cleanup['passive_mouse_hook_removed']
            )
    report['call_marker_count'] = markers.count
    if native_trace is not None:
        report['native_trace_counts'] = native_trace.counts
        report['native_trace_errors'] = native_trace.errors
        report['native_trace_outside_count'] = native_trace.outside_count
    if trace is not None:
        report['qt_trace_outside_count'] = trace.outside_count
        report['qt_trace_dropped'] = trace.dropped
        report['qt_trace_errors'] = trace.errors
    if ((mouse_trace is not None and mouse_trace.counts['errors'])
            or (native_trace is not None and native_trace.errors)
            or (trace is not None and trace.errors)):
        report['error'] = 'Causal trace observation failed; see trace error counts'
    report['source_sha256_after'] = source_hashes()
    report['source_stable'] = hashes == report['source_sha256_after']
    ratios = {row['qt_dpr'] for row in report['monitors']}
    report['hardware_coverage'] = {
        'monitor_count': len(report['monitors']), 'mixed_dpi': len(ratios) > 1,
        'negative_origin': any(d.screen.origin_x < 0 or d.screen.origin_y < 0
                               for d in displays),
    }
    if not report['hardware_coverage']['mixed_dpi']:
        report['limitations'].append('Actual mixed-DPI hardware was not available.')
    if not report['hardware_coverage']['negative_origin']:
        report['limitations'].append(
            'Actual negative-origin hardware was not available.'
        )
    report['acceptance_passed'] = summarize(report)
    return report


def write_evidence(output: Path, report: dict[str, Any]) -> None:
    """Keep completed cycles durable if a later native trial is interrupted."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=output.parent,
            prefix=f'.{output.name}.', suffix='.tmp', delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(report, indent=2) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def activation_sequence(
    trial: Callable[[bool], dict[str, Any]],
    persist: Callable[[dict[str, Any]], None],
    hashes: Callable[[], dict[str, str]],
) -> dict[str, Any]:
    """Ten alternating cycles; stop at the first failure, never retry input."""
    initial = hashes()
    report: dict[str, Any] = {
        'kind': 'owned-child repeated activation', 'requested_cycles': 10,
        'completed_cycles': 0, 'cycles': [], 'acceptance_passed': False,
        'source_sha256': initial, 'source_stable': True,
        'started_at': datetime.now(UTC).isoformat(),
        'limitations': ['Repeatability evidence does not explain earlier failures.'],
    }
    for index in range(10):
        report['in_progress_cycle'] = index + 1
        persist(report)
        try:
            result = trial(bool(index % 2))
        except Exception as error:
            result = {'acceptance_passed': False, 'source_stable': False,
                      'error': f'{type(error).__name__}: {error}'}
        result = dict(result, cycle=index + 1, preposition=bool(index % 2))
        report['cycles'].append(result)
        report['completed_cycles'] = index + 1
        report['in_progress_cycle'] = None
        report['source_sha256_after'] = hashes()
        report['source_stable'] = (report['source_stable']
                                   and result.get('source_stable') is True
                                   and initial == report['source_sha256_after'])
        if not result.get('acceptance_passed') or not report['source_stable']:
            report['failure_cycle'] = index + 1
            report['finished_at'] = datetime.now(UTC).isoformat()
            persist(report)
            return report
        persist(report)
    report['acceptance_passed'] = True
    report['finished_at'] = datetime.now(UTC).isoformat()
    persist(report)
    return report


def repeat_activation(output: Path) -> dict[str, Any]:
    if sys.platform != 'win32':
        raise NativeError('Repeated native activation requires Windows')
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    _Win32()
    instance = QApplication.instance()
    app = instance if isinstance(instance, QApplication) else QApplication([])
    if app.platformName() != 'windows':
        raise NativeError('Native evidence requires the Windows Qt platform plugin')
    # Keep one parent application alive while each cycle destroys and recreates
    # the overlay/hit surface and starts/reaps its directly owned sentinel.
    return activation_sequence(
        lambda preposition: check(stimulus=True, foreground='child',
                                  preposition=preposition),
        lambda report: write_evidence(output, report), source_hashes,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        default=Path('.PACER/evidence/windows-overlay.json'))
    parser.add_argument('--stimulus', action='store_true',
                        help='Opt in to one tagged, owned-window native node drag')
    parser.add_argument('--foreground',
                        choices=('unchanged', 'target', 'sentinel', 'child'),
                        default='unchanged', help='Owned activation diagnostic state')
    parser.add_argument('--preposition', action='store_true',
                        help='Observe a separate node hover before the single press')
    parser.add_argument('--sentinel-child', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--repeat-activation', action='store_true',
                        help='Ten alternating child cycles; stop on first failure')
    args = parser.parse_args()
    if args.sentinel_child is not None:
        return sentinel_child(args.sentinel_child)
    if args.repeat_activation:
        if not args.stimulus or args.preposition or args.foreground != 'unchanged':
            parser.error('Repeat mode needs --stimulus and controls the alternation')
        try:
            report = repeat_activation(args.output)
        except Exception as error:
            report = {'acceptance_passed': False, 'completed_cycles': 0,
                      'error': f'{type(error).__name__}: {error}',
                      'source_sha256': source_hashes()}
            # A persistence error may have left earlier cycles durable. Preserve
            # that file instead of overwriting it with an initialization error.
            if not args.output.exists():
                write_evidence(args.output, report)
        print(json.dumps({key: report.get(key) for key in (
            'acceptance_passed', 'completed_cycles', 'failure_cycle', 'source_stable'
        )}, indent=2))
        return 0 if report['acceptance_passed'] else 1
    if (args.preposition or args.foreground != 'unchanged') and not args.stimulus:
        parser.error('Activation diagnostics require explicit --stimulus')
    try:
        options: dict[str, Any] = {'stimulus': args.stimulus}
        if args.foreground != 'unchanged' or args.preposition:
            options.update(foreground=args.foreground, preposition=args.preposition)
        report = check(**options)
    except Exception as error:
        report = {'acceptance_passed': False,
                  'error': f'{type(error).__name__}: {error}',
                  'source_sha256': source_hashes(),
                  'verified_at': datetime.now(UTC).isoformat()}
    write_evidence(args.output, report)
    print(json.dumps(report, indent=2))
    return 0 if report['acceptance_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
