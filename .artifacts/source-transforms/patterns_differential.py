"""Reproducible pure differential against the hash-verified PAC042 baseline."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))

from maus.domain import patterns
from maus.domain.packed import PackedEvents
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata

BASELINE = ROOT / '.artifacts/source-transforms/pac042-patterns-before.py'
assert hashlib.sha256(BASELINE.read_bytes()).hexdigest() == (
    'd7d915598cbf61443e897235f596a0d5519b2d3d4516b37c9d18eb9a85b6b955'
)
spec = importlib.util.spec_from_file_location('pac042_baseline', BASELINE)
assert spec is not None and spec.loader is not None
baseline = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = baseline
spec.loader.exec_module(baseline)


def outcome(analyze, source):
    try:
        result = analyze(source)
    except Exception as error:
        return ('error', type(error).__name__, str(error))
    return (
        'ok',
        tuple((v.event_groups, v.start_times_ms, v.duration_ms)
              for v in result.repeated_workflows),
        tuple((p.before is source, p.preview, p.removed_ids, p.reason)
              for p in result.suggestions),
    )


def main():
    seed = 42042
    rng = random.Random(seed)
    digest = hashlib.sha256()
    passed = rejected = 0
    for case in range(5000):
        events = []
        instant = 0
        if case < 4000:
            for index in range(rng.randrange(33)):
                instant += rng.choice((0, 0, 1, 5))
                events.append(Event(
                    f'{case}-{index}-\U0001f353', instant,
                    Grid(rng.choice((0, -0.0, .5, 1)), rng.choice((0, .5, 1))),
                    Action(rng.choice(('move', 'click', 'drag', 'release')),
                           rng.choice(('left', 'right', 'middle')),
                           rng.choice(((), ('ctrl',), ('ctrl', 'shift'), ('shift', 'ctrl')))),
                ))
        else:
            variants = []
            for variant in range(3):
                grid = Grid(rng.choice((0, -0.0, .5, 1)), rng.choice((0, .5, 1)))
                modifiers = rng.choice(((), ('alt',), ('ctrl', 'shift'), ('shift', 'ctrl')))
                button = rng.choice(('left', 'right', 'middle'))
                variants.append((grid, modifiers, button, rng.choice((0, 1, 10))))
            for group, choice in enumerate((0, 1, 2, 0, 1, 2)):
                grid, modifiers, button, step = variants[choice]
                for index, kind in enumerate(('click', 'drag', 'drag', 'drag', 'release')):
                    instant = group * 100 + index * step
                    events.append(Event(f'{group}-{index}', instant, grid,
                                        Action(kind, button, modifiers)))
        source = MausDataMap(Header('1.0', 'differential', instant + 10, (100, 100)),
                             tuple(events) if case % 2 else PackedEvents(events),
                             Metadata(('exact',), 'kept', 'author'))
        digest.update(source.to_json(indent=None).encode('utf-8'))
        expected = outcome(baseline.analyze_patterns, source)
        actual = outcome(patterns.analyze_patterns, source)
        assert actual == expected, (case, expected, actual)
        passed += actual[0] == 'ok'
        rejected += actual[0] == 'error'
    result = dict(seed=seed, cases=5000, accepted=passed, rejected=rejected,
                  mismatches=0, input_sha256=digest.hexdigest(),
                  source_sha256={p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest()
                                 for p in ('src/maus/domain/patterns.py',
                                           '.artifacts/source-transforms/pac042-patterns-before.py')},
                  scope='Pure exact result/error comparison on generated short sessions; '
                        'alternating packed/tuple inputs, signed zero, ties, modifiers, '
                        'buttons, incomplete/invalid gestures and repeated patterns. '
                        'No performance or desktop claim.')
    (ROOT / '.artifacts/source-transforms/patterns_differential.json').write_text(
        json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
