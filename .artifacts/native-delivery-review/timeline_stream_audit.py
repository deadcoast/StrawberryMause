"""Seeded comparison of the previous collision algorithm and streaming commits."""
from pathlib import Path
import hashlib
import json
import random
import sys
from dataclasses import replace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata, MAX_INTEGER
from maus.domain.timeline import TimelineEditor

INPUTS = ('src/maus/domain/timeline.py', 'src/maus/domain/packed.py', 'src/maus/domain/session.py')
def sources():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in INPUTS}

before = sources()
rng = random.Random(714)
for trial in range(2500):
    base = MAX_INTEGER - 15 if trial % 4 == 0 else 0
    count = rng.randrange(1, 18)
    events = tuple(Event(str(i), timestamp, Grid(.5, .5), Action('move', 'left', ()))
        for i, timestamp in enumerate(sorted(base + rng.randrange(16) for _ in range(count))))
    original = MausDataMap(Header('1.0', '2026-09-14', MAX_INTEGER, (10, 10)), events, Metadata((), '', ''))
    changes = {event.id: replace(event, time=base + rng.randrange(16))
        for event in events if rng.randrange(3) == 0}
    proposed = [changes.get(event.id, event) for event in events]
    occupied = {event.time for event in proposed if event.id not in changes}
    expected, warnings, failed = [], [], False
    try:
        for event in sorted(proposed, key=lambda event: event.time):
            if event.id in changes:
                position = event.time
                while position in occupied:
                    position += 1
                if position != event.time:
                    warnings.append(f'Event {event.id} moved from {event.time} to {position} ms to avoid a collision.')
                    event = replace(event, time=position)
                occupied.add(event.time)
            expected.append(event)
        expected.sort(key=lambda event: event.time)
    except ValueError:
        failed = True
    editor = TimelineEditor(original)
    try:
        editor._commit((event for event in events if event.id not in changes),
            'audit', changes=changes.values())
    except ValueError:
        assert failed, (trial, 'unexpected error')
        assert editor.session is original and not editor.can_undo
    else:
        assert not failed, (trial, 'missing failure')
        assert tuple(editor.session.events) == tuple(expected), (trial, 'result mismatch')
        assert editor.warnings == tuple(warnings), (trial, 'warning mismatch')
        editor.undo()
        assert editor.session is original
assert before == sources(), 'Sources changed during audit'
report = {'passed': True, 'cases': 2500, 'seed': 714, 'source_stable': True,
    'checks': ['changed timestamp order', 'loaded simultaneous events', 'collision warnings',
        'MAX_INTEGER overflow rejection', 'failure atomicity', 'exact undo identity'],
    'source_sha256': before,
    'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    'native_windows_created': False, 'input_dispatched': False}
text = json.dumps(report, indent=2) + '\n'
Path(__file__).with_suffix('.json').write_text(text, encoding='utf-8')
Path(__file__).with_suffix('.log').write_text(text, encoding='utf-8')
print(text)
