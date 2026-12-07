"""Archive native distributions and exercise their extracted delivered contents.

macOS uses tar.gz so executable modes and framework symlinks survive artifact
upload. Windows uses ZIP. GitHub's upload-artifact normalizes raw-file modes;
upload these completed archives, never the unarchived macOS application tree.
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from build_support.artifacts import verify_manifest  # noqa: E402


def archive_desktop(
    output: Path, *, platform_name: str = sys.platform, native_windows: bool = False
) -> Path:
    output = output.resolve()
    if platform_name not in ('win32', 'darwin'):
        raise ValueError('Native archives require Windows or macOS')
    if native_windows and platform_name != 'win32':
        raise ValueError('The native Windows frontend requires Windows')
    required = (
        ('StrawberryMaus.app/Contents/MacOS/StrawberryMaus', 'maus/maus')
        if platform_name == 'darwin'
        else ('StrawberryMaus/StrawberryMaus.exe', 'maus/maus.exe')
    )
    for name in required:
        if not (output / name).is_file():
            raise ValueError(f'Missing desktop artifact: {name}')
    manifests = [verify_manifest(output / Path(name).parts[0]) for name in required]
    if manifests[0]['source_sha256'] != manifests[1]['source_sha256']:
        raise ValueError('GUI and CLI were built from different source snapshots')
    frontend = 'native-windows' if native_windows else 'qt'
    if any(item.get('frontend', 'qt') != frontend for item in manifests):
        raise ValueError('Artifact frontend differs from the requested archive')
    target = output.parent / (
        'StrawberryMaus-macos.tar.gz'
        if platform_name == 'darwin'
        else 'StrawberryMaus-native-windows.zip'
        if native_windows
        else 'StrawberryMaus-windows.zip'
    )
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
        staging = Path(temporary.name)
    try:
        if platform_name == 'darwin':
            with tarfile.open(staging, 'w:gz', dereference=False) as archive:
                archive.add(output, arcname='desktop')
        else:
            with zipfile.ZipFile(staging, 'w', zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(output.rglob('*')):
                    if path.is_symlink():
                        raise ValueError('Windows ZIP input must not contain symlinks')
                    archive.write(path, Path('desktop') / path.relative_to(output))
        with staging.open('r+b') as stream:
            os.fsync(stream.fileno())
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)
    return target


def extract_archive(archive: Path, destination: Path) -> Path:
    """Extract into a new directory; refuse path escapes and special files."""
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    if archive.name.endswith('.tar.gz'):
        # The data filter rejects links outside destination while retaining
        # relative framework links and executable permission bits inside it.
        with tarfile.open(archive, 'r:gz') as contents:
            contents.extractall(destination, filter='data')
    elif archive.suffix.lower() == '.zip':
        with zipfile.ZipFile(archive) as contents:
            for member in contents.infolist():
                if (
                    not (destination / member.filename)
                    .resolve()
                    .is_relative_to(destination)
                ):
                    raise ValueError(
                        f'Archive member escapes destination: {member.filename}'
                    )
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise ValueError('Windows ZIP archive contains a symlink')
            contents.extractall(destination)
    else:
        raise ValueError('Expected a native .zip or .tar.gz archive')
    desktop = destination / 'desktop'
    if not desktop.is_dir():
        raise ValueError('Archive is missing the desktop application directory')
    return desktop


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--native-windows', action='store_true', help='Archive opt-in native frontend'
    )
    parser.add_argument(
        '--root',
        type=Path,
    )
    parser.add_argument(
        '--verify',
        action='store_true',
        help='Run frozen GUI/CLI checks after extracting the archive',
    )
    args = parser.parse_args()
    variant = 'native-desktop' if args.native_windows else 'desktop'
    output = args.root or ROOT / 'dist' / variant
    archive = archive_desktop(output, native_windows=args.native_windows)
    if args.verify:
        with tempfile.TemporaryDirectory(prefix='maus-delivery-check-') as temporary:
            desktop = extract_archive(archive, Path(temporary) / 'unpacked')
            subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name('check_desktop.py')),
                    '--root',
                    str(desktop),
                    *(['--native-windows'] if args.native_windows else []),
                ],
                check=True,
            )
    print(archive)


if __name__ == '__main__':
    main()
