"""Frozen launch checks must not pass through the normal native error banner."""

import pytest

from maus.platforms.base import NativeUnavailable
from maus.ui import app


def test_native_initialization_failure_fails_smoke(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.sys, 'platform', 'win32')

    def unavailable() -> None:
        raise NativeUnavailable('native dependency is missing')

    monkeypatch.setattr(app, 'get_backend', unavailable)
    assert app.main(['--smoke-test']) == 1


@pytest.mark.macos_legacy
def test_macos_smoke_checks_dynamically_imported_playback_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.sys, 'platform', 'darwin')
    imports: list[str] = []

    def missing(name: str) -> None:
        imports.append(name)
        if name == 'ApplicationServices':
            raise ImportError('missing ApplicationServices')

    monkeypatch.setattr(app.importlib, 'import_module', missing)
    assert app.main(['--smoke-test']) == 1
    assert imports == ['Quartz', 'ApplicationServices']
