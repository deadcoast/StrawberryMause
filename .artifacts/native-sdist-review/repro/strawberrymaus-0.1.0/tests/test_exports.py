from __future__ import annotations

import base64
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from maus.application.export import export_session, render_export
from maus.cli import demo_session
from maus.domain.geometry import ScreenSpec
from maus.domain.session import MausDataMap, with_checksum


def test_export_module_is_available() -> None:
    assert importlib.util.find_spec('maus.application.export') is not None


def test_native_and_pixel_exports_preserve_source_and_coordinates(
    tmp_path: Path,
) -> None:
    source = with_checksum(demo_session(ScreenSpec(100, 100, -100), 30))
    original = source.to_json()
    native = tmp_path / 'native.maus'
    export_session(source, native, 'native')
    assert MausDataMap.from_json(native.read_text()) == source
    data = json.loads(render_export(source, 'json').text)
    assert data['header']['coordinate_space'] == 'recorded-display-units'
    assert data['header']['origin'] == [-100, 0]
    assert data['events'][0]['pixel'] == {'x': -75, 'y': 25}
    assert [event['time'] for event in data['events']] == [0, 10, 20, 30]
    assert source.to_json() == original


@pytest.mark.parametrize('units', ['physical-pixels', 'logical-points'])
def test_explicit_display_export_preserves_native_units_and_global_origin(
    units: str,
) -> None:
    source = demo_session(ScreenSpec(100, 100), 30)
    target = ScreenSpec(1440, 900, -1440, 100, coordinate_space=units)
    data = json.loads(render_export(source, 'json', screen=target).text)
    assert data['header']['coordinate_space'] == units
    assert data['header']['resolution'] == [1440, 900]
    assert data['header']['origin'] == [-1440, 100]
    assert data['events'][0]['pixel'] == {'x': -1080, 'y': 325}


def test_unknown_display_coordinate_space_is_rejected() -> None:
    with pytest.raises(ValueError, match='coordinate_space'):
        ScreenSpec(100, 100, coordinate_space='guessed-retina-pixels')


def test_export_failure_preserves_existing_file(tmp_path: Path) -> None:
    target = tmp_path / 'existing.json'
    target.write_text('original', encoding='utf-8')
    with pytest.raises(ValueError, match='Unsupported'):
        export_session(demo_session(ScreenSpec(100, 100), 30), target, 'mp4')
    assert target.read_text() == 'original'


@pytest.mark.macos_legacy
def test_applescript_embeds_exact_session_and_declares_helper_dependency() -> None:
    source = with_checksum(demo_session(ScreenSpec(100, 100), 30))
    artifact = render_export(
        source, 'applescript', maus_executable='/Applications/Maus Test/maus'
    )
    match = re.search(r'set sessionPayload to "([A-Za-z0-9+/=]+)"', artifact.text)
    assert match is not None
    assert MausDataMap.from_json(base64.b64decode(match[1]).decode()) == source
    assert 'quoted form of mausExecutable' in artifact.text
    assert ' play ' in artifact.text
    assert '--dry-run' not in artifact.text
    assert artifact.requirements and 'CLI installed' in artifact.requirements[0]
    assert 'mouse down' not in artifact.text.lower()


@pytest.mark.macos_legacy
@pytest.mark.native
@pytest.mark.skipif(
    shutil.which('osacompile') is None, reason='macOS compiler unavailable'
)
def test_applescript_compiles_without_running_input(tmp_path: Path) -> None:
    source = tmp_path / 'session.applescript'
    export_session(demo_session(ScreenSpec(100, 100), 30), source, 'applescript')
    result = subprocess.run(
        ['osacompile', '-o', str(tmp_path / 'session.scpt'), str(source)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
