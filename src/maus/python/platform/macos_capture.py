"""Compatibility capture facade; missing native access is an explicit failure."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from threading import Event as StopEvent

from maus.domain.capture import RawMouseEvent
from maus.platforms.base import NativeError, NativeUnavailable
from maus.platforms.macos import MacOSBackend


@dataclass
class MacOSCaptureConfig:
    duration_ms: int = 250
    poll_ms: int = 50


class MacOSMouseCapture:
    def __init__(self, logger: object | None = None) -> None:
        self.logger = logger
        self.available = (
            sys.platform == 'darwin' and importlib.util.find_spec('Quartz') is not None
        )

    def _log(self, level: str, msg: str) -> None:
        if self.logger is not None:
            getattr(self.logger, level, lambda *_: None)(msg)

    def capture(self, cfg: MacOSCaptureConfig) -> list[RawMouseEvent]:
        if not self.available:
            raise NativeUnavailable('macOS capture requires macOS and PyObjC Quartz')
        events: list[RawMouseEvent] = []
        try:
            MacOSBackend(poll_ms=cfg.poll_ms).capture(
                events.append, StopEvent(), cfg.duration_ms
            )
        except NativeError as exc:
            self._log('error', str(exc))
            raise
        return events
