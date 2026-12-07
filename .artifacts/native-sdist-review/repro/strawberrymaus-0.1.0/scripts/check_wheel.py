"""Load the distribution artifact outside the checkout using uv's dependencies."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path


def check_sdist(sdist: Path) -> None:
    """Build a wheel from only the shipped source archive, using existing tools."""
    with tempfile.TemporaryDirectory(prefix='maus-sdist-check-') as folder:
        destination = Path(folder)
        with tarfile.open(sdist, 'r:gz') as archive:
            archive.extractall(destination, filter='data')
        roots = [path for path in destination.iterdir() if path.is_dir()]
        if len(roots) != 1 or not (roots[0] / 'pyproject.toml').is_file():
            raise ValueError('Source archive must contain exactly one project root')
        output = destination / 'wheel'
        subprocess.run(
            [
                sys.executable,
                '-c',
                f'import setuptools.build_meta as b; b.build_wheel({str(output)!r})',
            ],
            cwd=roots[0],
            check=True,
        )
        wheels = list(output.glob('*.whl'))
        if len(wheels) != 1:
            raise ValueError('Source archive did not produce exactly one wheel')
        check_wheel(wheels[0])


def check_wheel(wheel: Path) -> None:
    with tempfile.TemporaryDirectory(prefix='strawberrymaus-wheel-') as folder:
        destination = Path(folder)
        with zipfile.ZipFile(wheel) as archive:
            if sys.platform == 'win32':
                metadata = [
                    name
                    for name in archive.namelist()
                    if name.endswith('.dist-info/WHEEL')
                ]
                if len(metadata) != 1 or b'Tag: py3-none-win_amd64' not in (
                    archive.read(metadata[0])
                ):
                    raise ValueError('Native Windows wheel must use win_amd64 tag')
            for name in archive.namelist():
                path = destination / name
                if not path.resolve().is_relative_to(destination.resolve()):
                    raise ValueError(f'Unsafe wheel member: {name}')
                if '__pycache__' in path.parts or path.suffix in (
                    '.pyc',
                    '.ts',
                    '.rs',
                    '.cpp',
                    '.h',
                    '.obj',
                    '.lib',
                    '.pdb',
                    '.log',
                ):
                    raise ValueError(f'Unexpected distribution content: {name}')
            archive.extractall(destination)
        if sys.platform == 'win32':
            native_program = (
                'import sys,pathlib,json; '
                f'sys.path.insert(0,{str(destination)!r}); '
                'from maus.ui.windows.loader import load_native,verify_artifact; '
                'dll=load_native(); path=pathlib.Path(dll._name).resolve(); '
                f'assert path.is_relative_to({str(destination)!r}); '
                'data=verify_artifact(path.parent); '
                'assert "PySide6.QtGui" not in sys.modules; '
                'assert "PySide6.QtWidgets" not in sys.modules; '
                'print(json.dumps(data))'
            )
            result = subprocess.run(
                [sys.executable, '-I', '-c', native_program],
                cwd=destination,
                check=True,
                capture_output=True,
                text=True,
            )
            data = json.loads(result.stdout)
            print('Verified wheel DLL:', data['dll_sha256'])
        program = (
            'import sys,pathlib,importlib,pkgutil; '
            f'sys.path.insert(0,{str(destination)!r}); '
            'import maus; '
            f'assert pathlib.Path(maus.__file__).is_relative_to({str(destination)!r}); '
            'names=[m.name for m in pkgutil.walk_packages(maus.__path__,"maus.")]; '
            '[importlib.import_module(name) for name in names]; '
            'print("Wheel imports:",len(names),"version:",maus.__version__)'
        )
        subprocess.run(
            [sys.executable, '-I', '-c', program], cwd=destination, check=True
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wheel', nargs='?', type=Path)
    parser.add_argument('--sdist', type=Path, help='Rebuild and verify source archive')
    args = parser.parse_args()
    if args.sdist:
        check_sdist(args.sdist)
        return 0
    if args.wheel:
        wheel = args.wheel
    else:
        wheels = list((Path(__file__).resolve().parents[1] / 'dist').glob('*.whl'))
        if len(wheels) != 1:
            parser.error('Specify wheel when dist does not contain exactly one wheel')
        wheel = wheels[0]
    check_wheel(wheel)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
