"""Retained AST snapshot CLI runs against the installed Maus analysis package."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'ast_diff_cli.py'


@pytest.mark.parametrize('wrapped', [True, False])
def test_cli_reports_changes_outside_repository(
    tmp_path: Path, wrapped: bool
) -> None:
    old = [
        {'id': 'changed', 'content': 'before', 'path': 'src/a.py'},
        {'id': 'removed', 'content': 'gone', 'path': 'src/b.py'},
    ]
    new = [
        {'id': 'changed', 'content': 'after', 'path': 'src/a.py'},
        {'id': 'deep', 'content': 'added', 'path': 'src/deep/c.py'},
        {'id': 'root', 'content': 'added', 'path': 'README.md'},
    ]
    for name, nodes in [('old', old), ('new', new)]:
        (tmp_path / f'{name}.json').write_text(
            json.dumps({'nodes': nodes} if wrapped else nodes), encoding='utf-8'
        )
    environment = os.environ.copy()
    environment.pop('PYTHONPATH', None)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), 'old.json', 'new.json', '--json'],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['counts'] == {'added': 2, 'removed': 1, 'modified': 1}
    assert report['modified'][0]['new']['id'] == 'changed'
    assert report['removed'][0]['id'] == 'removed'
    assert [node['id'] for node in report['prioritized_insertions']] == ['root', 'deep']
