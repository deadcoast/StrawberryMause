"""Archive delivery retains bytes, executable modes and framework symlinks."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from build_support.artifacts import verify_manifest, write_manifest
from scripts.archive_desktop import archive_desktop, extract_archive


def test_windows_archive_roundtrip_preserves_both_application_trees(
    tmp_path: Path,
) -> None:
    source = tmp_path / 'dist' / 'desktop'
    for name in ('StrawberryMaus', 'maus'):
        executable = source / name / f'{name}.exe'
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b'archive fixture bytes\x00\xff')
        (executable.parent / '_internal').mkdir()
        (executable.parent / '_internal' / 'runtime.bin').write_bytes(b'needed runtime')
        write_manifest(executable.parent, {'source.py': 'fixture identity'})
    archive = archive_desktop(source, platform_name='win32')
    restored = extract_archive(archive, tmp_path / 'unpacked')
    assert archive.suffix == '.zip'
    for name in ('StrawberryMaus', 'maus'):
        verify_manifest(restored / name)
    for original in source.rglob('*'):
        if original.is_file():
            assert (
                restored / original.relative_to(source)
            ).read_bytes() == original.read_bytes()
    (source / 'maus/_internal/runtime.bin').write_bytes(b'changed after build')
    with pytest.raises(ValueError, match='differ from artifact manifest'):
        archive_desktop(source, platform_name='win32')


def test_native_archive_cannot_be_mislabeled_as_compatibility(tmp_path: Path) -> None:
    source = tmp_path / 'dist/native-desktop'
    for name in ('StrawberryMaus', 'maus'):
        executable = source / name / f'{name}.exe'
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b'native package fixture')
        write_manifest(
            executable.parent, {'source.py': 'identity'}, native_windows=True
        )
    with pytest.raises(ValueError, match='frontend'):
        archive_desktop(source, platform_name='win32')
    archive = archive_desktop(source, platform_name='win32', native_windows=True)
    assert archive.name == 'StrawberryMaus-native-windows.zip'
    restored = extract_archive(archive, tmp_path / 'unpacked')
    assert verify_manifest(restored / 'StrawberryMaus')['frontend'] == 'native-windows'
    assert (restored / 'maus/maus.exe').read_bytes() == b'native package fixture'


@pytest.mark.macos_legacy
@pytest.mark.skipif(os.name == 'nt', reason='Unix executable modes require a Unix host')
def test_macos_archive_roundtrip_can_execute_preserved_framework_symlink(
    tmp_path: Path,
) -> None:
    source = tmp_path / 'dist' / 'desktop'
    app = source / 'StrawberryMaus.app' / 'Contents' / 'MacOS'
    app.mkdir(parents=True)
    program = app / 'StrawberryMaus'
    program.write_text('#!/bin/sh\nprintf "archive runtime works"\n', encoding='utf-8')
    program.chmod(0o755)
    helper = source / 'maus'
    helper.mkdir()
    (helper / 'maus').symlink_to('../StrawberryMaus.app/Contents/MacOS/StrawberryMaus')
    write_manifest(source / 'StrawberryMaus.app', {})
    write_manifest(helper, {})
    archive = archive_desktop(source, platform_name='darwin')
    restored = extract_archive(archive, tmp_path / 'unpacked')
    executable = restored / 'maus' / 'maus'
    assert executable.is_symlink()
    assert (
        os.readlink(executable) == '../StrawberryMaus.app/Contents/MacOS/StrawberryMaus'
    )
    assert executable.stat().st_mode & 0o111
    result = subprocess.run(
        [str(executable)], capture_output=True, text=True, check=True
    )
    assert result.stdout == 'archive runtime works'


@pytest.mark.macos_legacy
def test_archive_refuses_an_incomplete_distribution(tmp_path: Path) -> None:
    source = tmp_path / 'desktop'
    source.mkdir()
    with pytest.raises(ValueError, match='Missing desktop artifact'):
        archive_desktop(source, platform_name='darwin')
