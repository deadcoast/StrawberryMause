"""Opt-in staged Windows startup memory; no hooks, input, or session recording.

Run in a fresh process. The existing memory helper imports the core recording
modules, so the first phase is explicitly Python plus that core import baseline.
The window-only mode isolates MainWindow construction without creating a second
window inside DesktopApplication or patching any production constructor.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def check(component: str) -> dict[str, Any]:
    if sys.platform != 'win32':
        raise RuntimeError('Windows native startup probe only')
    if __package__:
        from .benchmark_capture import memory
    else:
        from benchmark_capture import memory

    root = Path(__file__).resolve().parents[1]
    files = [
        Path(__file__).resolve(),
        root / 'scripts/benchmark_capture.py',
        root / 'pyproject.toml',
        root / 'uv.lock',
    ]
    files += [
        path
        for path in (root / 'src/maus').rglob('*')
        if path.suffix in ('.py', '.json')
    ]

    def hashes() -> dict[str, str]:
        return {
            path.relative_to(root).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in files
        }

    source_before = hashes()
    phases: list[dict[str, Any]] = []
    known_modules: set[str] = set()
    previous_bytes = 0
    started = time.perf_counter()

    def mark(name: str, note: str = '') -> None:
        nonlocal known_modules, previous_bytes
        current = memory()
        imported = set(sys.modules)
        phases.append(
            {
                'phase': name,
                'memory': current,
                'working_set_delta_bytes': current['working_set_bytes']
                - previous_bytes,
                'elapsed_seconds': time.perf_counter() - started,
                'new_python_modules': sorted(imported - known_modules),
                'note': note,
            }
        )
        known_modules = imported
        previous_bytes = current['working_set_bytes']

    mark(
        'python_and_core_imports',
        'Includes benchmark_capture memory helper imports; '
        'not a bare-interpreter measurement',
    )
    for module in ('QtCore', 'QtGui', 'QtWidgets'):
        importlib.import_module('PySide6.' + module)
        mark(module + '_imported')

    from PySide6 import __version__
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication

    from maus.platforms.windows import WindowsBackend

    backend = WindowsBackend()
    displays = backend.displays()
    mark(
        'native_backend_and_displays', 'Read-only enumeration establishes DPI awareness'
    )
    app = QApplication([])
    if app.platformName() != 'windows':
        raise RuntimeError('Set QT_QPA_PLATFORM=windows')
    mark('qapplication_constructed')
    from maus.ui.theme import apply_theme

    mark('theme_imported')
    apply_theme(app)
    mark('theme_applied', 'Segoe UI, Fusion style, palette, source stylesheet')
    from maus.application.controller import DesktopController

    mark('controller_imported')
    controller: DesktopController | None = None
    desktop: Any = None
    window: Any = None
    cleanup_ok = False
    unexpected_worker = False

    def settle() -> None:
        # Allow queued first paints/layout to run; no artificial GC or WS trim.
        deadline = time.monotonic() + 0.15
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)

    def pixmap_info(pixmap: QPixmap) -> dict[str, int | float]:
        return {
            'width_pixels': pixmap.width(),
            'height_pixels': pixmap.height(),
            'depth_bits': pixmap.depth(),
            'device_pixel_ratio': pixmap.devicePixelRatio(),
            'uncompressed_pixel_bytes': pixmap.width()
            * pixmap.height()
            * pixmap.depth()
            // 8,
        }

    surfaces: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix='maus-startup-memory-') as temporary:
        try:
            controller = DesktopController(backend, displays, Path(temporary))
            mark('controller_constructed')
            from maus.ui.window import MainWindow

            mark('main_window_imported')
            if component == 'desktop':
                from maus.ui.app import DesktopApplication

                mark('desktop_imported')
                desktop = DesktopApplication(controller)
                window = desktop.window
                mark(
                    'desktop_constructed',
                    'Includes actual MainWindow, overlay, '
                    'menus and view wiring; no constructor replaced',
                )
            else:
                window = MainWindow()
                window.update_session(controller.editor.session)
                mark(
                    'main_window_constructed',
                    'Isolated constructor, no DesktopApplication',
                )
            window.show()
            settle()
            mark(
                'main_window_shown',
                'First layout/text rasterization and native backing store',
            )
            surfaces['main_window'] = {
                'logical_width': window.width(),
                'logical_height': window.height(),
                'device_pixel_ratio': window.devicePixelRatioF(),
            }
            surfaces['timeline_cache'] = pixmap_info(window.timeline._canvas)
            if desktop is not None:
                desktop.overlay.show()
                settle()
                mark(
                    'overlay_shown',
                    'Full selected-display translucent QWidget; no screenshot',
                )
                surfaces['overlay'] = {
                    'logical_width': desktop.overlay.width(),
                    'logical_height': desktop.overlay.height(),
                    'device_pixel_ratio': desktop.overlay.devicePixelRatioF(),
                }
                surfaces['overlay_grid_cache'] = pixmap_info(desktop.overlay._grid)
                controller._state(
                    'recording', 'Startup memory probe: synthetic state only'
                )
                settle()
                mark(
                    'synthetic_recording_state',
                    'No capture hook, worker, journal, '
                    'or synthetic events; measures enabled/disabled control cost',
                )
            source_after = hashes()
        finally:
            if controller is not None:
                unexpected_worker = controller._worker is not None
                cleanup_ok = controller.shutdown()
                controller._state('idle', 'Startup memory probe complete')
                controller.editor.mark_saved()
            if desktop is not None:
                desktop.window.removeEventFilter(desktop)
                desktop.overlay.close()
            if window is not None:
                window.close()
            app.processEvents()
    mark('after_window_cleanup', 'No working-set trimming, GC forcing, or unloading')
    return {
        'verified_at': datetime.now(UTC).isoformat(),
        'component': component,
        'qt_version': __version__,
        'python_version': sys.version,
        'phases': phases,
        'known_surfaces': surfaces,
        'source_sha256': source_before,
        'source_stable': source_before == source_after,
        'cleanup_ok': cleanup_ok,
        'unexpected_worker_started': unexpected_worker,
        'command': [sys.executable, *sys.argv],
        'environment': {'QT_QPA_PLATFORM': os.environ.get('QT_QPA_PLATFORM')},
        'limitations': [
            'Diagnostic startup order isolates dependency costs; production entrypoint '
            'imports app/controller modules before creating QApplication',
            'Phase deltas include allocator/native-library/font/backend effects; '
            'they are not an allocation stack trace',
            'Python module lists do not include native DLL/font mappings',
            'Working set and peak are actual process counters; private bytes remain '
            'separately labelled; no denominator substitution or trimming',
            'No capture or one-hour/CPU/latency acceptance claim',
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--component', choices=('desktop', 'window'), default='desktop')
    parser.add_argument(
        '--output',
        type=Path,
        default=Path('.PACER/evidence/startup-memory-desktop.json'),
    )
    args = parser.parse_args()
    try:
        report = check(args.component)
    except Exception as error:
        report = {'error': str(error), 'component': args.component}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    summary = {key: value for key, value in report.items() if key != 'source_sha256'}
    if 'phases' in summary:
        summary['phases'] = [
            {key: value for key, value in phase.items() if key != 'new_python_modules'}
            for phase in report['phases']
        ]
    print(json.dumps(summary, indent=2))
    return 1 if 'error' in report else 0


if __name__ == '__main__':
    raise SystemExit(main())
