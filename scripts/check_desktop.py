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


def check(
    output: Path | None = None, *, native_windows: bool = False
) -> dict[str, object]:
    root = Path(__file__).resolve().parents[1]
    if native_windows and sys.platform != 'win32':
        raise ValueError('Native Windows checks require Windows')
    variant = 'native-desktop' if native_windows else 'desktop'
    output = (output if output is not None else root / 'dist' / variant).resolve()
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
    frontend = 'native-windows' if native_windows else 'qt'
    if any(item.get('frontend', 'qt') != frontend for item in manifests):
        raise ValueError('Artifact frontend differs from the requested check')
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
        gui_check: dict[str, object] = {}
        if native_windows:
            report = directory / 'native-gui.json'
            run(gui, '--hidden-smoke-test', '--probe-report', str(report))
            gui_check = json.loads(report.read_text(encoding='utf-8'))
            if (
                gui_check.get('success') is not True
                or gui_check.get('cleanup_complete') is not True
                or gui_check.get('windows_visible') is not False
                or gui_check.get('qt_gui_imported') is not False
                or gui_check.get('input_dispatched') is not False
            ):
                raise ValueError(f'Native hidden startup did not pass: {gui_check}')
            report = directory / 'native-video.json'
            run(
                gui,
                '--native-video-check',
                str(directory / 'example.maus'),
                str(report),
            )
            video_check = json.loads(report.read_text(encoding='utf-8'))
            if video_check.get('success') is not True:
                raise ValueError(f'Native bundled video check failed: {video_check}')
            gui_check['video'] = video_check
        else:
            run(gui, '--smoke-test')
        return {
            'platform': sys.platform,
            'version': version,
            'frontend': frontend,
            'outside_checkout': True,
            'checks': [
                'demo recording',
                'strict validation',
                'dry-run scheduling',
                'bundled FFmpeg MP4 export',
                'hidden native GUI startup and cleanup'
                if native_windows
                else 'offscreen GUI launch and exit',
            ],
            'native_input_injected': False,
            'native_library_checks': native_checks,
            'native_gui_check': gui_check,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--native-windows', action='store_true', help='Check opt-in native frontend'
    )
    parser.add_argument(
        '--root', type=Path, help='Extracted desktop artifact directory'
    )
    args = parser.parse_args()
    print(json.dumps(check(args.root, native_windows=args.native_windows), indent=2))


if __name__ == '__main__':
    main()
