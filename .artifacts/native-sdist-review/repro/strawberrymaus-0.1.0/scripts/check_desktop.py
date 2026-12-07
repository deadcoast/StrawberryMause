"""Exercise frozen GUI/CLI artifacts from a directory unrelated to the checkout."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from build_support.artifacts import verify_manifest  # noqa: E402


def check(output: Path | None = None) -> dict[str, object]:
    root = Path(__file__).resolve().parents[1]
    output = (output if output is not None else root / 'dist' / 'desktop').resolve()
    suffix = '.exe' if sys.platform == 'win32' else ''
    gui = (
        output / 'StrawberryMaus.app/Contents/MacOS/StrawberryMaus'
        if sys.platform == 'darwin'
        else output / 'StrawberryMaus' / ('StrawberryMaus' + suffix)
    )
    cli = output / 'maus' / ('maus' + suffix)
    manifests = [
        verify_manifest(output / name)
        for name in (
            'StrawberryMaus.app' if sys.platform == 'darwin' else 'StrawberryMaus',
            'maus',
        )
    ]
    if manifests[0]['source_sha256'] != manifests[1]['source_sha256']:
        raise ValueError('GUI and CLI were built from different source snapshots')
    for executable in (gui, cli):
        if not executable.is_file():
            raise ValueError(f'Build the required artifact first: {executable}')
    environment = os.environ.copy()
    environment.pop('PYTHONPATH', None)
    environment['QT_QPA_PLATFORM'] = 'offscreen'
    with tempfile.TemporaryDirectory(prefix='maus-frozen-check-') as temporary:
        directory = Path(temporary)

        def run(executable: Path, *arguments: str) -> str:
            result = subprocess.run(
                [str(executable), *arguments],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                timeout=45,
                check=True,
            )
            return result.stdout.strip()

        version = run(cli, '--version')
        native_checks = []
        if sys.platform == 'win32':
            for executable in (gui, cli):
                report = directory / f'{executable.stem}-native.json'
                run(executable, '--native-library-check', str(report))
                data = json.loads(report.read_text(encoding='utf-8'))
                if not Path(data['dll_path']).is_relative_to(output):
                    raise ValueError('Frozen application loaded DLL outside artifact')
                native_checks.append(data)
            if (
                native_checks[0]['source_fingerprint']
                != (native_checks[1]['source_fingerprint'])
            ):
                raise ValueError('GUI and CLI contain different native build inputs')
        run(cli, 'record', '--demo', '--duration', '.05', '--out', 'example.maus')
        run(cli, 'validate', 'example.maus')
        run(cli, 'play', 'example.maus', '--dry-run')
        run(
            cli,
            'export',
            'example.maus',
            '--out',
            'example.mp4',
            '--format',
            'mp4',
            '--width',
            '320',
            '--height',
            '180',
        )
        if (directory / 'example.mp4').stat().st_size < 100:
            raise ValueError('Frozen video export did not publish a real artifact')
        run(gui, '--smoke-test')
        return {
            'platform': sys.platform,
            'version': version,
            'outside_checkout': True,
            'checks': [
                'demo recording',
                'strict validation',
                'dry-run scheduling',
                'bundled FFmpeg MP4 export',
                'offscreen GUI launch and exit',
            ],
            'native_input_injected': False,
            'native_library_checks': native_checks,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root', type=Path, help='Extracted desktop artifact directory'
    )
    args = parser.parse_args()
    print(json.dumps(check(args.root), indent=2))


if __name__ == '__main__':
    main()
