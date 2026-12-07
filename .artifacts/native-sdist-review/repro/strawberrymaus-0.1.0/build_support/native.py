"""Compile the frozen Windows C ABI using existing MSVC/SDK installations only.

The manifest binds explicit sources, generated bindings, build commands and the
resulting DLL. This is build provenance/integrity, not a publisher signature.
All commands use argv arrays; compilation never imports the application or Qt.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

NATIVE_DIRECTORY = Path('src/maus/native/windows')
PACKAGE_DIRECTORY = Path('src/maus/ui/windows/bin/win_amd64')
BUILD_INPUTS = (
    'build_support/__init__.py',
    'build_support/native.py',
    'build_support/commands.py',
    'setup.py',
    'pyproject.toml',
    'MANIFEST.in',
    'build_support/windows.json',
    'scripts/build_native.py',
    'scripts/native/generate_bindings.py',
    'src/maus/ui/windows/abi.py',
    'src/maus/ui/windows/loader.py',
)


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fingerprint(sources: dict[str, str]) -> str:
    return hashlib.sha256(
        json.dumps(sources, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()


def configuration(root: Path) -> dict[str, Any]:
    path = root / 'build_support/windows.json'
    if not path.is_file():
        raise ValueError(f'Missing native build configuration: {path}')
    return json.loads(path.read_text(encoding='utf-8'))


def source_snapshot(root: Path) -> dict[str, str]:
    config = configuration(root)
    sources = [NATIVE_DIRECTORY / name for name in config['sources']]
    sources += [NATIVE_DIRECTORY / 'abi.h']
    sources += sorted(
        path.relative_to(root) for path in (root / NATIVE_DIRECTORY).glob('*.h')
    )
    sources += [Path(name) for name in BUILD_INPUTS]
    for source in sources:
        if not (root / source).is_file():
            raise ValueError(f'Missing native build input: {source}')
    actual = {path.name for path in (root / NATIVE_DIRECTORY).glob('*.cpp')}
    if actual != set(config['sources']):
        raise ValueError('Native .cpp inventory differs from windows.json')
    return {path.as_posix(): sha256(root / path) for path in sorted(set(sources))}


def verify_pe_x64(path: Path) -> None:
    with path.open('rb') as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b'MZ':
            raise ValueError('Native artifact has no valid PE header')
        offset = struct.unpack_from('<I', header, 60)[0]
        if offset > path.stat().st_size - 6:
            raise ValueError('Native artifact PE header is truncated')
        stream.seek(offset)
        pe = stream.read(6)
    if pe[:4] != b'PE\0\0':
        raise ValueError('Native artifact has no valid PE signature')
    if struct.unpack_from('<H', pe, 4)[0] != 0x8664:
        raise ValueError('Native artifact must target Windows x64')


def toolchain(root: Path) -> dict[str, Path]:
    if sys.platform != 'win32' or struct.calcsize('P') != 8:
        raise ValueError('Native compilation requires Windows x64 Python')
    config = configuration(root)
    programs = Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'))
    vswhere = programs / 'Microsoft Visual Studio/Installer/vswhere.exe'
    if not vswhere.is_file():
        raise ValueError('Existing MSVC Build Tools with vswhere are required')
    result = subprocess.run(
        [
            str(vswhere),
            '-products',
            '*',
            '-requires',
            'Microsoft.VisualStudio.Component.VC.Tools.x86.x64',
            '-property',
            'installationPath',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    compilers = [
        Path(line.strip()) / 'VC/Tools/MSVC' / config['msvc']
        for line in result.stdout.splitlines()
        if line.strip()
    ]
    compiler = next(
        (item for item in compilers if (item / 'bin/Hostx64/x64/cl.exe').is_file()),
        None,
    )
    sdk = programs / 'Windows Kits/10'
    if compiler is None or not (sdk / 'Include' / config['sdk'] / 'um').is_dir():
        raise ValueError(
            f'Native build requires installed MSVC {config["msvc"]} and Windows '
            f'SDK {config["sdk"]}; no toolchain installation is attempted'
        )
    return {'compiler': compiler, 'sdk': sdk}


def build_native(root: Path, output: Path | None = None) -> Path:
    root = root.resolve()
    output = (output if output is not None else root / PACKAGE_DIRECTORY).resolve()
    before = source_snapshot(root)
    config, paths = configuration(root), toolchain(root)
    subprocess.run(
        [sys.executable, str(root / 'scripts/native/generate_bindings.py'), '--check'],
        cwd=root,
        check=True,
    )
    compiler_root, sdk = paths['compiler'], paths['sdk']
    compiler = compiler_root / 'bin/Hostx64/x64/cl.exe'
    linker = compiler.with_name('link.exe')
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        not in {'CL', '_CL_', 'LINK', '_LINK_', 'INCLUDE', 'LIB', 'LIBPATH', 'PATH'}
    }
    # MSVC prepends/appends environment options to argv. Keep the manifest's
    # explicit flags/search paths authoritative and select this exact linker.
    environment['PATH'] = os.pathsep.join(
        (
            str(compiler.parent),
            str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'),
        )
    )
    includes = [compiler_root / 'include'] + [
        sdk / 'Include' / config['sdk'] / part
        for part in ('ucrt', 'shared', 'um', 'winrt')
    ]
    libraries = [compiler_root / 'lib/x64'] + [
        sdk / 'Lib' / config['sdk'] / part / 'x64' for part in ('ucrt', 'um')
    ]
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='maus-compile-', dir=output) as folder:
        staging = Path(folder)
        dll = staging / 'maus_host.dll'
        command = [str(compiler), *config['compile_flags']]
        command += [f'/I{path}' for path in includes]
        command += [str(NATIVE_DIRECTORY / name) for name in config['sources']]
        command += [f'/Fo{staging}{os.sep}', f'/Fe{dll}', '/link']
        command += config['link_flags']
        command += [f'/LIBPATH:{path}' for path in libraries]
        command += [f'/IMPLIB:{staging / "maus_host.lib"}']
        command += [name + '.lib' for name in config['libraries']]
        result = subprocess.run(
            command,
            cwd=root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors='replace',
        )
        (output / 'build.log').write_text(result.stdout, encoding='utf-8')
        if result.returncode:
            raise RuntimeError(f'Native compiler failed; see {output / "build.log"}')
        verify_pe_x64(dll)
        exported = subprocess.run(
            [str(compiler.with_name('dumpbin.exe')), '/nologo', '/exports', str(dll)],
            check=True,
            env=environment,
            capture_output=True,
            text=True,
        ).stdout
        required = re.findall(
            r'MAUS_API\s+\w+\s+MAUS_CALL\s+(maus_\w+)\(',
            (root / NATIVE_DIRECTORY / 'abi.h').read_text(encoding='utf-8'),
        )
        if not required or any(
            not re.search(r'\b' + name + r'\b', exported) for name in required
        ):
            raise RuntimeError('Compiled DLL is missing a frozen ABI export')
        after = source_snapshot(root)
        if before != after:
            raise RuntimeError('Native build inputs changed during compilation')
        manifest = {
            'schema': 1,
            'architecture': config['architecture'],
            'abi_version': 65536,
            'abi_header_sha256': before[(NATIVE_DIRECTORY / 'abi.h').as_posix()],
            'sources': before,
            'source_fingerprint': fingerprint(before),
            'dll_sha256': sha256(dll),
            'required_exports': required,
            'toolchain': {
                'msvc': config['msvc'],
                'sdk': config['sdk'],
                'compiler_sha256': sha256(compiler),
                'linker_sha256': sha256(linker),
            },
            'options': config,
        }
        manifest_path = staging / 'build.json'
        manifest_path.write_text(
            json.dumps(manifest, indent=2) + '\n', encoding='utf-8'
        )
        # Publish manifest last. Interrupted publication fails hash verification;
        # a previous DLL can never silently inherit new build provenance.
        os.replace(dll, output / dll.name)
        os.replace(manifest_path, output / manifest_path.name)
    return output / 'maus_host.dll'
