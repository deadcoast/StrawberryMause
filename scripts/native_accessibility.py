"""Read the real Windows UI Automation bridge for this process's own desktop."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path


def check() -> dict:
    from PySide6.QtWidgets import QApplication

    from maus.application.controller import DesktopController
    from maus.platforms.windows import WindowsBackend
    from maus.ui.app import DesktopApplication
    from maus.ui.theme import apply_theme

    if sys.platform != 'win32':
        raise RuntimeError('Windows UI Automation requires a native Windows desktop')
    backend = WindowsBackend()
    app = QApplication([])
    if app.platformName() != 'windows':
        raise RuntimeError('Use QT_QPA_PLATFORM=windows for native acceptance')
    apply_theme(app)
    root = Path(__file__).resolve().parents[1]
    files = sorted((root / 'src/maus').rglob('*.py')) + [
        root / 'pyproject.toml', root / 'uv.lock',
        Path(__file__), Path(__file__).with_name('inspect_owned_accessibility.ps1'),
    ]

    def hashes() -> dict[str, str]:
        return {path.relative_to(root).as_posix(): hashlib.sha256(
            path.read_bytes()).hexdigest() for path in files}

    initial = hashes()
    with (tempfile.TemporaryDirectory(prefix='maus-accessibility-') as temporary,
          ExitStack() as resources):
        controller = DesktopController(backend, backend.displays(), Path(temporary))
        desktop = DesktopApplication(controller)
        child: subprocess.Popen[str] | None = None
        try:
            child_stdout = resources.enter_context(tempfile.TemporaryFile())
            child_stderr = resources.enter_context(tempfile.TemporaryFile())
            controller.insert()
            controller.select([controller.editor.session.events[0].id])
            nonce = secrets.token_hex(12)
            desktop.window.setWindowTitle(f'StrawberryMaus accessibility proof {nonce}')
            desktop.window.show()
            app.processEvents()
            child = subprocess.Popen([
                'powershell.exe', '-NoProfile', '-NonInteractive', '-File',
                str(files[-1]), '-TargetHandle', str(int(desktop.window.winId())),
                '-TargetProcess', str(os.getpid()), '-WindowNonce', nonce,
            ], stdout=child_stdout, stderr=child_stderr, text=True,
                encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic() + 30
            while child.poll() is None and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.005)
            if child.poll() is None:
                raise RuntimeError('Owned-window accessibility observation timed out')
            child.wait(timeout=2)
            child_stdout.seek(0)
            child_stderr.seek(0)
            output = child_stdout.read().decode('utf-8-sig')
            error = child_stderr.read().decode('utf-8', errors='replace')
            if child.returncode:
                raise RuntimeError(error.strip())
            result = json.loads(output)
            nodes = result['nodes']
            buttons = {node['name']: node for node in nodes
                       if node['control_type'] == 'ControlType.Button'
                       and not node['offscreen']}
            editable_names = {node['name'] for node in nodes
                              if node['keyboard_focusable'] and node['enabled']
                              and not node['offscreen'] and (
                                  node['value_readonly'] is False
                                  or node['range_readonly'] is False)}
            result['gates'] = {
                'record_named_enabled_invokable': any(
                    name.startswith('Record') and node['enabled']
                    and 'InvokePatternIdentifiers.Pattern' in node['patterns']
                    for name, node in buttons.items()),
                'save_named_enabled': any(name.startswith('Save') and node['enabled']
                                          for name, node in buttons.items()),
                'timeline_selection_exposed': any(
                    node['name'] == 'BerryTimeline: left move, 0 milliseconds, '
                    'event 1 of 1' and not node['offscreen'] for node in nodes),
                'editable_properties_exposed': {'Time', 'X', 'Y'} <= editable_names,
            }
            result.update(verified_at=datetime.now(UTC).isoformat(),
                          source_sha256=initial, source_stable=initial == hashes(),
                          limitations=['Read-only Windows UI Automation observation; '
                                       'does not certify a human Narrator workflow'])
            result['acceptance_passed'] = (all(result['gates'].values())
                                            and result['source_stable'])
        finally:
            if child is not None and child.poll() is None:
                child.terminate()
                child.wait(timeout=2)
            worker_stopped = controller.shutdown()
            controller.editor.mark_saved()
            desktop.window.close()
            desktop.overlay.close()
            app.processEvents()
        result['cleanup_complete'] = worker_stopped
        result['acceptance_passed'] = result['acceptance_passed'] and worker_stopped
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        default=Path('.PACER/evidence/windows-accessibility.json'))
    args = parser.parse_args()
    try:
        result = check()
    except Exception as error:
        result = {'acceptance_passed': False, 'error': str(error),
                  'verified_at': datetime.now(UTC).isoformat()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items()
                      if key not in ('nodes', 'source_sha256')}, indent=2))
    return 0 if result['acceptance_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
