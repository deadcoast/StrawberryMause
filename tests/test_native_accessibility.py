"""Actual Windows COM provider/hidden-HWND proof; no injected desktop input."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows native UIA contract')
@pytest.mark.parametrize('full_host', [False, True])
def test_hidden_native_accessibility_provider_and_owner_mailbox(
    full_host: bool,
) -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / 'scripts/native/build_accessibility_probe.py'),
         *(['--host'] if full_host else [])],
        cwd=root, capture_output=True, text=True, timeout=150,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    filename = 'proof-host.json' if full_host else 'proof.json'
    proof = json.loads((root / '.artifacts/native/accessibility' / filename)
                       .read_text('utf-8'))
    assert proof['source_stable'] and proof['exit_code'] == 0
    assert proof['visible_windows'] is False
    assert proof['input_injected'] is False
    assert proof['actual_host_dll'] is full_host
    assert 'UIA COM/owner-queue assertions passed' in proof['output']
