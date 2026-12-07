"""Native entry failure accounting without visible windows or input."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import QCoreApplication

from maus.application.controller import DesktopController
from maus.cli import DryRunBackend
from maus.ui.windows import app as native_app
from maus.ui.windows.presenter import NativePresenter


class Presenter:
    def __init__(self, controller: DesktopController) -> None:
        self.controller = controller
        self.closed = False
        self._closing = False
        self.error = ''
        self.requests = 0
        self.finish = True

    def show(self) -> None:
        pass

    def notify(self, message: str) -> None:
        pass

    def _native_failure(self, message: str) -> None:
        self.error = message

    def request_close(self) -> None:
        self.requests += 1
        self.closed = self.finish

    def close_resources(self) -> None:
        self.request_close()


def test_unexpected_dispatcher_exit_returns_failure_after_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    monkeypatch.setattr(app, 'exec', lambda: 0)
    monkeypatch.setattr(native_app, 'get_backend', DryRunBackend)
    created: list[Presenter] = []

    def create(controller: DesktopController) -> Presenter:
        presenter = Presenter(controller)
        created.append(presenter)
        return presenter

    monkeypatch.setattr(native_app, 'NativePresenter', create)
    assert native_app.main([]) == 1
    assert created[0].closed
    assert created[0].requests == 1


def test_failed_teardown_never_reports_completion(tmp_path: Path) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    presenter = Presenter(DesktopController(None, (), tmp_path))
    presenter.finish = False
    assert not native_app._finish(cast(NativePresenter, presenter), timeout=0)
    assert not presenter.closed
    assert presenter.requests == 1


def test_report_failure_is_nonzero_and_primary_startup_error_survives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unavailable() -> DryRunBackend:
        raise RuntimeError('primary startup failure')

    monkeypatch.setattr(native_app, 'get_backend', unavailable)
    # An existing directory cannot be replaced by a JSON report file.
    assert (
        native_app.main(['--hidden-smoke-test', '--probe-report', str(tmp_path)]) == 1
    )
    message = capsys.readouterr().err
    assert 'primary startup failure' in message
    assert 'Permission denied' in message or 'Access is denied' in message
