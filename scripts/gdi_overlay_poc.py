"""Opt-in Win32 GDI layered overlay feasibility; no production/input changes.

The full-screen window paints directly through its WM_PAINT HDC, using a color
key and one uniform alpha. This intentionally does not claim equivalence to
per-pixel antialiasing, independent opacity, or fading ripple semantics.
References:
https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-setlayeredwindowattributes
https://learn.microsoft.com/windows/win32/winmsg/window-features#layered-windows
https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-beginpaint
"""

from __future__ import annotations

import argparse
import ctypes as c
import hashlib
import json
import os
import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def check() -> dict[str, Any]:
    if sys.platform != 'win32':
        raise RuntimeError('Native Windows required')
    from PySide6 import __version__
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPaintEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from maus.platforms.windows import POINT, RECT, WindowsBackend

    if __package__:
        from .benchmark_capture import memory
    else:
        from benchmark_capture import memory

    root = Path(__file__).resolve().parents[1]
    paths = [Path(__file__).resolve(), root / 'pyproject.toml', root / 'uv.lock']

    def hashes() -> dict[str, str]:
        return {
            path.relative_to(root).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in paths
        }

    source_before = hashes()
    displays = WindowsBackend().displays()
    display = next(item for item in displays if item.primary)
    screen = display.screen
    before_app = memory()
    app = QApplication([])
    if app.platformName() != 'windows':
        raise RuntimeError('Use QT_QPA_PLATFORM=windows')
    qt_screen = app.primaryScreen()
    assert qt_screen is not None
    area = qt_screen.geometry()

    class Underlay(QWidget):
        def paintEvent(self, event: QPaintEvent) -> None:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(32, 64, 96))
            painter.end()

    underlay = Underlay(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
    underlay.setWindowTitle('StrawberryMaus owned GDI reference canvas')
    underlay.setGeometry(area.x() + 120, area.y() + 120, 360, 200)
    user = c.WinDLL('user32', use_last_error=True)
    gdi = c.WinDLL('gdi32', use_last_error=True)
    kernel = c.WinDLL('kernel32', use_last_error=True)
    window_proc_type = c.WINFUNCTYPE(
        c.c_ssize_t, c.c_void_p, c.c_uint, c.c_size_t, c.c_ssize_t
    )

    class WindowClass(c.Structure):
        _fields_ = [
            ('size', c.c_uint),
            ('style', c.c_uint),
            ('proc', window_proc_type),
            ('class_extra', c.c_int),
            ('window_extra', c.c_int),
            ('instance', c.c_void_p),
            ('icon', c.c_void_p),
            ('cursor', c.c_void_p),
            ('background', c.c_void_p),
            ('menu_name', c.c_wchar_p),
            ('class_name', c.c_wchar_p),
            ('small_icon', c.c_void_p),
        ]

    class Paint(c.Structure):
        _fields_ = [
            ('dc', c.c_void_p),
            ('erase', c.c_int),
            ('rect', RECT),
            ('restore', c.c_int),
            ('update', c.c_int),
            ('reserved', c.c_ubyte * 32),
        ]

    for dll, name, args, result in (
        (kernel, 'GetModuleHandleW', [c.c_wchar_p], c.c_void_p),
        (user, 'RegisterClassExW', [c.POINTER(WindowClass)], c.c_ushort),
        (user, 'UnregisterClassW', [c.c_wchar_p, c.c_void_p], c.c_int),
        (
            user,
            'CreateWindowExW',
            [
                c.c_ulong,
                c.c_wchar_p,
                c.c_wchar_p,
                c.c_ulong,
                c.c_int,
                c.c_int,
                c.c_int,
                c.c_int,
                c.c_void_p,
                c.c_void_p,
                c.c_void_p,
                c.c_void_p,
            ],
            c.c_void_p,
        ),
        (
            user,
            'DefWindowProcW',
            [c.c_void_p, c.c_uint, c.c_size_t, c.c_ssize_t],
            c.c_ssize_t,
        ),
        (
            user,
            'SetLayeredWindowAttributes',
            [c.c_void_p, c.c_ulong, c.c_ubyte, c.c_ulong],
            c.c_int,
        ),
        (user, 'ShowWindow', [c.c_void_p, c.c_int], c.c_int),
        (user, 'DestroyWindow', [c.c_void_p], c.c_int),
        (user, 'IsWindow', [c.c_void_p], c.c_int),
        (user, 'InvalidateRect', [c.c_void_p, c.POINTER(RECT), c.c_int], c.c_int),
        (user, 'UpdateWindow', [c.c_void_p], c.c_int),
        (user, 'BeginPaint', [c.c_void_p, c.POINTER(Paint)], c.c_void_p),
        (user, 'EndPaint', [c.c_void_p, c.POINTER(Paint)], c.c_int),
        (user, 'FillRect', [c.c_void_p, c.POINTER(RECT), c.c_void_p], c.c_int),
        (user, 'WindowFromPoint', [POINT], c.c_void_p),
        (user, 'GetAncestor', [c.c_void_p, c.c_uint], c.c_void_p),
        (
            user,
            'GetWindowThreadProcessId',
            [c.c_void_p, c.POINTER(c.c_ulong)],
            c.c_ulong,
        ),
        (user, 'GetWindowRect', [c.c_void_p, c.POINTER(RECT)], c.c_int),
        (user, 'GetDC', [c.c_void_p], c.c_void_p),
        (user, 'ReleaseDC', [c.c_void_p, c.c_void_p], c.c_int),
        (gdi, 'CreateSolidBrush', [c.c_ulong], c.c_void_p),
        (gdi, 'CreatePen', [c.c_int, c.c_int, c.c_ulong], c.c_void_p),
        (gdi, 'SelectObject', [c.c_void_p, c.c_void_p], c.c_void_p),
        (gdi, 'DeleteObject', [c.c_void_p], c.c_int),
        (gdi, 'MoveToEx', [c.c_void_p, c.c_int, c.c_int, c.POINTER(POINT)], c.c_int),
        (gdi, 'LineTo', [c.c_void_p, c.c_int, c.c_int], c.c_int),
        (gdi, 'Polyline', [c.c_void_p, c.POINTER(POINT), c.c_int], c.c_int),
        (gdi, 'Ellipse', [c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_int], c.c_int),
        (gdi, 'GetPixel', [c.c_void_p, c.c_int, c.c_int], c.c_ulong),
    ):
        function = getattr(dll, name)
        function.argtypes, function.restype = args, result

    def require(value: int | None, operation: str) -> int:
        if not value:
            raise OSError(f'{operation}: {c.WinError(c.get_last_error())}')
        return value

    instance = require(kernel.GetModuleHandleW(None), 'GetModuleHandleW')
    class_name = 'StrawberryMausGdiPoc' + secrets.token_hex(8)
    hwnd: int | None = None
    registered = False
    objects: list[int] = []
    errors: list[str] = []
    paints = 0
    own_dc_samples: dict[str, int] = {}
    key_color = 0x00030201
    report: dict[str, Any] = {}

    def paint_window(target: int) -> None:
        nonlocal paints
        state = Paint()
        dc = require(user.BeginPaint(target, c.byref(state)), 'BeginPaint')
        old_pen, old_brush = None, None
        try:
            require(user.FillRect(dc, c.byref(state.rect), objects[0]), 'FillRect')
            old_pen = gdi.SelectObject(dc, objects[1])
            for x in range(0, screen.width, 32):
                require(gdi.MoveToEx(dc, x, 0, None), 'MoveToEx')
                require(gdi.LineTo(dc, x, screen.height), 'LineTo')
            for y in range(0, screen.height, 32):
                require(gdi.MoveToEx(dc, 0, y, None), 'MoveToEx')
                require(gdi.LineTo(dc, screen.width, y), 'LineTo')
            gdi.SelectObject(dc, objects[2])
            old_brush = gdi.SelectObject(dc, objects[3])
            path = (POINT * 4)(
                POINT(170, 230), POINT(200, 180), POINT(270, 250), POINT(360, 220)
            )
            require(gdi.Polyline(dc, path, len(path)), 'Polyline')
            require(gdi.Ellipse(dc, 346, 206, 374, 234), 'Ellipse')
            paints += 1
        finally:
            if old_pen:
                gdi.SelectObject(dc, old_pen)
            if old_brush:
                gdi.SelectObject(dc, old_brush)
            require(user.EndPaint(target, c.byref(state)), 'EndPaint')

    def window_proc(target: int, message: int, wparam: int, lparam: int) -> int:
        try:
            if message == 0x14:  # WM_ERASEBKGND: WM_PAINT covers the invalid region.
                return 1
            if message == 0x0F:
                paint_window(target)
                return 0
            if message == 0x84:  # WM_NCHITTEST; layered TRANSPARENT also passes input.
                return -1
        except Exception as error:
            errors.append(str(error))
        return user.DefWindowProcW(target, message, wparam, lparam)

    callback = window_proc_type(window_proc)
    descriptor = WindowClass()
    descriptor.size = c.sizeof(WindowClass)
    descriptor.proc = callback
    descriptor.instance = instance
    descriptor.class_name = class_name
    try:
        underlay.show()
        underlay.raise_()
        app.processEvents()
        before_overlay = memory()
        for factory, arguments in (
            (gdi.CreateSolidBrush, (key_color,)),
            (gdi.CreatePen, (0, 1, 0x00A09A96)),
            (gdi.CreatePen, (0, 2, 0x0050DC28)),
            (gdi.CreateSolidBrush, (0x0050DC28,)),
        ):
            objects.append(require(factory(*arguments), 'Create GDI object'))
        require(user.RegisterClassExW(c.byref(descriptor)), 'RegisterClassExW')
        registered = True
        hwnd = require(
            user.CreateWindowExW(
                0x00080000 | 0x20 | 0x08000000 | 0x80 | 0x08,
                class_name,
                'StrawberryMaus GDI feasibility overlay',
                0x80000000,
                screen.origin_x,
                screen.origin_y,
                screen.width,
                screen.height,
                None,
                None,
                instance,
                None,
            ),
            'CreateWindowExW',
        )
        require(
            user.SetLayeredWindowAttributes(hwnd, key_color, 192, 3),
            'SetLayeredWindowAttributes',
        )
        user.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE; no focus/input operations.
        started, cpu_started = time.perf_counter(), time.process_time()
        for _ in range(30):
            require(user.InvalidateRect(hwnd, None, 0), 'InvalidateRect')
            require(user.UpdateWindow(hwnd), 'UpdateWindow')
            app.processEvents()
            time.sleep(0.01)
        after_paint = memory()
        if errors or paints < 30:
            raise RuntimeError('Paint failure: ' + '; '.join(errors))
        rect = RECT()
        require(user.GetWindowRect(hwnd, c.byref(rect)), 'GetWindowRect')
        samples = {'blank': (153, 153), 'grid': (160, 153), 'node': (360, 220)}
        hit_tests: dict[str, Any] = {}
        for name, (x, y) in samples.items():
            point = (screen.origin_x + x, screen.origin_y + y)
            hit = user.GetAncestor(user.WindowFromPoint(POINT(*point)), 2)
            owner = c.c_ulong()
            user.GetWindowThreadProcessId(hit, c.byref(owner))
            hit_tests[name] = {
                'point': point,
                'hit_underlay': hit == int(underlay.winId()),
                'owned_pid': owner.value == os.getpid(),
            }
        dc = require(user.GetDC(hwnd), 'GetDC owned overlay')
        try:
            for name, (x, y) in samples.items():
                own_dc_samples[name] = gdi.GetPixel(dc, x, y)
        finally:
            user.ReleaseDC(hwnd, dc)
        report = {
            'verified_at': datetime.now(UTC).isoformat(),
            'qt_version': __version__,
            'renderer': 'Win32 GDI WM_PAINT layered color-key +global alpha192',
            'abi_sizes': {
                'pointer': c.sizeof(c.c_void_p),
                'WNDCLASSEXW': c.sizeof(WindowClass),
                'PAINTSTRUCT': c.sizeof(Paint),
            },
            'geometry': [
                rect.left,
                rect.top,
                rect.right - rect.left,
                rect.bottom - rect.top,
            ],
            'memory': {
                'before_app': before_app,
                'before_overlay': before_overlay,
                'after_30_paints_before_diagnostics': after_paint,
                'after_diagnostics': memory(),
            },
            'paint_count': paints,
            'elapsed_seconds': time.perf_counter() - started,
            'process_cpu_seconds': time.process_time() - cpu_started,
            'hit_tests': hit_tests,
            'own_window_dc_colorrefs': own_dc_samples,
            'gates': {
                'hit_pass': all(
                    v['hit_underlay'] and v['owned_pid'] for v in hit_tests.values()
                ),
                'geometry_exact': (rect.left, rect.top, rect.right, rect.bottom)
                == (
                    screen.origin_x,
                    screen.origin_y,
                    screen.origin_x + screen.width,
                    screen.origin_y + screen.height,
                ),
            },
            'source_sha256': source_before,
            'source_stable': source_before == hashes(),
            'limitations': [
                'POC only; uniform alpha and color key do not preserve per-pixel AA, '
                'independent fading ripples, or production rendering semantics',
                'No composited screen reads or visual transparency acceptance',
                'Process working set/peak are unadjusted; '
                'DWM/GPU allocation not measured',
                'No input injection, desktop enumeration or production changes',
                '30 forced paints are not rate/latency/CPU acceptance',
            ],
        }
    finally:
        if hwnd is not None:
            if not user.DestroyWindow(hwnd):
                errors.append('DestroyWindow failed')
            report['window_destroyed'] = not bool(user.IsWindow(hwnd))
        if registered and not user.UnregisterClassW(class_name, instance):
            errors.append('UnregisterClassW failed')
        for handle in objects:
            if not gdi.DeleteObject(handle):
                errors.append('DeleteObject failed')
        underlay.close()
        app.processEvents()
    report['cleanup_errors'] = errors
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--output', type=Path, default=Path('.PACER/evidence/gdi-overlay-poc.json')
    )
    args = parser.parse_args()
    try:
        result = check()
    except Exception as error:
        result = {'error': str(error)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
    return 1 if 'error' in result else 0


if __name__ == '__main__':
    raise SystemExit(main())
