"""Lazy native backend selection; import before creating the application window."""

from __future__ import annotations

import sys

from maus.platforms.base import NativeBackend, NativeUnavailable


def get_backend() -> NativeBackend:
    if sys.platform == 'win32':
        from maus.platforms.windows import WindowsBackend

        return WindowsBackend()
    if sys.platform == 'darwin':
        from maus.platforms.macos import MacOSBackend

        return MacOSBackend()
    raise NativeUnavailable(f'Native desktop capture is unavailable on {sys.platform}')
