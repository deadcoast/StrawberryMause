"""Native build identity and package verification without creating any windows."""

from __future__ import annotations

import ctypes
import hashlib
import json
import runpy
import struct
import subprocess
import sys
from pathlib import Path

import pytest


def test_native_inventory_is_explicit_and_requires_every_source(tmp_path: Path) -> None:
    from build_support.native import source_snapshot

    with pytest.raises(ValueError, match='Missing native'):
        source_snapshot(tmp_path)


def test_pe_architecture_rejects_other_platforms_and_truncated_files(
    tmp_path: Path,
) -> None:
    from build_support.native import verify_pe_x64

    target = tmp_path / 'host.dll'
    target.write_bytes(b'not a PE')
    with pytest.raises(ValueError, match='PE'):
        verify_pe_x64(target)
    content = bytearray(256)
    content[:2] = b'MZ'
    struct.pack_into('<I', content, 60, 128)
    content[128:132] = b'PE\0\0'
    struct.pack_into('<H', content, 132, 0x8664)
    target.write_bytes(content)
    verify_pe_x64(target)
    struct.pack_into('<H', content, 132, 0x14C)
    target.write_bytes(content)
    with pytest.raises(ValueError, match='x64'):
        verify_pe_x64(target)


def test_artifact_manifest_binds_abi_sources_and_dll_bytes(tmp_path: Path) -> None:
    from maus.ui.windows.loader import verify_artifact

    target = tmp_path / 'maus_host.dll'
    target.write_bytes(b'untrusted DLL')
    (tmp_path / 'build.json').write_text(
        json.dumps(
            {
                'schema': 1,
                'abi_header_sha256': 'wrong',
                'dll_sha256': 'not the digest',
            }
        )
    )
    with pytest.raises(RuntimeError, match='ABI|manifest'):
        verify_artifact(tmp_path)


def test_missing_native_artifact_is_actionable(tmp_path: Path) -> None:
    from maus.ui.windows.loader import verify_artifact

    with pytest.raises(RuntimeError, match='build_native|native build'):
        verify_artifact(tmp_path)


def test_frozen_build_keeps_application_name_and_exact_native_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import build_desktop

    commands: list[list[str]] = []
    manifests: list[Path] = []
    monkeypatch.setattr(build_desktop, '__file__', str(tmp_path / 'scripts/build.py'))
    monkeypatch.setattr(build_desktop, 'source_hashes', lambda root: {})
    monkeypatch.setattr(
        build_desktop, 'build_native', lambda root: tmp_path / 'host.dll'
    )
    monkeypatch.setattr(
        build_desktop,
        'write_manifest',
        lambda path, sources, **kwargs: manifests.append(path),
    )
    monkeypatch.setattr(
        build_desktop.subprocess,
        'run',
        lambda command, **kwargs: commands.append(command),
    )
    assert build_desktop.build() == tmp_path / 'dist/desktop/StrawberryMaus'
    assert build_desktop.build(console=True) == tmp_path / 'dist/desktop/maus'
    assert len(manifests) == 2
    assert all('--noupx' in command for command in commands)


def test_windows_wheel_is_platform_specific_without_cpython_abi() -> None:
    from build_support.commands import NativeDistribution, NativeWheel

    command = NativeWheel(NativeDistribution())
    command.ensure_finalized()
    assert command.root_is_pure is False
    assert command.get_tag() == ('py3', 'none', 'win_amd64')


def test_editable_native_build_maps_both_artifacts_into_source() -> None:
    from build_support.commands import BuildNative, NativeDistribution

    command = BuildNative(NativeDistribution())
    command.ensure_finalized()
    command.editable_mode = True
    mapping = command.get_output_mapping()
    assert len(mapping) == 2
    assert {Path(path).name for path in mapping} == {'maus_host.dll', 'build.json'}
    assert all(
        'src/maus/ui/windows/bin/win_amd64' in path.replace('\\', '/')
        for path in mapping.values()
    )


