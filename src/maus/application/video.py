"""Local MP4 mouse visualization on a reference canvas, without desktop footage.

An injected renderer owns its resources on the caller's worker thread. The
compatibility Qt renderer is loaded lazily and requires a QGuiApplication;
native Windows renderers work under QCoreApplication without loading QtGui.
FFmpeg comes from the declared imageio-ffmpeg distribution; no runtime download.
Frames sample recorded positions without invented interpolation. The final frame
includes the endpoint: duration is rounded up by at most one frame, with endpoint
placement quantized by less than a frame. Short presses remain visible as rings.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event as StopEvent
from threading import Thread
from typing import TYPE_CHECKING, Protocol

import imageio_ffmpeg

from maus.domain.session import MausDataMap

if TYPE_CHECKING:
    from maus.application.video_qt import VideoRenderer as VideoRenderer


def __getattr__(name: str) -> object:
    # Preserve the public import without loading QtGui when only the encoding
    # service/types are needed by the native frontend.
    if name == 'VideoRenderer':
        from maus.application.video_qt import VideoRenderer

        return VideoRenderer
    raise AttributeError(name)


class VideoExportError(RuntimeError):
    """The encoder or decoder failed; the destination was not published."""

    cleanup_errors: tuple[str, ...] = ()


class VideoCancelled(VideoExportError):
    """Export was cancelled before publication."""


@dataclass(frozen=True, slots=True)
class VideoOptions:
    """Canvas dimensions span normalized 0..1; match source aspect if desired."""

    width: int = 1280
    height: int = 720
    fps: int = 30

    def __post_init__(self) -> None:
        for value, name in ((self.width, 'width'), (self.height, 'height')):
            if type(value) is not int or not 16 <= value <= 4096 or value % 2:
                raise ValueError(f'Video {name} must be even and in 16..4096')
        if type(self.fps) is not int or not 1 <= self.fps <= 120:
            raise ValueError('Video fps must be an integer in 1..120')


@dataclass(frozen=True, slots=True)
class VideoProgress:
    phase: str
    frames_written: int
    total_frames: int


_DEFAULT_OPTIONS = VideoOptions()


@dataclass(frozen=True, slots=True)
class VideoResult:
    path: Path
    width: int
    height: int
    fps: int
    frames: int
    duration_ms: float
    notification_error: str | None = None


@dataclass(frozen=True, slots=True)
class RgbFrame:
    """Owned, top-down RGB8 pixels with an explicit positive row stride.

    The buffer remains valid until the next render/close call. Padding is
    excluded from the encoder stream; dimensions and buffer bounds are checked
    before any pixels are written. Native RGBA renderers request RGB8 copy-out.
    """

    width: int
    height: int
    stride: int
    pixels: bytes | bytearray | memoryview

    def rows(self, options: VideoOptions) -> Iterator[memoryview]:
        if (
            type(self.width) is not int
            or type(self.height) is not int
            or (self.width, self.height) != (options.width, options.height)
        ):
            raise VideoExportError('Renderer frame dimensions do not match the video')
        row_bytes = self.width * 3
        if type(self.stride) is not int or self.stride < row_bytes:
            raise VideoExportError('Renderer frame stride is smaller than an RGB row')
        try:
            pixels = memoryview(self.pixels).cast('B')
        except (TypeError, ValueError) as error:
            raise VideoExportError(
                'Renderer frame is not a contiguous buffer'
            ) from error
        if pixels.nbytes != self.stride * self.height:
            raise VideoExportError(
                'Renderer frame buffer length does not match its stride'
            )
        if self.stride == row_bytes:
            yield pixels
        else:
            for row in range(self.height):
                offset = row * self.stride
                yield pixels[offset : offset + row_bytes]


class FrameRenderer(Protocol):
    """Create, render and close on the same export worker; never share handles."""

    def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame: ...

    def close(self) -> None: ...


RendererFactory = Callable[[MausDataMap, VideoOptions], FrameRenderer]


def _check_stop(stop: StopEvent) -> None:
    if stop.is_set():
        raise VideoCancelled('Video export cancelled; destination unchanged')


@contextmanager
def _process(
    command: list[str], stop: StopEvent, log: int, *, reading: bool = False
) -> Iterator[subprocess.Popen[bytes]]:
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    finished = StopEvent()
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL if reading else subprocess.PIPE,
        stdout=subprocess.PIPE if reading else subprocess.DEVNULL,
        stderr=log,
        creationflags=flags,
    )

    def cancel_watch() -> None:
        while not finished.wait(0.05):
            if stop.is_set():
                try:
                    process.kill()
                except OSError:
                    pass
                return

    watcher: Thread | None = None
    watcher_started = False
    failure: BaseException | None = None
    try:
        watcher = Thread(target=cancel_watch, name='maus-video-cancel', daemon=True)
        watcher.start()
        watcher_started = True
        yield process
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
        except Exception as cleanup_error:
            if failure is not None:
                # The desktop reports str(error); implicit exception context
                # alone would hide the original failure from that report.
                detail = (
                    f'Encoder cleanup also failed '
                    f'({type(cleanup_error).__name__}: {cleanup_error})'
                )
                combined = VideoExportError(
                    f'{type(failure).__name__}: {failure}; encoder cleanup also '
                    f'failed ({type(cleanup_error).__name__}: {cleanup_error})'
                )
                combined.cleanup_errors = (
                    failure.cleanup_errors
                    if isinstance(failure, VideoExportError)
                    else ()
                ) + (detail,)
                raise combined from failure
            raise
        finally:
            # A watcher startup or process-reaping failure cannot relinquish
            # the pipes or leave the cancellation thread polling indefinitely.
            finished.set()
            try:
                if watcher is not None and (watcher_started or watcher.is_alive()):
                    watcher.join(timeout=1)
            finally:
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass


def _decode_check(executable: str, path: Path, total: int, stop: StopEvent) -> None:
    _check_stop(stop)
    command = [
        executable,
        '-hide_banner',
        '-loglevel',
        'error',
        '-xerror',
        '-protocol_whitelist',
        'file,pipe',
        '-i',
        str(path),
        '-map',
        '0:v:0',
        '-f',
        'framemd5',
        '-',
    ]
    with (
        tempfile.TemporaryFile() as log,
        _process(command, stop, log.fileno(), reading=True) as process,
    ):
        assert process.stdout is not None
        count = 0
        for line in process.stdout:
            _check_stop(stop)
            if line.strip() and not line.startswith(b'#'):
                count += 1
        _check_stop(stop)
        if process.wait(timeout=30) != 0 or count != total:
            raise VideoExportError(
                f'FFmpeg verification failed: decoded {count} of {total} frames'
            )


def export_video(
    session: MausDataMap,
    path: Path,
    options: VideoOptions = _DEFAULT_OPTIONS,
    *,
    stop: StopEvent | None = None,
    on_progress: Callable[[VideoProgress], None] | None = None,
    renderer_factory: RendererFactory | None = None,
) -> VideoResult:
    """Encode, fully decode-check, then atomically replace the MP4 destination.

    Call on a worker; progress callbacks run on that worker and count submitted
    frames, never estimated elapsed time. The finalizing/verifying phases retain
    the submitted count. Cancellation interrupts blocked encoder/decoder pipes.
    Only final publication emits complete. A completion notification failure is
    returned in notification_error alongside the committed result; it cannot
    undo publication or turn a successful export into a failed export. Earlier
    callback failures abort publication. Source objects are never modified.
    """
    stopper = stop if stop is not None else StopEvent()
    _check_stop(stopper)
    session.__post_init__()
    options.__post_init__()
    target = path.resolve()
    if target.suffix.lower() != '.mp4':
        raise ValueError('Video output must have an .mp4 extension')
    total = session.header.duration * options.fps // 1000 + 1
    if total > 2**31 - 1:
        raise ValueError('Video exceeds the supported frame count')
    completed = 0

    def report(phase: str) -> None:
        if on_progress is not None:
            on_progress(VideoProgress(phase, completed, total))

    def report_frame(phase: str, count: int) -> None:
        nonlocal completed
        completed = count
        report(phase)

    temporary: Path | None = None
    try:
        with _cleanup_scope(
            lambda: (
                temporary.unlink(missing_ok=True) if temporary is not None else None
            ),
            'Temporary file cleanup',
        ):
            if renderer_factory is None:
                from maus.application.video_qt import VideoRenderer

                renderer_factory = VideoRenderer
            renderer = renderer_factory(session, options)
            # close() runs exactly once, before verification/publication, including
            # encoder, cancellation and progress-callback failures. A native cleanup
            # failure cannot be reported after replacing the user's previous file.
            with _renderer_scope(renderer):
                temporary = _encode(
                    renderer,
                    target,
                    options,
                    session.header.duration,
                    total,
                    stopper,
                    report_frame,
                )
            executable = imageio_ffmpeg.get_ffmpeg_exe()
            _check_stop(stopper)
            report('verifying')
            _decode_check(executable, temporary, total, stopper)
            with temporary.open('r+b') as encoded:
                if encoded.read(8)[4:8] != b'ftyp':
                    raise VideoExportError('FFmpeg did not produce an MP4 container')
                os.fsync(encoded.fileno())
            _check_stop(stopper)
            os.replace(temporary, target)
            temporary = None
    except VideoCancelled:
        raise
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        if stopper.is_set():
            failure = VideoCancelled(
                'Video export cancelled; destination unchanged '
                f'({type(error).__name__}: {error})'
            )
        else:
            failure = VideoExportError(f'Video encoder export failed: {error}')
        if isinstance(error, VideoExportError):
            failure.cleanup_errors = error.cleanup_errors
        raise failure from error
    notification_error = None
    try:
        report('complete')
    except Exception as error:
        notification_error = f'{type(error).__name__}: {error}'
    return VideoResult(
        target,
        options.width,
        options.height,
        options.fps,
        total,
        total * 1000 / options.fps,
        notification_error,
    )


@contextmanager
def _cleanup_scope(cleanup: Callable[[], None], description: str) -> Iterator[None]:
    """Run cleanup once without hiding the primary failure or cancellation."""
    failure: BaseException | None = None
    try:
        yield
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            cleanup()
        except Exception as cleanup_error:
            if failure is None:
                raise
            detail = (
                f'{description} also failed '
                f'({type(cleanup_error).__name__}: {cleanup_error})'
            )
            if not isinstance(failure, Exception):
                failure.add_note(detail)
            else:
                error_type = (
                    VideoCancelled
                    if isinstance(failure, VideoCancelled)
                    else VideoExportError
                )
                combined = error_type(f'{type(failure).__name__}: {failure}; {detail}')
                combined.cleanup_errors = (
                    failure.cleanup_errors
                    if isinstance(failure, VideoExportError)
                    else ()
                ) + (detail,)
                raise combined from failure


@contextmanager
def _renderer_scope(renderer: FrameRenderer) -> Iterator[FrameRenderer]:
    with _cleanup_scope(renderer.close, 'Renderer cleanup'):
        yield renderer


def _encode(
    renderer: FrameRenderer,
    target: Path,
    options: VideoOptions,
    duration: int,
    total: int,
    stopper: StopEvent,
    report: Callable[[str, int], None],
) -> Path:
    temporary: Path | None = None
    with _cleanup_scope(
        lambda: temporary.unlink(missing_ok=True) if temporary is not None else None,
        'Temporary file cleanup',
    ):
        executable = imageio_ffmpeg.get_ffmpeg_exe()
        with tempfile.NamedTemporaryFile(
            prefix=f'.{target.stem}-', suffix='.mp4', dir=target.parent, delete=False
        ) as output:
            temporary = Path(output.name)
        command = [
            executable,
            '-hide_banner',
            '-loglevel',
            'error',
            '-y',
            '-f',
            'rawvideo',
            '-pixel_format',
            'rgb24',
            '-video_size',
            f'{options.width}x{options.height}',
            '-framerate',
            str(options.fps),
            '-i',
            'pipe:0',
            '-an',
            '-c:v',
            'libx264',
            '-preset',
            'veryfast',
            '-crf',
            '18',
            '-pix_fmt',
            'yuv420p',
            '-threads',
            '2',
            '-movflags',
            '+faststart',
            '-metadata',
            'comment=Mouse activity on a reference canvas; no desktop footage',
            '-f',
            'mp4',
            str(temporary),
        ]
        with (
            tempfile.TemporaryFile() as log,
            _process(command, stopper, log.fileno()) as process,
        ):
            assert process.stdin is not None
            report('encoding', 0)
            for index in range(total):
                _check_stop(stopper)
                timestamp = (
                    duration if index == total - 1 else index * 1000 // options.fps
                )
                frame = renderer.render(timestamp, stop=stopper)
                for pixels in frame.rows(options):
                    _check_stop(stopper)
                    process.stdin.write(pixels)
                report('encoding', index + 1)
            process.stdin.close()
            report('finalizing', total)
            _check_stop(stopper)
            if process.wait(timeout=30) != 0:
                log.seek(0)
                raise VideoExportError(
                    'FFmpeg encoder failed: ' + log.read(4096).decode(errors='replace')
                )
        result = temporary
        temporary = None
        return result
