"""Native desktop contracts, independent of the presentation toolkit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from threading import Event as StopEvent
from typing import Protocol

from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Event


class NativeError(RuntimeError):
    """An operating-system operation failed; synthetic success is forbidden."""


class PermissionDenied(NativeError):
    """The current process cannot observe or inject desktop input."""


class NativeUnavailable(NativeError):
    """This platform or its declared native dependency is unavailable."""


@dataclass(frozen=True, slots=True)
class Display:
    identifier: str
    name: str
    screen: ScreenSpec
    scale: float = 1.0
    primary: bool = False


class NativeBackend(Protocol):
    """Capture blocks on its worker; dispatch is owned by one playback worker.

    Capture callbacks must enqueue work promptly. The application controller owns
    pipeline state. Captured timestamps are int(time.monotonic() * 1000).
    Click denotes mouse-down, release mouse-up, drag held motion, move free motion.
    The backend tracks only input it owns and releases it on stop or failure.
    """

    def displays(self) -> tuple[Display, ...]: ...

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None: ...

    def dispatch(self, event: Event, screen: ScreenSpec) -> None: ...

    def release_all(self) -> None: ...

    def stop_requested(self) -> bool: ...
