"""Compatibility Qt raster renderer, loaded only when explicitly requested."""

from __future__ import annotations

from itertools import chain, islice
from pathlib import Path
from threading import Event as StopEvent

from PySide6.QtCore import QPointF, QRectF, QStandardPaths, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
)

from maus.application.video import RgbFrame, VideoExportError, VideoOptions
from maus.application.video_scene import VideoScene, VideoSceneBuilder
from maus.domain.session import Event, MausDataMap


def _video_font() -> QFont:
    # The Windows offscreen plugin has no automatic system font database.
    # Qt's font database API is thread-safe; load installed fonts, never fetch.
    families = QFontDatabase.families(QFontDatabase.WritingSystem.Latin)
    if not families:
        for location in QStandardPaths.standardLocations(
            QStandardPaths.StandardLocation.FontsLocation
        ):
            root = Path(location)
            preferred = (root / name for name in ('segoeui.ttf', 'Arial.ttf'))
            candidates = chain(
                preferred,
                root.glob('*.ttf'),
                root.glob('*.ttc'),
                root.glob('*.otf'),
                root.glob('*/*.ttf'),
                root.glob('*/*/*.ttf'),
            )
            for path in islice(candidates, 256):
                if path.is_file() and QFontDatabase.addApplicationFont(str(path)) >= 0:
                    families = QFontDatabase.families(QFontDatabase.WritingSystem.Latin)
                    if families:
                        break
            if families:
                break
    if not families:
        raise VideoExportError(
            'No installed Latin font is available for video captions'
        )
    family = next(
        (
            name
            for name in ('Segoe UI', 'Arial', 'Helvetica', 'DejaVu Sans')
            if name in families
        ),
        families[0],
    )
    return QFont(family)


class VideoRenderer:
    """Forward-only renderer with at most 1024 trail and 64 ripple samples."""

    def __init__(self, session: MausDataMap, options: VideoOptions) -> None:
        if not isinstance(QGuiApplication.instance(), QGuiApplication):
            raise VideoExportError('Video rendering requires a QGuiApplication')
        self._font = _video_font()
        self.session = session
        self.options = options
        self._scenes = VideoSceneBuilder(session)

    def _point(self, event: Event) -> QPointF:
        return QPointF(
            min(self.options.width - 1, event.grid.x * self.options.width),
            min(self.options.height - 1, event.grid.y * self.options.height),
        )

    def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
        image = self.frame(timestamp_ms, stop=stop)
        return RgbFrame(
            image.width(),
            image.height(),
            image.bytesPerLine(),
            bytes(image.constBits()),
        )

    def close(self) -> None:
        """Frames are independent owned values; no native handle survives a render."""

    def frame(self, timestamp_ms: int, *, stop: StopEvent | None = None) -> QImage:
        scene = self._scenes.advance(timestamp_ms, stop=stop)
        image = QImage(
            self.options.width, self.options.height, QImage.Format.Format_RGB888
        )
        image.fill(QColor('#151820'))
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor('#2c3443'), 1))
            for step in range(1, 10):
                x = step * self.options.width / 10
                y = step * self.options.height / 10
                painter.drawLine(QPointF(x, 0), QPointF(x, self.options.height))
                painter.drawLine(QPointF(0, y), QPointF(self.options.width, y))
            painter.setPen(QPen(QColor('#4ecdc4'), 2))
            previous: Event | None = None
            for event in scene.trail:
                if previous is not None:
                    painter.drawLine(self._point(previous), self._point(event))
                previous = event
            for event in scene.rings:
                age = (timestamp_ms - event.time) / 350
                color = QColor('#ff6b6b')
                color.setAlpha(round(255 * (1 - age)))
                painter.setPen(QPen(color, 2))
                radius = 9 + age * 15
                painter.drawEllipse(self._point(event), radius, radius)
            if scene.last is not None:
                point = self._point(scene.last)
                color = QColor('#ff6b6b' if scene.held else '#f3f4f6')
                painter.setPen(QPen(color, 2))
                painter.setBrush(color)
                painter.drawEllipse(point, 4, 4)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(point, 8, 8)
                painter.drawLine(point + QPointF(-12, 0), point + QPointF(12, 0))
                painter.drawLine(point + QPointF(0, -12), point + QPointF(0, 12))
            self._labels(painter, scene)
        finally:
            painter.end()
        return image

    def _labels(self, painter: QPainter, scene: VideoScene) -> None:
        scale = max(0.5, min(self.options.width / 640, self.options.height / 360))
        font = QFont(self._font)
        font.setPixelSize(max(8, round(12 * scale)))
        painter.setFont(font)
        painter.setPen(QColor('#f3f4f6'))
        painter.drawText(
            QRectF(10, 5, self.options.width - 20, 25 * scale),
            Qt.AlignmentFlag.AlignLeft,
            scene.caption,
        )
        painter.drawText(
            QRectF(
                10,
                self.options.height - 25 * scale,
                self.options.width - 20,
                20 * scale,
            ),
            Qt.AlignmentFlag.AlignLeft,
            scene.footer,
        )
