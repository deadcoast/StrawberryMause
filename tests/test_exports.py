from __future__ import annotations

import base64
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from maus.application.export import ExportArtifact, export_session, render_export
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


def test_native_export_streams_packed_events_and_retains_artifact_text(
    tmp_path: Path,
) -> None:
    import tracemalloc

    from maus.application.storage import load_session
    from maus.domain.packed import PackedEvents
    from maus.domain.session import Action, Event, Grid, Header, Metadata

    source = MausDataMap(
        Header('1.0', 'created', 10000, (100, 100)),
        PackedEvents(
            Event(str(index), index, Grid(0.25, 0.75), Action('move', 'left', ()))
            for index in range(10000)
        ),
        Metadata((), '', ''),
    )
    path = tmp_path / 'large.maus'
    tracemalloc.start()
    try:
        artifact = export_session(source, path, 'native')
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4_000_000
    assert load_session(path) == source
    path.unlink()
    assert artifact.format == 'native'
    assert artifact.text == source.to_json() + '\n'
    assert artifact == ExportArtifact('native', source.to_json() + '\n')


def test_json_export_relinquishes_staging_name_after_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import maus.application.publication as module

    source = demo_session(ScreenSpec(100, 100), 30)
    target = tmp_path / 'existing.json'
    target.write_text('original', encoding='utf-8')
    replace_file = module.os.replace
    reused: list[Path] = []

    def replace_and_reuse(staged: Path, destination: Path) -> None:
        replace_file(staged, destination)
        # Another owner can reuse the now-vacant name after the commit. The
        # exporter no longer owns a file at that name once replace succeeds.
        staged.write_text('later owner', encoding='utf-8')
        reused.append(staged)

    monkeypatch.setattr(module.os, 'replace', replace_and_reuse)
    artifact = export_session(source, target, 'json')
    assert target.read_text(encoding='utf-8') == artifact.text
    assert len(reused) == 1
    assert reused[0].exists(), 'Export removed a staging name it no longer owned'
    assert reused[0].read_text(encoding='utf-8') == 'later owner'


def test_json_export_preserves_publication_error_when_staging_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import maus.application.publication as module

    target = tmp_path / 'existing.json'
    target.write_text('original', encoding='utf-8')
    unlink_file = Path.unlink

    def fail_replace(staged: Path, destination: Path) -> None:
        raise PermissionError('destination is locked')

    def fail_cleanup(path: Path, *, missing_ok: bool = False) -> None:
        if path.parent == tmp_path and path.suffix == '.tmp':
            raise PermissionError('staging cleanup is denied')
        unlink_file(path, missing_ok=missing_ok)

    monkeypatch.setattr(module.os, 'replace', fail_replace)
    monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    with pytest.raises(OSError) as error:
        export_session(demo_session(ScreenSpec(100, 100), 30), target, 'json')
    assert target.read_text(encoding='utf-8') == 'original'
    assert 'destination is locked' in str(error.value)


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
