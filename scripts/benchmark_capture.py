"""Synthetic PAC-011 capture/journal workload; never native timing acceptance."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import platform
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import TYPE_CHECKING

from maus.application.recording_journal import RecordingJournal
from maus.domain.capture import EventPipeline, RawMouseEvent
from maus.domain.geometry import ScreenSpec

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from maus.ui.app import DesktopApplication


def qt_desktop(
    recovery: Path, *, overlay: bool = False,
) -> tuple[QApplication, DesktopApplication]:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication

    from maus.application.controller import DesktopController
    from maus.platforms.base import Display
    from maus.ui.app import DesktopApplication
    from maus.ui.theme import apply_theme

    display = Display(
        'synthetic', 'Synthetic workload display', ScreenSpec(1920, 1080), primary=True
    )
    if os.name == 'nt' and os.environ['QT_QPA_PLATFORM'].split(':')[0] == 'windows':
        from maus.platforms.windows import WindowsBackend

        displays = WindowsBackend().displays()
        display = next((item for item in displays if item.primary), displays[0])
    app = QApplication([])
    apply_theme(app)
    desktop = DesktopApplication(DesktopController(None, (display,), recovery))
    desktop.window.show()
    desktop.overlay.setVisible(overlay)
    app.processEvents()
    return app, desktop


def memory() -> dict[str, int]:
    """Read Windows process memory without adding a third-party runtime."""
    if os.name != 'nt':
        return {}

    class Counters(ctypes.Structure):
        _fields_ = [
            ('cb', wintypes.DWORD),
            ('PageFaultCount', wintypes.DWORD),
            ('PeakWorkingSetSize', ctypes.c_size_t),
            ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t),
            ('PeakPagefileUsage', ctypes.c_size_t),
            ('PrivateUsage', ctypes.c_size_t),
        ]

    process = ctypes.WinDLL('kernel32', use_last_error=True).GetCurrentProcess
    process.restype = wintypes.HANDLE
    query = ctypes.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    query.restype = wintypes.BOOL
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not query(process(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return {
        'working_set_bytes': counters.WorkingSetSize,
        'peak_working_set_bytes': counters.PeakWorkingSetSize,
        'private_bytes': counters.PrivateUsage,
    }


def run(
    count: int, rate: int, *, qt: bool = False, trusted_journal: bool = False,
    overlay: bool = False,
) -> dict[str, object]:
    if count <= 0 or rate <= 0:
        raise ValueError('Count and rate must be positive')
    if overlay and not qt:
        raise ValueError('Visible overlay measurement requires --qt')
    sources = source_hashes(qt)
    before_imports = memory()
    pipeline = EventPipeline(
        ScreenSpec(1920, 1080), clock=lambda: count / rate, start_ms=0
    )
    header = pipeline.snapshot().header
    metadata = pipeline.snapshot().metadata
    started = time.perf_counter()
    cpu_started = time.process_time()
    with tempfile.TemporaryDirectory(prefix='maus-performance-') as temporary:
        app: QApplication | None = None
        desktop: DesktopApplication | None = None
        if qt:
            app, desktop = qt_desktop(Path(temporary), overlay=overlay)
            desktop.controller._state('recording', 'Synthetic benchmark input')
        before = memory()
        path = Path(temporary) / 'capture.maus-journal'
        journal = RecordingJournal(
            path, header, metadata, trusted_producer=trusted_journal
        )
        batch = []
        for index in range(count):
            event = pipeline.process(
                RawMouseEvent(
                    x=(index * 37) % 1920,
                    y=(index * 71 + index // 1920) % 1080,
                    button='left',
                    type='move',
                    modifiers=(),
                    timestamp_ms=index * 1000 // rate,
                )
            )
            journal.append(event)
            if desktop is not None and app is not None:
                batch.append(event)
                if len(batch) >= 256:
                    desktop.controller.captureBatch.emit(tuple(batch))
                    app.processEvents()
                    batch.clear()
        during = memory()
        snapshot = pipeline.snapshot()
        after_snapshot = memory()
        journal.close(snapshot.header.duration)
        del pipeline  # The recording worker returns before final GUI publication.
        if desktop is not None and app is not None:
            if batch:
                desktop.controller.captureBatch.emit(tuple(batch))
                batch.clear()
            desktop.controller._record_complete((snapshot, path, False, snapshot))
            # This disposable workload has no user document to save. Mark it
            # before delivering any queued close request from the native window.
            desktop.controller.editor.mark_saved()
            app.processEvents()
            assert desktop.controller.editor.session is snapshot
            assert len(desktop.controller.editor.session.events) == count
        after = memory()
        disk_bytes = path.stat().st_size
        if desktop is not None:
            desktop.controller.editor.mark_saved()
            desktop.window.close()
            desktop.overlay.close()
    if sources != source_hashes(qt):
        raise RuntimeError('Measured source changed during benchmark; rerun required')
    return {
        'workload': 'synthetic pipeline with fsynced journal; no native capture',
        'qt_desktop': qt,
        'qt_platform': os.environ.get('QT_QPA_PLATFORM') if qt else None,
        'overlay_visible': overlay,
        'overlay_geometry': ([desktop.overlay.width(), desktop.overlay.height()]
                             if desktop is not None else None),
        'trusted_journal': trusted_journal,
        'events': len(snapshot.events),
        'simulated_rate_hz': rate,
        'simulated_duration_seconds': count / rate,
        'wall_seconds': time.perf_counter() - started,
        'process_cpu_seconds': time.process_time() - cpu_started,
        'memory_before_qt': before_imports,
        'memory_before': before,
        'memory_before_snapshot': during,
        'memory_after': after,
        'memory_immediately_after_snapshot': after_snapshot,
        'journal_bytes': disk_bytes,
        'python': platform.python_version(),
        'platform': platform.platform(),
        'source_sha256': sources,
        'acceptance_limitations': 'Accelerated synthetic input, not native capture '
        'or sustained CPU/latency acceptance. Qt renderer is identified by '
        'qt_platform; the Windows renderer includes native fonts and widgets. '
        + ('The overlay is visible. ' if overlay else 'The overlay remains hidden. ')
        + 'No mouse input is injected.',
    }


def source_hashes(qt: bool) -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    sources = [
        'src/maus/domain/capture.py',
        'src/maus/domain/session.py',
        'src/maus/domain/packed.py',
        'src/maus/application/recording_journal.py',
        'scripts/benchmark_capture.py',
    ]
    if qt:
        sources += [
            'src/maus/application/controller.py',
            'src/maus/ui/app.py',
            'src/maus/ui/window.py',
            'src/maus/ui/timeline.py',
            'src/maus/ui/overlay.py',
            'src/maus/ui/event_index.py',
            'src/maus/platforms/windows.py',
        ]
    return {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in sources
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, default=432000)
    parser.add_argument('--rate', type=int, default=120)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--qt', action='store_true')
    parser.add_argument('--trusted-journal', action='store_true')
    parser.add_argument('--visible-overlay', action='store_true')
    args = parser.parse_args()
    result = json.dumps(
        run(args.events, args.rate, qt=args.qt, trusted_journal=args.trusted_journal,
            overlay=args.visible_overlay),
        indent=2,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result + '\n', encoding='utf-8')
    print(result)


if __name__ == '__main__':
    main()
