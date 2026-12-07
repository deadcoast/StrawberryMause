"""Opt-in Windows DComp/D2D feasibility; owned windows, no input injection.

Build sibling build_dcomp.ps1 first. Native slot required before running this
probe. GPU source samples prove target bytes, not final compositor visibility.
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


def check(dll_path: Path, preview: Path) -> dict[str, Any]:
    if sys.platform != 'win32':
        raise RuntimeError('Windows only')
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / 'scripts'))
    from benchmark_capture import memory
    from PySide6 import __version__
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from maus.platforms.windows import POINT, RECT, WindowsBackend

    files = [
        Path(__file__).resolve(),
        Path(__file__).with_name('dcomp_overlay.cpp'),
        Path(__file__).with_name('build_dcomp.ps1'),
        dll_path.resolve(),
        dll_path.with_name('build.json').resolve(),
        root / 'scripts/benchmark_capture.py',
        root / 'pyproject.toml',
        root / 'uv.lock',
    ]
    files += list((root / 'src/maus').rglob('*.py'))
    files += list((root / 'src/maus').rglob('*.json'))

    def hashes() -> dict[str, str]:
        result = {}
        for path in files:
            with path.open('rb') as stream:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, 'sha256'
                ).hexdigest()
        return result

    before_hash = memory()
    source_before = hashes()
    after_hash = memory()
    display = next(d for d in WindowsBackend().displays() if d.primary)
    screen = display.screen
    app = QApplication([])
    if app.platformName() != 'windows':
        raise RuntimeError('Requires QT_QPA_PLATFORM=windows')
    qt_screen = app.primaryScreen()
    assert qt_screen is not None
    area = qt_screen.geometry()

    class Underlay(QWidget):
        def paintEvent(self, event: QPaintEvent) -> None:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(32, 64, 96))
            painter.end()

    nonce = 'StrawberryMaus DComp POC ' + secrets.token_hex(12)
    underlay = Underlay(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
    underlay.setWindowTitle(nonce + ' underlay')
    underlay.setGeometry(area.x() + 120, area.y() + 120, 360, 240)
    user = c.WinDLL('user32', use_last_error=True)
    user.WindowFromPoint.argtypes = [POINT]
    user.WindowFromPoint.restype = c.c_void_p
    user.GetAncestor.argtypes = [c.c_void_p, c.c_uint]
    user.GetAncestor.restype = c.c_void_p
    user.GetWindowThreadProcessId.argtypes = [c.c_void_p, c.POINTER(c.c_ulong)]
    user.GetWindowThreadProcessId.restype = c.c_ulong
    user.GetWindowRect.argtypes = [c.c_void_p, c.POINTER(RECT)]
    user.GetWindowRect.restype = c.c_int
    user.GetWindowTextW.argtypes = [c.c_void_p, c.c_wchar_p, c.c_int]
    user.GetWindowTextW.restype = c.c_int
    user.IsWindow.argtypes = [c.c_void_p]
    user.IsWindow.restype = c.c_int
    dll: Any = None
    handle = c.c_void_p()
    hwnd = 0
    report: dict[str, Any] = {
        'verified_at': datetime.now(UTC).isoformat(),
        'qt_version': __version__,
        'process_id': os.getpid(),
        'nonce': nonce,
        'source_sha256': source_before,
        'memory': {'before_source_hash': before_hash, 'after_source_hash': after_hash},
        'limitations': [
            'POC only; no production renderer change or CPU/rate acceptance',
            'GPU texture bytes are lower-bound logical allocations; '
            'driver/DWM resident allocation and total system memory unmeasured',
            'Same-process WindowFromPoint ownership check; '
            'no injected/cross-process input acceptance',
            'Target texture samples and preview exclude compositor; '
            'visual desktop transparency unverified',
        ],
    }
    try:
        underlay.show()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.01)
        report['memory']['qt_underlay_before_dll'] = memory()
        dll = c.CDLL(str(dll_path.resolve()))
        dll.dc_error.restype = c.c_char_p
        dll.dc_create.argtypes = [
            c.c_int,
            c.c_int,
            c.c_int,
            c.c_int,
            c.c_wchar_p,
            c.POINTER(c.c_void_p),
        ]
        dll.dc_create.restype = c.c_long
        dll.dc_window.argtypes = [c.c_void_p]
        dll.dc_window.restype = c.c_void_p
        dll.dc_adapter.argtypes = [c.c_void_p]
        dll.dc_adapter.restype = c.c_wchar_p
        dll.dc_draw.argtypes = [c.c_void_p, c.c_float, c.c_int]
        dll.dc_draw.restype = c.c_long
        dll.dc_sample.argtypes = [
            c.c_void_p,
            c.c_uint,
            c.c_uint,
            c.c_uint,
            c.c_uint,
            c.POINTER(c.c_ubyte),
        ]
        dll.dc_sample.restype = c.c_long
        dll.dc_destroy.argtypes = [c.c_void_p]
        dll.dc_destroy.restype = c.c_long

        def require(result: int) -> None:
            if result < 0:
                raise RuntimeError(dll.dc_error().decode('utf-8'))

        report['memory']['dll_loaded'] = memory()
        require(
            dll.dc_create(
                screen.origin_x,
                screen.origin_y,
                screen.width,
                screen.height,
                nonce,
                c.byref(handle),
            )
        )
        hwnd = dll.dc_window(handle)
        report['adapter'] = dll.dc_adapter(handle)
        report['driver_type'] = 'D3D_DRIVER_TYPE_HARDWARE; no fallback'
        report['memory']['device_and_window_created'] = memory()
        started = time.perf_counter()
        for index in range(30):
            require(dll.dc_draw(handle, 1 - index / 60, 1))
            app.processEvents()
        report['thirty_present_elapsed_seconds'] = time.perf_counter() - started
        report['memory']['after_30_presents_before_readback'] = memory()
        rect = RECT()
        if not user.GetWindowRect(hwnd, c.byref(rect)):
            raise c.WinError(c.get_last_error())
        owner = c.c_ulong()
        user.GetWindowThreadProcessId(hwnd, c.byref(owner))
        title = c.create_unicode_buffer(256)
        user.GetWindowTextW(hwnd, title, 256)
        report['geometry'] = [rect.left, rect.top, rect.right, rect.bottom]
        report['gpu_surfaces'] = {
            'swapchain_buffer_count': 2,
            'width': screen.width,
            'height': screen.height,
            'format': 'DXGI_FORMAT_B8G8R8A8_UNORM',
            'alpha_mode': 'DXGI_ALPHA_MODE_PREMULTIPLIED',
            'samples_per_pixel': 1,
            'minimum_texture_bytes': 2 * screen.width * screen.height * 4,
            'd2d_target': 'View of swapchain buffer; no separate bitmap allocation',
            'cpu_readback': 'Postmeasurement staging textures up to 240x160 BGRA8',
        }
        hits = []
        for x, y in ((200, 200), (260, 190), (300, 300), (340, 300)):
            hit = user.GetAncestor(
                user.WindowFromPoint(POINT(screen.origin_x + x, screen.origin_y + y)), 2
            )
            pid = c.c_ulong()
            user.GetWindowThreadProcessId(hit, c.byref(pid))
            hits.append(
                {
                    'point': [x, y],
                    'underlay': hit == int(underlay.winId()),
                    'own_pid': pid.value == os.getpid(),
                }
            )
        report['hit_tests'] = hits

        def sample(x: int, y: int, width: int = 1, height: int = 1) -> bytes:
            data = (c.c_ubyte * (width * height * 4))()
            require(dll.dc_sample(handle, x, y, width, height, data))
            return bytes(data)

        require(dll.dc_draw(handle, 0.25, 0))
        faint = list(sample(260, 190))
        require(dll.dc_draw(handle, 0.75, 0))
        bright = list(sample(260, 190))
        samples = {
            name: list(sample(x, y))
            for name, x, y in (
                ('transparent', 200, 200),
                ('half', 300, 300),
                ('opaque', 340, 300),
            )
        }
        aa = sample(276, 181, 3, 10)
        alpha_values = sorted(set(aa[3::4]))
        preview_bytes = sample(170, 160, 240, 160)
        picture = QImage(
            preview_bytes, 240, 160, 240 * 4, QImage.Format.Format_ARGB32_Premultiplied
        )
        preview.parent.mkdir(parents=True, exist_ok=True)
        if not picture.save(str(preview)):
            raise RuntimeError('Cannot save GPU target preview')
        report['texture_samples_bgra'] = samples
        report['fading_node_bgra'] = {
            'alpha_25_percent': faint,
            'alpha_75_percent': bright,
        }
        report['antialias_edge_alpha_values'] = alpha_values
        report['gates'] = {
            'own_nonce_pid': owner.value == os.getpid() and title.value == nonce,
            'geometry_exact': report['geometry']
            == [
                screen.origin_x,
                screen.origin_y,
                screen.origin_x + screen.width,
                screen.origin_y + screen.height,
            ],
            'same_process_hit_pass': all(h['underlay'] and h['own_pid'] for h in hits),
            'premultiplied_pixels': samples
            == {
                'transparent': [0, 0, 0, 0],
                'half': [30, 20, 120, 128],
                'opaque': [80, 220, 40, 255],
            },
            'independent_fading': faint[3] in (63, 64) and bright[3] in (191, 192),
            'antialiasing': len(alpha_values) > 3,
        }
        report['memory']['after_readback_diagnostics'] = memory()
    except Exception as error:
        report['error'] = str(error)
    finally:
        if handle.value and dll is not None:
            report['destroy_hresult'] = dll.dc_destroy(handle)
            report['window_destroyed'] = not bool(user.IsWindow(hwnd))
        underlay.close()
        app.processEvents()
        report['underlay_closed'] = not underlay.isVisible()
        report['memory']['after_cleanup_before_hash'] = memory()
        report['source_stable'] = source_before == hashes()
        report['memory']['after_final_hash'] = memory()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--dll', type=Path, default=Path('.artifacts/native/dcomp/dcomp_overlay.dll')
    )
    parser.add_argument(
        '--output', type=Path, default=Path('.PACER/evidence/dcomp-overlay-poc.json')
    )
    args = parser.parse_args()
    report = check(args.dll, args.output.with_suffix('.png'))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(
        json.dumps({k: v for k, v in report.items() if k != 'source_sha256'}, indent=2)
    )
    return int('error' in report or not all(report.get('gates', {}).values()))


if __name__ == '__main__':
    raise SystemExit(main())
