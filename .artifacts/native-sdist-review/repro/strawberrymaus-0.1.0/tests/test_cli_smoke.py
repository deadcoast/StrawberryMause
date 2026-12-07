from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def run(cmd: list[str], env: dict[str, str] | None = None) -> int:
    return subprocess.call(cmd, env=env)  # nosec - local test runner


def test_capture_validate_playback_stub(tmp_path: Path) -> None:
    env = {**dict(PATH=str(Path(sys.executable).parent)), **dict(PYTHONPATH='src')}
    out = tmp_path / 'out.maus.json'
    rc = run(
        [
            sys.executable,
            'scripts/capture_pipeline.py',
            '--capture',
            'stub',
            '--out',
            str(out),
        ],
        env=env,
    )
    assert rc == 0 and out.exists()
    rc = run([sys.executable, 'scripts/maus_validate.py', str(out)], env=env)
    assert rc == 0
    rc = run(
        [
            sys.executable,
            'scripts/maus_playback.py',
            str(out),
            '--speed',
            '10.0',
            '--dry-run',
        ],
        env=env,
    )
    assert rc == 0


def test_legacy_capture_preserves_equals_style_options(tmp_path: Path) -> None:
    output = tmp_path / 'specified.maus'
    script = Path(__file__).parents[1] / 'scripts/capture_pipeline.py'
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            '--capture=stub',
            f'--out={output}',
            '--duration=0.003',
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert output.exists()
