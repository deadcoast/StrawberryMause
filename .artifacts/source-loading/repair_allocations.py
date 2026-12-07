"""Compare Python repair allocations on the same preexisting damaged source."""

from __future__ import annotations

import gc
import hashlib
import importlib.util
import json
import sys
import tracemalloc
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))

from maus.application.integrity import repair_session
from maus.domain.session import events_checksum

BASELINE = ROOT / '.artifacts/source-loading/pac043-integrity-before.py'
assert hashlib.sha256(BASELINE.read_bytes()).hexdigest() == (
    '058411e4a64a6f117458a9da79e820fb99ddacdf2c523fddd7abe12ef4d71046'
)
spec = importlib.util.spec_from_file_location('maus.application._repair_before', BASELINE)
assert spec is not None and spec.loader is not None
baseline = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = baseline
spec.loader.exec_module(baseline)


def measure(repair, path):
    gc.collect()
    tracemalloc.start()
    try:
        result = repair(path)
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return {
        'recovered_events': len(result.session.events),
        'issues': result.issues,
        'header': asdict(result.session.header),
        'events_checksum': events_checksum(result.session.events),
        'retained_bytes': retained,
        'peak_bytes': peak,
        'events_type': type(result.session.events).__name__,
    }


def main():
    path = ROOT / '.artifacts/source-loading/repair-baseline.maus'
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    old = measure(baseline.repair_session, path)
    new = measure(repair_session, path)
    semantics = ('recovered_events', 'issues', 'header', 'events_checksum')
    assert all(old[key] == new[key] for key in semantics)
    source_preserved = before == hashlib.sha256(path.read_bytes()).hexdigest()
    assert source_preserved
    paths = (
        'src/maus/application/integrity.py',
        'src/maus/application/repair_reader.py',
        'src/maus/application/recovery_events.py',
        'src/maus/application/recording_journal.py',
    )
    output = {
        'scope': 'Python allocations inside diagnostic repair; same preexisting '
        '40k-event input with one invalid coordinate; one baseline and one current run',
        'input_bytes': path.stat().st_size,
        'input_sha256': before,
        'source_preserved': source_preserved,
        'baseline': old,
        'current': new,
        'source_sha256': {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in paths
        },
    }
    text = json.dumps(output, indent=2)
    (ROOT / '.artifacts/source-loading/repair_allocations.json').write_text(
        text + '\n', encoding='utf-8'
    )
    print(text)


if __name__ == '__main__':
    main()
