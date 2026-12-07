"""Real FFmpeg encode/decode proof; no desktop footage or native input capture."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event as StopEvent

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import imageio_ffmpeg
import pytest
from PySide6.QtGui import QImage, QRawFont
from PySide6.QtWidgets import QApplication

from maus.application.video import (
    VideoCancelled,
    VideoExportError,
    VideoOptions,
    VideoProgress,
    VideoRenderer,
    export_video,
)
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata


@pytest.fixture(scope='module', autouse=True)
def app() -> QApplication:
    application = QApplication.instance() or QApplication([])
    assert isinstance(application, QApplication)
    return application


@pytest.fixture
def session() -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14', 1000, (1920, 1080)),
        (
            Event('a', 0, Grid(0.25, 0.5), Action('move', 'left', ())),
            Event('b', 100, Grid(0.25, 0.5), Action('click', 'left', ('ctrl',))),
            Event('c', 500, Grid(0.75, 0.5), Action('drag', 'left', ('ctrl',))),
            Event('d', 1000, Grid(0.75, 0.5), Action('release', 'left', ())),
        ),
        Metadata((), '', 'test'),
    )


def test_real_mp4_decodes_exact_frames_dimensions_duration_and_overlay(
    tmp_path: Path, session: MausDataMap
) -> None:
    original = session.to_json()
    path = tmp_path / 'mouse.mp4'
    progress: list[VideoProgress] = []
    result = export_video(
        session, path, VideoOptions(320, 180, 10), on_progress=progress.append
    )
    assert result.frames == 11 and result.duration_ms == 1100
    assert path.read_bytes()[4:8] == b'ftyp'
    decoder = imageio_ffmpeg.read_frames(str(path), pix_fmt='rgb24')
    metadata = next(decoder)
    frames = list(decoder)
    assert metadata['size'] == (320, 180)
    assert metadata['codec'] == 'h264'
    assert metadata['fps'] == 10
    assert metadata['duration'] == pytest.approx(1.1, abs=0.01)
    assert len(frames) == 11
    before = QImage(frames[0], 320, 180, 320 * 3, QImage.Format.Format_RGB888)
    after = QImage(frames[5], 320, 180, 320 * 3, QImage.Format.Format_RGB888)
    assert before.pixelColor(80, 90) != before.pixelColor(240, 90)
    assert after.pixelColor(240, 90) != before.pixelColor(240, 90)
    assert progress[-1].phase == 'complete'
    assert progress[-1].frames_written == progress[-1].total_frames == 11
    assert session.to_json() == original
    assert sorted(path.parent.iterdir()) == [path]


def test_cancel_preserves_existing_destination_and_cleans_temporary_files(
    tmp_path: Path, session: MausDataMap
) -> None:
    path = tmp_path / 'existing.mp4'
    path.write_bytes(b'previous output')
    stop = StopEvent()

    def progress(value: VideoProgress) -> None:
        if value.phase == 'encoding' and value.frames_written == 2:
            stop.set()

    with pytest.raises(VideoCancelled):
        export_video(
            session,
            path,
            VideoOptions(320, 180, 10),
            stop=stop,
            on_progress=progress,
        )
    assert path.read_bytes() == b'previous output'
    assert list(tmp_path.iterdir()) == [path]


def test_encoder_failure_preserves_destination(
    tmp_path: Path, session: MausDataMap, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / 'existing.mp4'
    path.write_bytes(b'old')
    monkeypatch.setenv('IMAGEIO_FFMPEG_EXE', str(tmp_path / 'missing-encoder'))
    with pytest.raises(VideoExportError, match='encoder|FFmpeg'):
        export_video(session, path, VideoOptions(320, 180, 10))
    assert path.read_bytes() == b'old'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    'values',
    [(319, 180, 30), (320, 0, 30), (320, 180, 0), (320, 180, 120.5), (8192, 180, 30)],
)
def test_invalid_dimensions_or_frame_rate_rejected(values: tuple[int, ...]) -> None:
    with pytest.raises(ValueError):
        VideoOptions(*values)


def test_zero_duration_exports_one_real_frame(tmp_path: Path) -> None:
    session = MausDataMap(Header('1.0', 'now', 0, (100, 100)), (), Metadata((), '', ''))
    result = export_video(session, tmp_path / 'empty.mp4', VideoOptions(160, 90, 20))
    assert result.frames == 1 and result.duration_ms == 50


def test_reference_canvas_scales_normalized_endpoints(session: MausDataMap) -> None:
    renderer = VideoRenderer(session, VideoOptions(640, 360, 30))
    image = renderer.frame(500)
    assert image.width() == 640 and image.height() == 360
    assert image.pixelColor(480, 180).red() > 180
    with pytest.raises(ValueError, match='nondecreasing'):
        renderer.frame(100)


def test_reference_captions_use_real_latin_glyphs(session: MausDataMap) -> None:
    renderer = VideoRenderer(session, VideoOptions(640, 360, 30))
    assert QRawFont.fromFont(renderer._font).supportsCharacter('A')


def test_non_mp4_extension_cannot_replace_source(
    tmp_path: Path, session: MausDataMap
) -> None:
    path = tmp_path / 'session.maus'
    path.write_text(session.to_json())
    with pytest.raises(ValueError, match='mp4'):
        export_video(session, path)
    assert MausDataMap.from_json(path.read_text()) == session


@pytest.mark.parametrize('phase', ['finalizing', 'verifying'])
def test_cancel_after_encoding_still_preserves_destination(
    tmp_path: Path, session: MausDataMap, phase: str
) -> None:
    path = tmp_path / 'existing.mp4'
    path.write_bytes(b'old video')
    stop = StopEvent()

    def progress(value: VideoProgress) -> None:
        if value.phase == phase:
            stop.set()

    with pytest.raises(VideoCancelled):
        export_video(
            session,
            path,
            VideoOptions(160, 90, 10),
            stop=stop,
            on_progress=progress,
        )
    assert path.read_bytes() == b'old video'
    assert list(tmp_path.iterdir()) == [path]


def test_worker_thread_and_padded_rgb_rows_encode_correctly(
    tmp_path: Path, session: MausDataMap
) -> None:
    path = tmp_path / 'worker.mp4'
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(
            export_video, session, path, VideoOptions(162, 90, 7)
        ).result(timeout=15)
    assert result.frames == 8
    decoder = imageio_ffmpeg.read_frames(str(path), pix_fmt='rgb24')
    assert next(decoder)['size'] == (162, 90)
    assert len(list(decoder)) == 8


def test_progress_callback_failure_cleans_up_before_publication(
    tmp_path: Path, session: MausDataMap
) -> None:
    path = tmp_path / 'failed.mp4'

    def progress(value: VideoProgress) -> None:
        raise ValueError('caller callback failed')

    with pytest.raises(ValueError, match='callback failed'):
        export_video(session, path, VideoOptions(160, 90, 10), on_progress=progress)
    assert not list(tmp_path.iterdir())
