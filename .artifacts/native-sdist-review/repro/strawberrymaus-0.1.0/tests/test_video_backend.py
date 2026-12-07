"""Renderer injection preserves real encoding without loading a GUI toolkit."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from threading import Event as StopEvent

import pytest

from maus.application.controller import empty_session
from maus.application.video import (
    RgbFrame,
    VideoCancelled,
    VideoExportError,
    VideoOptions,
    VideoProgress,
    export_video,
)
from maus.domain.session import MausDataMap


def test_qtcore_worker_export_uses_injected_rgb_renderer(tmp_path: Path) -> None:
    script = r"""
import sys
from pathlib import Path
from threading import get_ident

import imageio_ffmpeg
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
from maus.application.controller import DesktopController
from maus.application.video import RgbFrame, VideoOptions

app = QCoreApplication([])
root = Path(sys.argv[1])
owner = get_ident()
calls = []

class Renderer:
    def __init__(self, session, options):
        self.options = options
        self.worker = get_ident()
        assert self.worker != owner
        calls.append('create')

    def render(self, timestamp_ms, *, stop):
        assert get_ident() == self.worker
        assert not stop.is_set()
        calls.append(timestamp_ms)
        row = bytes([220, 40, 30]) * self.options.width + b'\x00\xff'
        return RgbFrame(self.options.width, self.options.height,
                        len(row), row * self.options.height)

    def close(self):
        assert get_ident() == self.worker
        calls.append('close')

controller = DesktopController(None, (), root / 'recovery',
                               video_renderer_factory=Renderer)
loop = QEventLoop()
errors = []
controller.errorOccurred.connect(errors.append)
controller.stateChanged.connect(lambda state, message:
                                loop.quit() if state == 'idle' else None)
timeout = QTimer()
timeout.setSingleShot(True)
timeout.timeout.connect(loop.quit)
timeout.start(15000)
controller.export_video(root / 'native.mp4', VideoOptions(162, 90, 7))
loop.exec()
assert controller.shutdown()
assert not errors, errors
assert controller.state == 'idle'
assert calls == ['create', 0, 'close'], calls
frames = imageio_ffmpeg.read_frames(str(root / 'native.mp4'), pix_fmt='rgb24')
assert next(frames)['size'] == (162, 90)
pixels = list(frames)
assert len(pixels) == 1
assert pixels[0][0] > 180 and pixels[0][1] < 70
assert pixels[0][-3] > 180 and pixels[0][-2] < 70
assert 'PySide6.QtGui' not in sys.modules
assert 'PySide6.QtWidgets' not in sys.modules
"""
    environment = os.environ | {'PYTHONPATH': str(Path('src').resolve())}
    result = subprocess.run(
        [sys.executable, '-c', script, str(tmp_path)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_renderer_failure_closes_before_publication(tmp_path: Path) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    closed: list[bool] = []

    class InvalidRenderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            self.options = options

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            # Undersized native copy must never be sent as a successful frame.
            return RgbFrame(self.options.width, self.options.height, 1, b'x')

        def close(self) -> None:
            closed.append(True)

    with pytest.raises(VideoExportError, match='stride|frame'):
        export_video(empty_session(), target, renderer_factory=InvalidRenderer)
    assert closed == [True]
    assert target.read_bytes() == b'old output'
    assert list(tmp_path.iterdir()) == [target]


def test_renderer_close_failure_does_not_publish(tmp_path: Path) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    closed: list[bool] = []

    class CloseFailure:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            self.options = options

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            options = self.options
            return RgbFrame(
                options.width,
                options.height,
                options.width * 3,
                bytes(options.width * options.height * 3),
            )

        def close(self) -> None:
            closed.append(True)
            raise RuntimeError('native renderer cleanup failed')

    with pytest.raises(VideoExportError, match='cleanup failed'):
        export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            renderer_factory=CloseFailure,
        )
    assert closed == [True]
    assert target.read_bytes() == b'old output'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('phase', ['encoding', 'finalizing', 'verifying'])
def test_cancel_injected_renderer_closes_on_worker_and_keeps_file(
    tmp_path: Path,
    phase: str,
) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    stop = StopEvent()
    closed: list[bool] = []

    class Renderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            self.options = options

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            options = self.options
            return RgbFrame(
                options.width,
                options.height,
                options.width * 3,
                bytes(options.width * options.height * 3),
            )

        def close(self) -> None:
            closed.append(True)

    def progress(value: VideoProgress) -> None:
        if value.phase == phase:
            stop.set()

    with pytest.raises(VideoCancelled):
        export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            renderer_factory=Renderer,
            on_progress=progress,
            stop=stop,
        )
    assert closed == [True]
    assert target.read_bytes() == b'old output'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    'frame',
    [
        RgbFrame(16, 18, 48, bytes(48 * 18)),
        RgbFrame(16, 16, 48, bytes(48 * 16 - 1)),
        RgbFrame(16, 16, 48, bytes(48 * 16 + 1)),
        RgbFrame(16, 16, -48, bytes(48 * 16)),
        RgbFrame(16, 16, 48, memoryview(bytes(48 * 32))[::2]),
    ],
)
def test_renderer_buffer_contract_rejects_malformed_native_frames(
    frame: RgbFrame,
) -> None:
    with pytest.raises(VideoExportError):
        list(frame.rows(VideoOptions(16, 16, 1)))


def test_completion_notification_failure_reports_committed_video(
    tmp_path: Path,
) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')

    class Renderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            return RgbFrame(16, 16, 48, bytes(48 * 16))

        def close(self) -> None:
            pass

    def progress(value: VideoProgress) -> None:
        if value.phase == 'complete':
            raise ValueError('completion callback failed')

    result = export_video(
        empty_session(),
        target,
        VideoOptions(16, 16, 1),
        renderer_factory=Renderer,
        on_progress=progress,
    )
    assert result.path == target
    assert result.notification_error == 'ValueError: completion callback failed'
    assert target.read_bytes()[4:8] == b'ftyp'
    assert list(tmp_path.iterdir()) == [target]
