"""Hidden native application resource diagnostic; synthetic data, no input hooks."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts.benchmark_capture import memory


def run(count: int, rate: int, *, edit: bool = False) -> dict[str, object]:
    if sys.platform != 'win32' or count <= 0 or rate <= 0:
        raise ValueError('Use Windows with positive synthetic count and rate')
    root = Path(__file__).resolve().parents[2]
    sources = [
        *root.glob('src/maus/**/*.py'),
        *root.glob('src/maus/native/windows/*.cpp'),
        *root.glob('src/maus/native/windows/*.h'),
        root / 'src/maus/ui/windows/bin/win_amd64/build.json',
        root / 'src/maus/ui/windows/bin/win_amd64/maus_host.dll',
        Path(__file__).resolve(),
    ]

    def fingerprints() -> dict[str, str]:
        result = {}
        for path in sources:
            with path.open('rb') as stream:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, 'sha256'
                ).hexdigest()
        return result

    before = fingerprints()
    phases: list[dict[str, object]] = []
    began, cpu = time.perf_counter(), time.process_time()

    def mark(name: str) -> None:
        phases.append(
            {
                'name': name,
                **memory(),
                'elapsed_seconds': time.perf_counter() - began,
                'process_cpu_seconds': time.process_time() - cpu,
            }
        )

    mark('python_and_core_imports')
    from PySide6.QtCore import QCoreApplication

    from maus.application.capture_view import LiveCapture
    from maus.application.controller import DesktopController
    from maus.application.recording_journal import RecordingJournal
    from maus.domain.capture import EventPipeline, RawMouseEvent
    from maus.domain.session import Grid
    from maus.platforms.windows import WindowsBackend
    from maus.ui.windows.presenter import NativePresenter
    from maus.ui.windows.video import NativeFrameRenderer

    mark('native_frontend_imported')
    displays = WindowsBackend().displays()
    app = QCoreApplication([])
    mark('qtcore_and_display_enumeration')
    with tempfile.TemporaryDirectory(prefix='maus-hidden-resource-') as directory:
        controller = DesktopController(
            None, displays, Path(directory), video_renderer_factory=NativeFrameRenderer
        )
        presenter = NativePresenter(controller, quit_on_close=False)
        try:
            app.processEvents()
            mark('complete_hidden_presenter')
            display = controller.display
            if display is None:
                raise RuntimeError(
                    'A native display is required for geometry measurement'
                )
            current_ms = 0
            pipeline = EventPipeline(
                display.screen, clock=lambda: current_ms / 1000, start_ms=0
            )
            initial = pipeline.snapshot()
            source = LiveCapture(pipeline, initial)
            journal = RecordingJournal(
                Path(directory) / 'synthetic.maus-journal',
                initial.header,
                initial.metadata,
                trusted_producer=True,
            )
            controller._state('recording', 'Synthetic hidden resource diagnostic')
            controller.captureStarted.emit(source)
            batch = []
            try:
                for index in range(count):
                    current_ms = index * 1000 // rate
                    step = index % 120
                    action = (
                        'click'
                        if step == 0
                        else 'drag'
                        if step < 60
                        else 'release'
                        if step == 60
                        else 'move'
                    )
                    event = source._process(
                        RawMouseEvent(
                            display.screen.origin_x
                            + (index * 17) % display.screen.width,
                            display.screen.origin_y
                            + (index * 37) % display.screen.height,
                            'left',
                            action,
                            (),
                            current_ms,
                        )
                    )
                    journal.append(event)
                    batch.append(event)
                    if len(batch) == 256 or index + 1 == count:
                        source._publish()
                        controller.captureBatch.emit(tuple(batch))
                        batch.clear()
                        app.processEvents()
                        if presenter.error:
                            raise RuntimeError(presenter.error)
                current_ms = count * 1000 // rate
                session = source._snapshot()
                journal.close(session.header.duration)
                mark('capture_prefix_and_journal_complete')
            except BaseException:
                journal.abort()
                raise
            controller._record_complete(
                (session, Path(directory) / 'synthetic.maus-journal', False, session)
            )
            app.processEvents()
            mark('recording_adopted_as_editable_document')
            selected = session.events[count // 2]
            controller.select([selected.id])
            app.processEvents()
            mark('single_event_selected')
            if edit:
                controller.edit(
                    controller.editor.update,
                    selected.id,
                    grid=Grid(0.123456789123, selected.grid.y),
                )
                app.processEvents()
                mark('single_coordinate_edit')
                controller.edit(controller.editor.undo)
                app.processEvents()
                mark('undo_coordinate_edit')
            diagnostic = presenter.bridge.diagnostics()
            if (
                diagnostic.windows_visible
                or diagnostic.sticky_failure
                or presenter.error
            ):
                raise RuntimeError(presenter.error or 'Hidden native invariant failed')
            if any(
                name in sys.modules for name in ('PySide6.QtGui', 'PySide6.QtWidgets')
            ):
                raise RuntimeError('Unexpected GUI toolkit import')
            owned = {
                'raster_bytes': diagnostic.owned_raster_bytes,
                'cache_bytes': diagnostic.owned_cache_bytes,
                'blob_bytes': diagnostic.owned_blob_bytes,
            }
        finally:
            controller._state('idle', 'Diagnostic complete')
            presenter.close_resources()
            app.processEvents()
        mark('native_resources_closed')
    after = fingerprints()
    return {
        'verified_at': datetime.now(UTC).isoformat(),
        'count': count,
        'nominal_rate': rate,
        'simulated_duration_ms': count * 1000 // rate,
        'synthetic': True,
        'visible_windows': False,
        'native_input': False,
        'source_sha256': before,
        'source_stable': before == after,
        'source_changes': [path for path in before if before[path] != after[path]],
        'phases': phases,
        'owned_native': owned,
        'cleanup_complete': presenter.closed,
        'qt_gui_imported': False,
        'limitations': [
            'Accelerated synthetic data and hidden owned windows only.',
            'No native capture, visible painting, CPU-rate, latency '
            'or hour-soak acceptance.',
            'Actual process working set and peak; no forced GC or working-set trim.',
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, default=2500)
    parser.add_argument('--rate', type=int, default=150)
    parser.add_argument('--edit', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = run(args.events, args.rate, edit=args.edit)
        success = report['source_stable'] is True and report['cleanup_complete'] is True
    except Exception as error:
        report, success = {'error': str(error), 'native_input': False}, False
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != 'source_sha256'},
            indent=2,
        )
    )
    return 0 if success else 1


if __name__ == '__main__':
    raise SystemExit(main())
