"""Native host memory feasibility with real services; no operational UI claim.

Build build_win32_host.ps1 first. Requires a coordinated native desktop slot.
QCoreApplication only: this probe fails if QtGui or QtWidgets is imported.
"""

from __future__ import annotations

import argparse
import ctypes as c
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def check(dll_path: Path, count: int) -> dict[str, Any]:
    if sys.platform != 'win32':
        raise RuntimeError('Windows only')
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / 'scripts'))
    from benchmark_capture import memory

    files = [
        Path(__file__).resolve(),
        Path(__file__).with_name('win32_host.cpp'),
        Path(__file__).with_name('build_win32_host.ps1'),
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

    phases: list[dict[str, Any]] = []
    previous = 0

    def mark(name: str) -> None:
        nonlocal previous
        current = memory()
        phases.append(
            {
                'phase': name,
                'memory': current,
                'working_set_delta_bytes': current['working_set_bytes'] - previous,
            }
        )
        previous = current['working_set_bytes']

    mark('python_and_core_services')
    before = hashes()
    mark('after_streaming_source_hashes')
    from PySide6.QtCore import QCoreApplication

    mark('QtCore_imported')
    app = QCoreApplication([])
    mark('QCoreApplication_created')
    from maus.application.controller import DesktopController
    from maus.domain.session import MausDataMap
    from maus.platforms.windows import POINT, RECT, WindowsBackend

    mark('real_controller_and_backend_imported')
    backend = WindowsBackend()
    displays = backend.displays()
    display = next(d for d in displays if d.primary)
    screen = display.screen
    mark('native_displays_and_dpi_awareness')
    report: dict[str, Any] = {
        'verified_at': datetime.now(UTC).isoformat(),
        'process_id': os.getpid(),
        'phases': phases,
        'source_sha256': before,
        'workload': 'Native controls/GDI+ host with actual DesktopController; '
        'accelerated synthetic events, no native capture or playback',
        'missing_parity': [
            'Capture/play/open/save/undo buttons deliberately disabled and unwired',
            'Display selection and description edits are not bound to controller',
            'Reference timeline nodes are not a projection of the loaded session',
            'No editing gestures, selection, zoom, drag, shortcuts or node hit testing',
            'No recovery/settings/plugin/export dialogs or recording workflows',
            'Standard controls provide native accessibility infrastructure; '
            'UIA/name/focus behavior not accepted and custom timeline has no provider',
            'No actual native rate/CPU/latency/hour-duration acceptance',
            'Pixel samples prove source DIB, not desktop compositing appearance',
            'No working-set trim; Windows/DWM hidden allocations '
            'not attributed individually',
        ],
        'explicit_surfaces': {
            'overlay_width': screen.width,
            'overlay_height': screen.height,
            'format': 'Top-down32bpp premultiplied BGRA / PixelFormat32bppPARGB',
            'own_fullscreen_dib_count': 1,
            'own_fullscreen_dib_bytes': screen.width * screen.height * 4,
            'gdi_plus_bitmap': 'View of owned DIB; not a requested duplicate bitmap',
            'layered_window': 'UpdateLayeredWindow AC_SRC_ALPHA; all process-resident '
            'copies included in working set; external DWM memory not measured',
            'timeline': '932x180 native child, three 60px tracks; no pixel cache',
            'host_outer_size': [1020, 560],
        },
    }
    nonce = 'StrawberryMaus native host POC ' + secrets.token_hex(12)
    report['nonce'] = nonce
    user = c.WinDLL('user32', use_last_error=True)
    user.IsWindow.argtypes = [c.c_void_p]
    user.IsWindow.restype = c.c_int
    user.GetWindowRect.argtypes = [c.c_void_p, c.POINTER(RECT)]
    user.GetWindowRect.restype = c.c_int
    user.GetWindowThreadProcessId.argtypes = [c.c_void_p, c.POINTER(c.c_ulong)]
    user.GetWindowThreadProcessId.restype = c.c_ulong
    user.GetWindowTextW.argtypes = [c.c_void_p, c.c_wchar_p, c.c_int]
    user.GetWindowTextW.restype = c.c_int
    user.WindowFromPoint.argtypes = [POINT]
    user.WindowFromPoint.restype = c.c_void_p
    user.GetAncestor.argtypes = [c.c_void_p, c.c_uint]
    user.GetAncestor.restype = c.c_void_p
    handle = None
    dll: Any = None
    main_hwnd = overlay_hwnd = 0
    with tempfile.TemporaryDirectory(prefix='maus-native-host-') as temporary:
        controller = DesktopController(backend, displays, Path(temporary))
        mark('real_controller_constructed')
        try:
            dll = c.CDLL(str(dll_path.resolve()))
            dll.nh_error.restype = c.c_char_p
            dll.nh_create.argtypes = [c.c_wchar_p, c.c_int, c.c_int, c.c_int, c.c_int]
            dll.nh_create.restype = c.c_void_p
            dll.nh_window.argtypes = [c.c_void_p, c.c_int]
            dll.nh_window.restype = c.c_void_p
            dll.nh_show.argtypes = [c.c_void_p]
            dll.nh_show.restype = None
            dll.nh_overlay.argtypes = [c.c_void_p, c.c_wchar_p]
            dll.nh_overlay.restype = c.c_int
            dll.nh_draw.argtypes = [c.c_void_p, c.c_ubyte]
            dll.nh_draw.restype = c.c_int
            dll.nh_status.argtypes = [c.c_void_p, c.c_ulonglong, c.c_ulonglong]
            dll.nh_status.restype = None
            dll.nh_pixel.argtypes = [c.c_void_p, c.c_int, c.c_int]
            dll.nh_pixel.restype = c.c_ulong
            dll.nh_destroy.argtypes = [c.c_void_p]
            dll.nh_destroy.restype = c.c_int

            def require(result: int | None) -> int:
                if not result:
                    raise RuntimeError(dll.nh_error().decode('utf-8'))
                return result

            mark('host_dll_loaded')
            handle = require(
                dll.nh_create(
                    nonce, screen.origin_x, screen.origin_y, screen.width, screen.height
                )
            )
            main_hwnd = dll.nh_window(handle, 0)
            mark('native_host_constructed')
            dll.nh_show(handle)
            for _ in range(10):
                app.processEvents()
                time.sleep(0.01)
            mark('native_host_shown')
            require(dll.nh_overlay(handle, nonce + ' overlay'))
            overlay_hwnd = dll.nh_window(handle, 1)
            mark('full_primary_dib_allocated')
            for index in range(30):
                require(dll.nh_draw(handle, 255 - index * 4))
                app.processEvents()
                time.sleep(0.01)
            mark('overlay_after_30_updates')

            def pixel(x: int, y: int) -> list[int]:
                return list(int(dll.nh_pixel(handle, x, y)).to_bytes(4, 'little'))

            require(dll.nh_draw(handle, 64))
            faint = pixel(260, 190)
            require(dll.nh_draw(handle, 192))
            bright = pixel(260, 190)
            samples = {
                name: pixel(x, y)
                for name, x, y in (
                    ('transparent', 200, 200),
                    ('half', 300, 300),
                    ('opaque', 340, 300),
                )
            }
            edge_alpha = sorted(
                {pixel(x, y)[3] for x in range(276, 279) for y in range(181, 191)}
            )
            rect = RECT()
            if not user.GetWindowRect(overlay_hwnd, c.byref(rect)):
                raise c.WinError(c.get_last_error())
            pid = c.c_ulong()
            user.GetWindowThreadProcessId(overlay_hwnd, c.byref(pid))
            title = c.create_unicode_buffer(256)
            user.GetWindowTextW(overlay_hwnd, title, 256)
            hits = []
            for x, y in ((200, 200), (260, 190), (300, 300), (340, 300)):
                hit = user.GetAncestor(
                    user.WindowFromPoint(
                        POINT(screen.origin_x + x, screen.origin_y + y)
                    ),
                    2,
                )
                hits.append({'point': [x, y], 'host_hit': hit == main_hwnd})
            report['overlay_geometry'] = [rect.left, rect.top, rect.right, rect.bottom]
            report['pixel_bgra'] = samples
            report['fading_node_bgra'] = {'64': faint, '192': bright}
            report['edge_alpha_values'] = edge_alpha
            report['hit_tests'] = hits
            report['gates'] = {
                'geometry_exact': report['overlay_geometry']
                == [
                    screen.origin_x,
                    screen.origin_y,
                    screen.origin_x + screen.width,
                    screen.origin_y + screen.height,
                ],
                'owned_nonce_pid': pid.value == os.getpid()
                and title.value == nonce + ' overlay',
                'same_process_hit_pass': all(h['host_hit'] for h in hits),
                'premultiplied_alpha': samples
                == {
                    'transparent': [0, 0, 0, 0],
                    'half': [30, 20, 120, 128],
                    'opaque': [80, 220, 40, 255],
                },
                'independent_fading': faint[3] == 64 and bright[3] == 192,
                'antialiasing': len(edge_alpha) > 3,
            }
            if count:
                from maus.application.recording_journal import RecordingJournal
                from maus.domain.capture import EventPipeline, RawMouseEvent

                pipeline = EventPipeline(screen, clock=lambda: count / 120, start_ms=0)
                initial = pipeline.snapshot()
                path = Path(temporary) / 'synthetic.maus-journal'
                journal = RecordingJournal(
                    path, initial.header, initial.metadata, trusted_producer=True
                )
                started = time.perf_counter()
                try:
                    for index in range(count):
                        event = pipeline.process(
                            RawMouseEvent(
                                screen.origin_x + (index * 37) % screen.width,
                                screen.origin_y
                                + (index * 71 + index // screen.width) % screen.height,
                                'left',
                                'move',
                                (),
                                index * 1000 // 120,
                            )
                        )
                        journal.append(event)
                        if index % 512 == 0:
                            app.processEvents()
                    mark(
                        '432k_pipeline_and_journal_resident'
                        if count == 432000
                        else 'fixture_pipeline_and_journal_resident'
                    )
                    session = pipeline.snapshot()
                    mark('immutable_snapshot_with_builder_resident')
                    journal.close(session.header.duration)
                finally:
                    journal.close()
                del pipeline
                controller.editor.load(session)

                # Actual shared signal carries the session, only count/duration shown.
                def publish(value: MausDataMap) -> None:
                    dll.nh_status(handle, len(value.events), value.header.duration)

                controller.sessionChanged.connect(publish)
                controller._publish()
                app.processEvents()
                mark('session_in_real_controller_with_native_host_and_overlay')
                report['fixture'] = {
                    'count': len(session.events),
                    'duration_ms': session.header.duration,
                    'journal_bytes': path.stat().st_size,
                    'seconds': time.perf_counter() - started,
                    'representation': type(session.events).__name__,
                    'controller_same_session': controller.editor.session is session,
                    'id_example': session.events[-1].id,
                    'native_capture': False,
                }
                report['gates']['fixture_count'] = len(session.events) == count
            report['imported_qt_modules'] = sorted(
                name for name in sys.modules if name.startswith('PySide6.Qt')
            )
            report['gates']['qtcore_only'] = all(
                name == 'PySide6.QtCore' for name in report['imported_qt_modules']
            )
            report['worker_started'] = controller._worker is not None
        except Exception as error:
            report['error'] = str(error)
        finally:
            if handle and dll is not None:
                report['native_cleanup_ok'] = bool(dll.nh_destroy(handle))
                report['windows_destroyed'] = not (
                    user.IsWindow(main_hwnd) or user.IsWindow(overlay_hwnd)
                )
            controller.shutdown()
            app.processEvents()
            mark('after_native_cleanup')
    report['source_stable'] = before == hashes()
    mark('after_final_streaming_source_hashes')
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--dll', type=Path, default=Path('.artifacts/native/win32-host/win32_host.dll')
    )
    parser.add_argument('--count', type=int, default=432000)
    parser.add_argument(
        '--output',
        type=Path,
        default=Path('.PACER/evidence/win32-host-memory-poc.json'),
    )
    args = parser.parse_args()
    if not 0 <= args.count <= 432000:
        parser.error('count must be between0 and432000')
    report = check(args.dll, args.count)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(
        json.dumps({k: v for k, v in report.items() if k != 'source_sha256'}, indent=2)
    )
    return int('error' in report or not all(report.get('gates', {}).values()))


if __name__ == '__main__':
    raise SystemExit(main())
