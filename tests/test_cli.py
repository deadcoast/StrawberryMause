from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Event as StopEvent
from types import SimpleNamespace

import pytest

from maus import cli
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.platforms.base import Display, NativeError


def test_packaged_cli_exists() -> None:
    assert importlib.util.find_spec('maus.cli') is not None


@pytest.mark.parametrize('format_', ['native', 'json', 'applescript', 'mp4'])
def test_export_cli_creates_real_artifact_outside_checkout(
    tmp_path: Path, format_: str
) -> None:
    source = tmp_path / 'source.maus'
    assert (
        cli.main(['record', '--demo', '--duration', '0.1', '--out', str(source)]) == 0
    )
    original = source.read_bytes()
    output = tmp_path / f'output.{format_}'
    result = subprocess.run(
        [
            sys.executable,
            '-m',
            'maus',
            'export',
            str(source),
            '--format',
            format_,
            '--out',
            str(output),
            '--width',
            '160',
            '--height',
            '90',
            '--fps',
            '10',
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert output.is_file() and source.read_bytes() == original
    if format_ == 'mp4':
        assert output.read_bytes()[4:8] == b'ftyp'
        assert 'reference canvas' in result.stdout


def test_module_version_is_available_outside_checkout(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, '-m', 'maus', '--version'],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert 'StrawberryMaus' in result.stdout


@pytest.mark.parametrize(
    'arguments',
    [
        ['record', '--out', 'unused', '--duration', 'nan'],
        ['record', '--out', 'unused', '--duration', '-1'],
        ['record', '--out', 'unused', '--duration', '0.0001'],
        ['record', '--out', 'unused', '--width', '0'],
        ['play', 'unused', '--speed', '0'],
        ['play', 'unused', '--speed', 'inf'],
        ['play', 'unused', '--start-ms', '-1'],
    ],
)
def test_invalid_arguments_fail_before_work(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(arguments)
    assert error.value.code == 2


def test_malformed_file_returns_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / 'bad.maus'
    path.write_text('{}', encoding='utf-8')
    assert cli.main(['validate', str(path)]) == 1
    assert 'Error:' in capsys.readouterr().err


def test_demo_validation_summary_and_dry_run_need_no_native_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import maus.platforms

    def forbidden() -> None:
        raise AssertionError('Native backend must not be loaded')

    monkeypatch.setattr(maus.platforms, 'get_backend', forbidden)
    path = tmp_path / 'demo.maus'
    assert (
        cli.main(['record', '--demo', '--out', str(path), '--duration', '0.003']) == 0
    )
    output = capsys.readouterr().out
    assert 'Synthetic demo saved' in output
    assert cli.main(['validate', str(path)]) == 0
    capsys.readouterr()
    assert cli.main(['summary', str(path)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['events'] == 4
    assert summary['tags'] == ['demo', 'synthetic']
    assert summary['duration_ms'] == 3
    assert cli.main(['play', str(path), '--dry-run', '--speed', '100']) == 0
    assert 'Dry run completed: 4 events' in capsys.readouterr().out


def test_native_capture_failure_does_not_publish_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import maus.platforms

    class FailingBoundary(cli.DryRunBackend):
        def displays(self) -> tuple[Display, ...]:
            return (Display('test', 'Failure boundary', ScreenSpec(100, 100)),)

        def capture(
            self,
            emit: Callable[[RawMouseEvent], None],
            stop: StopEvent,
            duration_ms: int | None = None,
        ) -> None:
            raise NativeError('capture failed intentionally')

    monkeypatch.setattr(maus.platforms, 'get_backend', FailingBoundary)
    path = tmp_path / 'failed.maus'
    assert cli.main(['record', '--out', str(path), '--duration', '0.001']) == 1
    assert not path.exists()
    assert 'capture failed intentionally' in capsys.readouterr().err


def test_dry_run_subprocess_does_not_import_native_modules(tmp_path: Path) -> None:
    path = tmp_path / 'fixture.maus'
    path.write_text(
        cli.demo_session(ScreenSpec(100, 100), 3).to_json(), encoding='utf-8'
    )
    code = (
        'import sys; from maus.cli import main; '
        'result=main(["play",sys.argv[1],"--dry-run","--speed","100"]); '
        'assert "maus.platforms.windows" not in sys.modules; '
        'assert "maus.platforms.macos" not in sys.modules; '
        'assert "PySide6" not in sys.modules; raise SystemExit(result)'
    )
    result = subprocess.run(
        [sys.executable, '-c', code, str(path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ('arguments', 'forwarded'),
    [
        ([], []),
        (['gui'], []),
        (['gui', 'recording.maus'], ['recording.maus']),
        (['gui', '--smoke-test'], ['--smoke-test']),
    ],
)
def test_gui_command_forwards_only_gui_arguments_and_exit_code(
    arguments: list[str], forwarded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[list[str]] = []

    def gui_main(arguments: list[str]) -> int:
        received.append(arguments)
        return 23

    monkeypatch.setitem(sys.modules, 'maus.ui.app', SimpleNamespace(main=gui_main))
    assert cli.main(arguments) == 23
    assert received == [forwarded]


@pytest.mark.native
def test_gui_command_smoke_has_no_phantom_session_argument(tmp_path: Path) -> None:
    import os

    result = subprocess.run(
        [
            sys.executable,
            '-m',
            'maus',
            'gui',
            '--smoke-test',
        ],
        cwd=tmp_path,
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert 'No such file' not in result.stderr
    assert 'cannot find' not in result.stderr.lower()
