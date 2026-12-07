"""Build local Windows/macOS artifacts with the repository's uv bundle group.

Run on each target OS; PyInstaller is not a cross compiler. Output is unsigned
until a release maintainer supplies platform signing credentials. The desktop
folder/app and separate console helper both carry their own Python runtime.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from build_support.artifacts import source_hashes, write_manifest  # noqa: E402
from build_support.native import PACKAGE_DIRECTORY, build_native  # noqa: E402


def build(*, console: bool = False) -> Path:
    if sys.platform not in ('win32', 'darwin'):
        raise ValueError('Build the desktop distribution on Windows or macOS')
    root = Path(__file__).resolve().parents[1]
    identity = source_hashes(root)
    output = root / 'dist' / 'desktop'
    work = root / 'build' / 'desktop'
    work.mkdir(parents=True, exist_ok=True)
    name = 'maus' if console else 'StrawberryMaus'
    entry = root / 'src' / 'maus' / ('__main__.py' if console else 'ui/app.py')
    command = [
        sys.executable,
        '-m',
        'PyInstaller',
        '--noconfirm',
        '--onedir',
        '--noupx',
        '--name',
        name,
        '--paths',
        str(root / 'src'),
        '--distpath',
        str(output),
        '--workpath',
        str(work / name),
        '--specpath',
        str(work),
        '--add-data',
        f'{root / "src/maus/resources"}{os.pathsep}maus/resources',
        '--collect-data',
        'imageio_ffmpeg',
        '--hidden-import',
        'imageio_ffmpeg.binaries',
        '--console' if console else '--windowed',
    ]
    if sys.platform == 'win32':
        library = build_native(root)
        destination = 'maus/ui/windows/bin/win_amd64'
        command += [
            '--add-binary',
            f'{library}{os.pathsep}{destination}',
            '--add-data',
            f'{root / PACKAGE_DIRECTORY / "build.json"}{os.pathsep}{destination}',
            '--runtime-hook',
            str(root / 'scripts/native/frozen_probe.py'),
            '--hidden-import',
            'maus.ui.windows.loader',
        ]
        for module_name in ('loader.py', 'abi.py'):
            command += [
                '--add-data',
                f'{root / "src/maus/ui/windows" / module_name}'
                f'{os.pathsep}maus/ui/windows',
            ]
    if sys.platform == 'darwin':
        # Native APIs are imported lazily; PyInstaller cannot discover these
        # importlib.import_module calls through normal bytecode analysis.
        command += [
            '--hidden-import',
            'Quartz',
            '--hidden-import',
            'ApplicationServices',
        ]
        if not console:
            command += ['--osx-bundle-identifier', 'com.mivim.strawberrymaus']
    environment = os.environ.copy()
    environment['PYINSTALLER_CONFIG_DIR'] = str(work / 'cache')
    subprocess.run([*command, str(entry)], cwd=root, env=environment, check=True)
    result = output / (
        f'{name}.app' if sys.platform == 'darwin' and not console else name
    )
    if identity != source_hashes(root):
        raise RuntimeError('Runtime sources changed during frozen build')
    write_manifest(result, identity)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--console',
        action='store_true',
        help='Build the separate Maus command-line helper',
    )
    args = parser.parse_args()
    print(build(console=args.console))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
