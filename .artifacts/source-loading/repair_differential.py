"""Compare diagnostic repair candidates and issues against preserved PAC043 source."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))

from maus.application.integrity import repair_session

BASELINE = ROOT / '.artifacts/source-loading/pac043-integrity-before.py'
assert hashlib.sha256(BASELINE.read_bytes()).hexdigest() == (
    '058411e4a64a6f117458a9da79e820fb99ddacdf2c523fddd7abe12ef4d71046'
)
spec = importlib.util.spec_from_file_location('maus.application._repair_before', BASELINE)
assert spec is not None and spec.loader is not None
baseline = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = baseline
spec.loader.exec_module(baseline)

HEADER = '{"version":"1.0","created":"test","duration":100,"resolution":[10,20]}'
EVENT = ('{"id":"one","time":10,"grid":{"x":0.25,"y":0.75},'
         '"action":{"type":"move","button":"left","modifiers":[]}}')
EVENTS = '[' + EVENT + ',' + EVENT.replace('one', 'two').replace('"time":10', '"time":20') + ']'
DOCUMENT = '{"header":' + HEADER + ',"events":' + EVENTS + ',"metadata":{}}'


def outcome(repair, path):
    try:
        result = repair(path)
    except Exception as error:
        return ('error', type(error).__name__, str(error))
    return ('ok', result.session, result.issues)


def main():
    seed = 43043
    rng = random.Random(seed)
    bases = [
        DOCUMENT,
        '{"events":' + EVENTS + ',"header":' + HEADER + '}',
        '{"header":null,' + DOCUMENT[1:],
        '{"events":[null],' + DOCUMENT[1:],
        DOCUMENT.replace(EVENTS, '[' + EVENT + ',' + EVENT + ']'),
    ]
    values = ['null', 'true', 'false', '0', '01', '1e', 'NaN', 'Infinity',
              '[]', '{}', '"x"', '[null]', '["}"]', '[{}]', '"\\ud800"']
    wires = [
        '{' + json.dumps(key) + ':' + value + ',' + DOCUMENT[1:]
        for value in values
        for key in ('header', 'metadata', 'events', 'unknown')
    ]
    wires += [DOCUMENT[:index] for index in range(len(DOCUMENT) + 1)]
    for _ in range(4000):
        wire = rng.choice(bases)
        start = rng.randrange(len(wire) + 1)
        end = min(len(wire), start + rng.randrange(5))
        text = rng.choice(('', ' ', '\u00a0', ':', ',', '}', ']', '"', '\\',
                           '0', '1e2', '\t', rng.choice(values)))
        wires.append(wire[:start] + text + wire[end:])
    path = ROOT / '.artifacts/source-loading/repair-differential-case.maus'
    digest = hashlib.sha256()
    mismatches = []
    diagnostics = []
    accepted = rejected = 0
    for case, wire in enumerate(wires):
        body = wire.encode('utf-8')
        digest.update(body)
        path.write_bytes(body)
        expected = outcome(baseline.repair_session, path)
        actual = outcome(repair_session, path)
        assert path.read_bytes() == body, 'Repair changed source bytes'
        if actual[0] != expected[0] or actual[1] != expected[1]:
            mismatches.append({'case': case, 'wire': wire,
                               'before': repr(expected), 'after': repr(actual)})
        elif actual[2] != expected[2]:
            diagnostics.append({'case': case, 'wire': wire,
                                'before': expected[2], 'after': actual[2]})
        accepted += actual[0] == 'ok'
        rejected += actual[0] == 'error'
    result = dict(seed=seed, cases=len(wires), accepted=accepted, rejected=rejected,
                  candidate_mismatches=len(mismatches), diagnostic_differences=len(diagnostics),
                  candidates=mismatches, diagnostics=diagnostics,
                  input_sha256=digest.hexdigest(),
                  source_sha256={p:hashlib.sha256((ROOT / p).read_bytes()).hexdigest()
                                 for p in ('src/maus/application/integrity.py',
                                           '.artifacts/source-loading/pac043-integrity-before.py')},
                  scope='Pure damaged-text repair differential and source preservation; '
                        'diagnostic differences are reported separately for review.')
    (ROOT / '.artifacts/source-loading/repair_differential.json').write_text(
        json.dumps(result, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
    print(json.dumps({key:value for key,value in result.items()
                      if key not in ('candidates', 'diagnostics')}))


if __name__ == '__main__':
    main()
