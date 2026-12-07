"""Bind distributed file bytes to the runtime source snapshot used to build them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from build_support.native import sha256


def source_hashes(root: Path) -> dict[str, str]:
    paths = [
        path
        for path in (root / 'src/maus').rglob('*')
        if path.is_file()
        and path.suffix in ('.py', '.json', '.cpp', '.h')
        and 'bin' not in path.relative_to(root).parts
    ]
    paths += list((root / 'build_support').glob('*.py'))
    paths += list((root / 'build_support').glob('*.json'))
    paths += [
        root / name
        for name in (
            'pyproject.toml',
            'uv.lock',
            'setup.py',
            'MANIFEST.in',
            'scripts/build_desktop.py',
            'scripts/check_desktop.py',
            'scripts/check_wheel.py',
            'scripts/archive_desktop.py',
            'scripts/native/frozen_probe.py',
            'scripts/build_native.py',
            'scripts/native/generate_bindings.py',
        )
    ]
    return {
        path.relative_to(root).as_posix(): sha256(path) for path in sorted(set(paths))
    }


def tree_hashes(tree: Path) -> dict[str, str]:
    return {
        path.relative_to(tree).as_posix(): sha256(path)
        for path in sorted(tree.rglob('*'))
        if path.is_file() and path != tree / 'artifact.json'
    }


def write_manifest(
    tree: Path, sources: dict[str, str], *, native_windows: bool = False
) -> None:
    (tree / 'artifact.json').write_text(
        json.dumps(
            {
                'schema': 1,
                'frontend': 'native-windows' if native_windows else 'qt',
                'source_sha256': sources,
                'files': tree_hashes(tree),
            },
            indent=2,
        )
        + '\n',
        encoding='utf-8',
    )


def verify_manifest(tree: Path) -> dict[str, Any]:
    data = json.loads((tree / 'artifact.json').read_text(encoding='utf-8'))
    if data.get('schema') != 1 or data.get('files') != tree_hashes(tree):
        raise ValueError(f'Distribution bytes differ from artifact manifest: {tree}')
    return data
