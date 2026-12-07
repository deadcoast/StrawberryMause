"""Explicit native Windows development entry; QtCore owns the message dispatcher."""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QStandardPaths, QTimer

from maus.application.controller import DesktopController
from maus.platforms import get_backend
from maus.platforms.base import NativeError
from maus.ui.windows.presenter import NativePresenter
from maus.ui.windows.video import NativeFrameRenderer


def _finish(presenter: NativePresenter, *, timeout: float = 5.0) -> bool:
    """Drain queued cleanup after an unexpected dispatcher exit.

    Never abandon a worker that may still own injected input. Once workers have
    ended, native teardown failures have a bounded retry interval and an explicit
    unsuccessful result. Dirty state follows emergency recovery before closing.
    """
    if presenter.closed:
        return True
    presenter._native_failure('The application dispatcher exited before document close')
    deadline = time.monotonic() + timeout
    while not presenter.closed:
        if presenter._closing:
            presenter.close_resources()
        else:
            presenter.request_close()
        if presenter.closed:
            return True
        QCoreApplication.processEvents()
        if time.monotonic() >= deadline:
            if presenter.controller.shutdown(timeout=0):
                return False
            # Input ownership takes precedence over an arbitrary timeout. The
            # retained dispatcher can still receive worker completion and Stop.
            deadline = time.monotonic() + timeout
        time.sleep(0.005)
    return True


def _report_error(message: str, *, hidden: bool) -> None:
    if sys.stderr is not None:
        print(f'Native desktop: {message}', file=sys.stderr)
    elif not hidden and sys.platform == 'win32':
        # A windowed launch has no stderr, including when the app DLL fails.
        user = ctypes.WinDLL('user32', use_last_error=True)
        user.MessageBoxW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_uint,
        ]
        user.MessageBoxW.restype = ctypes.c_int
        user.MessageBoxW(None, message, 'StrawberryMaus could not start', 0x10)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='StrawberryMaus native Windows editor')
    parser.add_argument('session', nargs='?', type=Path)
    parser.add_argument(
        '--hidden-smoke-test',
        action='store_true',
        help='Check hidden initialization and teardown without input or activation',
    )
    parser.add_argument(
        '--probe-report', type=Path, help='Write hidden-check results as JSON'
    )
    args = parser.parse_args(argv)
    if args.probe_report and not args.hidden_smoke_test:
        parser.error('--probe-report requires --hidden-smoke-test')
    report: dict[str, object] = {'success': False, 'input_dispatched': False}
    presenter: NativePresenter | None = None
    result = 1
    try:
        if sys.platform != 'win32':
            raise RuntimeError('The native Windows development entry requires Windows')
        backend, displays, unavailable = None, (), ''
        try:
            # Establish physical DPI coordinates before any HWND is created.
            backend = get_backend()
            displays = backend.displays()
        except (NativeError, ImportError) as error:
            unavailable = str(error)
            if args.hidden_smoke_test:
                raise
        app = QCoreApplication.instance() or QCoreApplication([sys.argv[0]])
        app.setApplicationName('StrawberryMaus')
        app.setOrganizationName('MIVIM')
        recovery = (
            Path(
                QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.AppLocalDataLocation
                )
            )
            / 'recovery'
        )
        controller = DesktopController(
            backend, displays, recovery, video_renderer_factory=NativeFrameRenderer
        )
        presenter = NativePresenter(controller)
        if args.session:
            try:
                controller.open(args.session)
            except (OSError, ValueError) as error:
                if args.hidden_smoke_test:
                    raise
                presenter.show_error(str(error))
        if unavailable:
            presenter.show_error(unavailable)
        recoverable = sum(1 for _ in recovery.glob('*.maus-journal'))
        if recoverable:
            presenter.notify(
                f'{recoverable} recovery recordings available · '
                'File → Recover recording'
            )
        if args.hidden_smoke_test:
            native = presenter.bridge.diagnostics()
            if native.windows_visible or native.sticky_failure:
                raise RuntimeError('Hidden native initialization failed')
            if any(
                name in sys.modules for name in ('PySide6.QtGui', 'PySide6.QtWidgets')
            ):
                raise RuntimeError(
                    'Native launch imported a GUI toolkit outside QtCore'
                )
            report.update(
                process_id=native.process_id,
                document_token=native.document_token,
                view_revision=native.view_revision,
                owned_raster_bytes=native.owned_raster_bytes,
                display_count=len(displays),
                windows_visible=False,
                qt_gui_imported=False,
            )
            QTimer.singleShot(200, presenter.close_resources)
        else:
            presenter.show()
        result = app.exec()
        if presenter.error and args.hidden_smoke_test:
            raise RuntimeError(presenter.error)
        if not presenter.closed:
            raise RuntimeError('Application dispatcher exited before native cleanup')
    except Exception as error:
        result = 1
        report['error'] = str(error)
    finally:
        try:
            complete = presenter is None or _finish(presenter)
            report['cleanup_complete'] = complete
            if not complete:
                result = 1
                report['cleanup_error'] = (
                    presenter.error if presenter else 'Native cleanup incomplete'
                )
        except Exception as error:
            result = 1
            report['cleanup_complete'] = False
            report['cleanup_error'] = str(error)
        report['success'] = result == 0 and report['cleanup_complete'] is True
        if args.probe_report:
            try:
                args.probe_report.parent.mkdir(parents=True, exist_ok=True)
                args.probe_report.write_text(
                    json.dumps(report, indent=2) + '\n', encoding='utf-8'
                )
            except OSError as error:
                result = 1
                report['report_error'] = str(error)
    for key in ('error', 'cleanup_error', 'report_error'):
        if report.get(key):
            _report_error(str(report[key]), hidden=args.hidden_smoke_test)
    return result


if __name__ == '__main__':
    raise SystemExit(main())
