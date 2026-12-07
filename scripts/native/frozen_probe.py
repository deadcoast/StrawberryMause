"""PyInstaller diagnostic hook: verify the real packaged DLL without opening UI."""

import json
import sys
from pathlib import Path

if len(sys.argv) == 4 and sys.argv[1] == '--native-video-check':
    try:
        from maus.application.storage import load_session
        from maus.application.video import VideoOptions, export_video
        from maus.ui.windows.video import NativeFrameRenderer

        target = Path(sys.argv[3]).with_suffix('.mp4')
        result = export_video(
            load_session(Path(sys.argv[2])),
            target,
            VideoOptions(320, 180, 10),
            renderer_factory=NativeFrameRenderer,
        )
        if any(name in sys.modules for name in ('PySide6.QtGui', 'PySide6.QtWidgets')):
            raise RuntimeError('Native video imported a forbidden Qt GUI module')
        if result.notification_error:
            raise RuntimeError(result.notification_error)
        video = {
            'success': True,
            'frames': result.frames,
            'bytes': target.stat().st_size,
            'qt_gui_imported': False,
            'native_windows_created': False,
            'input_dispatched': False,
        }
    except Exception as error:
        Path(sys.argv[3]).write_text(
            json.dumps({'success': False, 'error': f'{type(error).__name__}: {error}'}),
            encoding='utf-8',
        )
        raise SystemExit(1) from None
    Path(sys.argv[3]).write_text(json.dumps(video), encoding='utf-8')
    raise SystemExit(0)

if len(sys.argv) == 3 and sys.argv[1] == '--native-library-check':
    from maus.ui.windows.loader import load_native, verify_artifact

    try:
        library = load_native()
        directory = Path(str(library._name)).resolve().parent
        data = verify_artifact(directory)
    except Exception as error:
        # An uncaught error in a windowed PyInstaller entry opens a modal error
        # dialog. Diagnostic automation gets a truthful file and nonzero exit.
        Path(sys.argv[2]).write_text(
            json.dumps({'error': f'{type(error).__name__}: {error}'}), encoding='utf-8'
        )
        raise SystemExit(1) from None
    Path(sys.argv[2]).write_text(
        json.dumps(
            {
                'dll_path': str(directory / 'maus_host.dll'),
                'dll_sha256': data['dll_sha256'],
                'source_fingerprint': data['source_fingerprint'],
                'abi_version': data['abi_version'],
                'native_windows_created': False,
            }
        ),
        encoding='utf-8',
    )
    raise SystemExit(0)
