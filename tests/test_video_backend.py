"""Renderer injection preserves real encoding without loading a GUI toolkit."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event as StopEvent
from types import SimpleNamespace

import pytest

from maus.application import video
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


@pytest.mark.parametrize(
    'failure',
    ['construct', 'start', 'started-interrupt', 'kill', 'wait', 'construct-kill'],
)
def test_process_cleanup_covers_watcher_and_reaping_failures(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """No external process or thread runs; acquired pipes must always close."""
    calls: list[str] = []
    finished = StopEvent()

    class Process:
        stdin = io.BytesIO()
        stdout = io.BytesIO()

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            calls.append('kill')
            if failure in ('kill', 'construct-kill'):
                raise OSError('kill failed')

        def wait(self, timeout: float) -> int:
            calls.append('wait')
            if failure == 'wait':
                raise subprocess.TimeoutExpired('fake encoder', timeout)
            return 0

    process = Process()

    class Watcher:
        def __init__(
            self, *, target: Callable[[], None], name: str, daemon: bool
        ) -> None:
            self.started = False
            if failure in ('construct', 'construct-kill'):
                raise RuntimeError('construct failed')

        def start(self) -> None:
            if failure == 'start':
                raise RuntimeError('start failed')
            self.started = True
            calls.append('started')
            if failure == 'started-interrupt':
                raise KeyboardInterrupt('interrupt after start')

        def is_alive(self) -> bool:
            return self.started

        def join(self, timeout: float) -> None:
            assert finished.is_set()
            calls.append('joined')

    monkeypatch.setattr(video, 'StopEvent', lambda: finished)
    monkeypatch.setattr(video.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(video, 'Thread', Watcher)
    with pytest.raises(
        (RuntimeError, OSError, subprocess.TimeoutExpired, KeyboardInterrupt)
    ) as error:
        with video._process(['inert encoder'], StopEvent(), -1):
            calls.append('body')
    assert process.stdin.closed and process.stdout.closed
    assert finished.is_set()
    assert 'kill' in calls
    if failure == 'construct-kill':
        assert 'construct failed' in str(error.value)
        assert 'kill failed' in str(error.value)
        assert 'body' not in calls and 'joined' not in calls
    elif failure in ('construct', 'start'):
        assert 'body' not in calls and 'joined' not in calls
        assert 'wait' in calls
    elif failure == 'started-interrupt':
        assert 'body' not in calls and 'joined' in calls
    else:
        assert 'body' in calls and 'joined' in calls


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


@pytest.fixture
def inert_encoder_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the media service without running a renderer or encoder binary."""

    @contextmanager
    def process(*args: object, **kwargs: object) -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(stdin=io.BytesIO(), wait=lambda timeout: 0)

    monkeypatch.setattr(video, '_process', process)
    monkeypatch.setattr(video.imageio_ffmpeg, 'get_ffmpeg_exe', lambda: 'inert encoder')


@pytest.mark.parametrize('cleanup', ['staging', 'renderer'])
@pytest.mark.parametrize('cancelled', [False, True])
def test_render_failure_remains_visible_when_cleanup_also_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inert_encoder_process: None,
    cleanup: str,
    cancelled: bool,
) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    closed: list[bool] = []
    unlink_file = Path.unlink

    class BrokenRenderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            if cancelled:
                stop.set()
                video._check_stop(stop)
            raise RuntimeError('frame rendering failed')

        def close(self) -> None:
            closed.append(True)
            if cleanup == 'renderer':
                raise RuntimeError('renderer cleanup failed')

    def fail_cleanup(path: Path, *, missing_ok: bool = False) -> None:
        if path.parent == tmp_path and path != target:
            raise PermissionError('staging cleanup failed')
        unlink_file(path, missing_ok=missing_ok)

    if cleanup == 'staging':
        monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    with pytest.raises(VideoExportError) as error:
        export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            renderer_factory=BrokenRenderer,
        )
    assert target.read_bytes() == b'old output'
    assert closed == [True]
    if cancelled:
        assert isinstance(error.value, VideoCancelled)
        assert 'cancelled' in str(error.value)
    else:
        assert 'frame rendering failed' in str(error.value)
    assert f'{cleanup} cleanup failed' in str(error.value)


@pytest.mark.parametrize('cancelled', [False, True])
def test_verification_failure_survives_staging_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inert_encoder_process: None,
    cancelled: bool,
) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    staged = tmp_path / '.staged.mp4'
    staged.write_bytes(b'0000ftyp')
    closed: list[bool] = []
    stop = StopEvent()
    unlink_file = Path.unlink

    class Renderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            raise AssertionError('Encoding is injected for this verification test')

        def close(self) -> None:
            closed.append(True)

    def fail_verification(*args: object) -> None:
        if cancelled:
            stop.set()
            video._check_stop(stop)
        raise VideoExportError('decoded frame verification failed')

    def fail_cleanup(path: Path, *, missing_ok: bool = False) -> None:
        if path == staged:
            raise PermissionError('staging cleanup failed')
        unlink_file(path, missing_ok=missing_ok)

    monkeypatch.setattr(video, '_encode', lambda *args: staged)
    monkeypatch.setattr(video, '_decode_check', fail_verification)
    monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    with pytest.raises((VideoExportError, OSError)) as error:
        export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            stop=stop,
            renderer_factory=Renderer,
        )
    assert target.read_bytes() == b'old output'
    assert closed == [True]
    if cancelled:
        assert isinstance(error.value, VideoCancelled)
    else:
        assert 'decoded frame verification failed' in str(error.value)
    assert 'staging cleanup failed' in str(error.value)