def test_manifest_rejects_dll_tampering_and_binding_source_drift(
    tmp_path: Path,
) -> None:
    from maus.ui.windows import abi, loader

    root = Path(__file__).resolve().parents[1]
    paths = (
        'src/maus/native/windows/abi.h',
        'src/maus/ui/windows/abi.py',
        'src/maus/ui/windows/loader.py',
    )
    sources = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in paths
    }
    data = bytearray(256)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 60, 128)
    data[128:134] = b'PE\0\0\x64\x86'
    dll = tmp_path / 'maus_host.dll'
    dll.write_bytes(data)
    manifest = {
        'schema': 1,
        'architecture': 'win_amd64',
        'abi_version': 65536,
        'abi_header_sha256': abi.ABI_HEADER_SHA256,
        'sources': sources,
        'required_exports': list(loader._EXPORTS),
        'source_fingerprint': hashlib.sha256(
            json.dumps(
                sources,
                sort_keys=True,
                separators=(',', ':'),
            ).encode()
        ).hexdigest(),
        'dll_sha256': hashlib.sha256(data).hexdigest(),
    }
    path = tmp_path / 'build.json'
    path.write_text(json.dumps(manifest))
    assert loader.verify_artifact(tmp_path)['dll_sha256'] == manifest['dll_sha256']
    dll.write_bytes(data + b'tampered')
    with pytest.raises(loader.NativeLoadError, match='DLL hash mismatch'):
        loader.verify_artifact(tmp_path)
    dll.write_bytes(data)
    sources['src/maus/ui/windows/abi.py'] = '0' * 64
    manifest['source_fingerprint'] = hashlib.sha256(
        json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest()
    path.write_text(json.dumps(manifest))
    with pytest.raises(loader.NativeLoadError, match='stale for abi.py'):
        loader.verify_artifact(tmp_path)


def test_compiler_failure_preserves_previous_published_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from build_support import native

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(native, 'source_snapshot', lambda root: {'input': 'digest'})
    monkeypatch.setattr(
        native,
        'toolchain',
        lambda root: {
            'compiler': tmp_path / 'compiler',
            'sdk': tmp_path / 'sdk',
        },
    )
    overrides = ('CL', '_CL_', 'LINK', '_LINK_', 'INCLUDE', 'LIB', 'LIBPATH')
    for key in overrides:
        monkeypatch.setenv(key, '/unrecorded-hostile-option')

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        is_compile = command[0].endswith('cl.exe')
        if is_compile:
            environment = kwargs.get('env')
            assert isinstance(environment, dict)
            assert not set(overrides).intersection(environment)
            assert environment['PATH'].split(';')[0] == str(
                tmp_path / 'compiler/bin/Hostx64/x64'
            )
        return subprocess.CompletedProcess(
            command,
            1 if is_compile else 0,
            'intentional compiler failure',
        )

    monkeypatch.setattr(native.subprocess, 'run', run)
    (tmp_path / 'maus_host.dll').write_bytes(b'previous DLL')
    (tmp_path / 'build.json').write_bytes(b'previous manifest')
    with pytest.raises(RuntimeError, match='compiler failed'):
        native.build_native(root, tmp_path)
    assert (tmp_path / 'maus_host.dll').read_bytes() == b'previous DLL'
    assert (tmp_path / 'build.json').read_bytes() == b'previous manifest'
    assert 'intentional compiler failure' in (tmp_path / 'build.log').read_text()
    assert not list(tmp_path.glob('maus-compile-*'))


@pytest.mark.parametrize('payload', ['null', '[]', '42', '"bad"'])
def test_malformed_manifest_has_actionable_loader_error(
    tmp_path: Path,
    payload: str,
) -> None:
    from maus.ui.windows.loader import NativeLoadError, verify_artifact

    (tmp_path / 'maus_host.dll').write_bytes(b'not loaded')
    (tmp_path / 'build.json').write_text(payload)
    with pytest.raises(NativeLoadError, match='manifest'):
        verify_artifact(tmp_path)


@pytest.mark.parametrize('failure', ['export', 'version', 'packet_limit', 'query'])
def test_loader_rejects_native_contract_failure_before_returning_library(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    from maus.ui.windows import abi, loader

    class Query:
        argtypes: object = None
        restype: object = None

        def __call__(self, pointer: ctypes.c_void_p) -> int:
            info = ctypes.cast(pointer, ctypes.POINTER(abi.MausAbiInfoV1)).contents
            info.pointer_bits = 64
            info.little_endian = 1
            info.max_packet_bytes = abi.MAUS_MAX_PACKET_BYTES
            info.max_command_bytes = abi.MAUS_MAX_COMMAND_BYTES
            info.max_event_batch = abi.MAUS_MAX_EVENT_BATCH
            info.max_queue_bytes = abi.MAUS_MAX_QUEUE_BYTES
            if failure == 'version':
                info.abi_version += 1
            if failure == 'packet_limit':
                info.max_packet_bytes -= 1
            return -1 if failure == 'query' else 0

    class Library:
        maus_ui_get_abi = Query()

        def __getattr__(self, name: str) -> object:
            if failure == 'export' and name == 'maus_frame_copy':
                raise AttributeError(name)
            return object()

    calls: list[tuple[str, dict[str, object]]] = []

    def open_library(path: str, **kwargs: object) -> Library:
        calls.append((path, kwargs))
        return Library()

    monkeypatch.setattr(loader, 'verify_artifact', lambda path: {})
    monkeypatch.setattr(loader.c, 'CDLL', open_library)
    with pytest.raises(loader.NativeLoadError, match='ABI query|Cannot load'):
        loader.load_native()
    assert len(calls) == 1
    assert Path(calls[0][0]).is_absolute()
    assert calls[0][1]['winmode'] == 0x900


def test_frozen_probe_reports_load_failure_without_uncaught_gui_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maus.ui.windows import loader

    def broken() -> None:
        raise loader.NativeLoadError('controlled incompatible DLL')

    report = tmp_path / 'failure.json'
    monkeypatch.setattr(loader, 'load_native', broken)
    monkeypatch.setattr(sys, 'argv', ['gui.exe', '--native-library-check', str(report)])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(
            str(Path(__file__).resolve().parents[1] / 'scripts/native/frozen_probe.py')
        )
    assert result.value.code == 1
    assert json.loads(report.read_text())['error'] == (
        'NativeLoadError: controlled incompatible DLL'
    )


def test_frozen_native_video_probe_reports_failure_without_gui_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from maus.application import storage

    def broken(path: Path) -> None:
        raise ValueError('controlled invalid session')

    report = tmp_path / 'video.json'
    monkeypatch.setattr(storage, 'load_session', broken)
    monkeypatch.setattr(
        sys, 'argv', ['gui.exe', '--native-video-check', 'source.maus', str(report)]
    )
    with pytest.raises(SystemExit) as result:
        runpy.run_path(
            str(Path(__file__).resolve().parents[1] / 'scripts/native/frozen_probe.py')
        )
    assert result.value.code == 1
    assert json.loads(report.read_text()) == {
        'success': False,
        'error': 'ValueError: controlled invalid session',
    }
