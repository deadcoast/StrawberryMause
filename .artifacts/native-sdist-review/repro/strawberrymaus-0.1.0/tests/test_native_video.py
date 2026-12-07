"""Real GDI+ to FFmpeg export under QtCore; no HWND or injected input."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_native_controller_video_without_qtgui(tmp_path: Path) -> None:
    library = Path(
        os.environ.get('MAUS_NATIVE_TEST_DLL', '.artifacts/native/frame.dll')
    ).resolve()
    if sys.platform != 'win32' or not library.is_file():
        pytest.skip('Build the native Windows renderer before its integration test')
    script = r"""
import ctypes as c
import sys
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
import imageio_ffmpeg
from maus.application.controller import DesktopController
from maus.application.video import VideoOptions
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.windows.video import NativeFrameRenderer

app = QCoreApplication([])
library = c.CDLL(sys.argv[1])
target = Path(sys.argv[2]) / 'native.mp4'
session = MausDataMap(Header('1.0', '2026-09-14', 1000, (1920, 1080)), (
    Event('a', 0, Grid(.25, .5), Action('move', 'left', ())),
    Event('b', 100, Grid(.25, .5), Action('click', 'left', ('ctrl',))),
    Event('c', 500, Grid(.75, .5), Action('drag', 'left', ('ctrl',))),
    Event('d', 1000, Grid(.75, .5), Action('release', 'left', ())),
), Metadata((), '', 'test'))
renderers = []
def factory(source, options):
    renderer = NativeFrameRenderer(source, options, library=library)
    renderers.append(renderer)
    return renderer

controller = DesktopController(None, (), target.parent / 'recovery',
                               video_renderer_factory=factory)
controller.editor.load(session)
loop = QEventLoop()
errors = []
controller.errorOccurred.connect(errors.append)
controller.stateChanged.connect(lambda state, message:
                                loop.quit() if state == 'idle' else None)
timer = QTimer()
timer.setSingleShot(True)
timer.timeout.connect(loop.quit)
timer.start(15000)
controller.export_video(target, VideoOptions(320, 180, 10))
loop.exec()
assert controller.shutdown()
assert not errors, errors
assert controller.state == 'idle'
assert len(renderers) == 1 and renderers[0].closed
decoder = imageio_ffmpeg.read_frames(str(target), pix_fmt='rgb24')
metadata = next(decoder)
frames = list(decoder)
assert metadata['size'] == (320, 180) and len(frames) == 11
def pixel(frame, x, y):
    offset = (y * 320 + x) * 3
    return frames[frame][offset:offset+3]
assert pixel(0, 80, 90)[1] > 180
assert pixel(5, 240, 90)[0] > 180 and pixel(5, 240, 90)[1] < 150
assert pixel(10, 240, 90)[1] > 180
assert controller.editor.session is session
assert 'PySide6.QtGui' not in sys.modules
assert 'PySide6.QtWidgets' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, '-c', script, str(library), str(tmp_path)],
        env=os.environ | {'PYTHONPATH': str(Path('src').resolve())},
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