def test_cancelled_encoder_pipe_error_keeps_staging_cleanup_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inert_encoder_process: None,
) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    stop = StopEvent()
    closed: list[bool] = []
    unlink_file = Path.unlink

    class Pipe(io.BytesIO):
        def write(self, pixels: object) -> int:
            stop.set()
            raise BrokenPipeError('encoder pipe closed')

    @contextmanager
    def process(*args: object, **kwargs: object) -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(stdin=Pipe(), wait=lambda timeout: 0)

    class Renderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            return RgbFrame(16, 16, 48, bytes(48 * 16))

        def close(self) -> None:
            closed.append(True)

    def fail_cleanup(path: Path, *, missing_ok: bool = False) -> None:
        if path.parent == tmp_path and path != target:
            raise PermissionError('staging cleanup failed')
        unlink_file(path, missing_ok=missing_ok)

    monkeypatch.setattr(video, '_process', process)
    monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    with pytest.raises(VideoCancelled) as error:
        export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            stop=stop,
            renderer_factory=Renderer,
        )
    assert target.read_bytes() == b'old output'
    assert closed == [True]
    assert 'encoder pipe closed' in str(error.value)
    assert 'staging cleanup failed' in str(error.value)


def test_renderer_cleanup_preserves_base_exception_and_adds_diagnostic() -> None:
    closed: list[bool] = []

    class Renderer:
        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            raise AssertionError('This test only exercises resource ownership')

        def close(self) -> None:
            closed.append(True)
            raise RuntimeError('renderer cleanup failed')

    primary = KeyboardInterrupt('interrupted rendering')
    with pytest.raises(KeyboardInterrupt) as error:
        with video._renderer_scope(Renderer()):
            raise primary
    assert error.value is primary
    assert closed == [True]
    assert 'renderer cleanup failed' in '\n'.join(primary.__notes__)


@pytest.mark.parametrize('close_failure', [False, True])
def test_inert_video_publication_owns_staging_until_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inert_encoder_process: None,
    close_failure: bool,
) -> None:
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    staged = tmp_path / '.staged.mp4'
    staged.write_bytes(b'0000ftyp')
    closed: list[bool] = []
    phases: list[str] = []
    replace_file = video.os.replace

    class Renderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            raise AssertionError('Encoding is injected for this publication test')

        def close(self) -> None:
            closed.append(True)
            if close_failure:
                raise RuntimeError('renderer cleanup failed')

    def replace_and_reuse(source: Path, destination: Path) -> None:
        assert closed == [True]
        replace_file(source, destination)
        source.write_bytes(b'later owner')

    monkeypatch.setattr(video, '_encode', lambda *args: staged)
    monkeypatch.setattr(video, '_decode_check', lambda *args: None)
    monkeypatch.setattr(video.os, 'replace', replace_and_reuse)

    def export() -> video.VideoResult:
        return export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            renderer_factory=Renderer,
            on_progress=lambda progress: phases.append(progress.phase),
        )

    if close_failure:
        with pytest.raises(VideoExportError, match='renderer cleanup failed'):
            export()
        assert target.read_bytes() == b'old output'
        assert not staged.exists() and not phases
    else:
        assert export().path == target
        assert target.read_bytes() == b'0000ftyp'
        assert staged.read_bytes() == b'later owner'
        assert phases == ['verifying', 'complete']
    assert closed == [True]


@pytest.mark.parametrize('primary', ['cancelled', 'pipe'])
@pytest.mark.parametrize('cleanup', ['kill', 'wait'])
def test_cancelled_process_cleanup_detail_survives_full_export_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    primary: str,
    cleanup: str,
) -> None:
    """Run the actual process scope with inert process/thread leaves only."""
    target = tmp_path / 'previous.mp4'
    target.write_bytes(b'old output')
    stop, finished = StopEvent(), StopEvent()
    closed: list[bool] = []
    joined: list[bool] = []

    class Pipe(io.BytesIO):
        def write(self, pixels: object) -> int:
            stop.set()
            raise BrokenPipeError('cancelled encoder pipe broke')

    class Process:
        stdin = Pipe()
        stdout = None

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            if cleanup == 'kill':
                raise OSError('encoder kill failed')

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired('inert encoder', timeout)

    process = Process()

    class Watcher:
        def __init__(
            self, *, target: Callable[[], None], name: str, daemon: bool
        ) -> None:
            self.started = False

        def start(self) -> None:
            self.started = True

        def is_alive(self) -> bool:
            return self.started

        def join(self, timeout: float) -> None:
            assert finished.is_set()
            joined.append(True)

    class Renderer:
        def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
            pass

        def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
            if primary == 'cancelled':
                stop.set()
                video._check_stop(stop)
            return RgbFrame(16, 16, 48, bytes(48 * 16))

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(video, 'StopEvent', lambda: finished)
    monkeypatch.setattr(video, 'Thread', Watcher)
    monkeypatch.setattr(video.subprocess, 'Popen', lambda *args, **kwargs: process)
    monkeypatch.setattr(video.imageio_ffmpeg, 'get_ffmpeg_exe', lambda: 'inert encoder')
    with pytest.raises(VideoCancelled) as error:
        export_video(
            empty_session(),
            target,
            VideoOptions(16, 16, 1),
            stop=stop,
            renderer_factory=Renderer,
        )
    assert closed == [True] and joined == [True]
    assert process.stdin.closed and finished.is_set()
    assert target.read_bytes() == b'old output'
    assert list(tmp_path.iterdir()) == [target]
    assert len(error.value.cleanup_errors) == 1
    detail = error.value.cleanup_errors[0]
    assert 'Encoder cleanup also failed' in detail
    assert ('encoder kill failed' if cleanup == 'kill' else 'timed out') in detail
    assert detail.lower() in str(error.value).lower()
    assert (
        'destination unchanged'
        if primary == 'cancelled'
        else 'cancelled encoder pipe broke'
    ) in str(error.value)
