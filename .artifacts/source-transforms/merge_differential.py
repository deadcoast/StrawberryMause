"""Compare merge semantics against preserved source with deterministic UUIDs."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import sys
import uuid
from dataclasses import replace
from itertools import count
from pathlib import Path
from unittest.mock import patch

from maus.domain import conflicts
from maus.domain.packed import PackedEvents
from maus.domain.session import (
    MAX_INTEGER,
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    with_checksum,
)
from maus.domain.timeline import TimelineEditor

ROOT = Path(__file__).resolve().parents[2]
BASELINES = {
    '.artifacts/source-transforms/merge-timeline-before.py':
        '9076cacd3a2ca5738eee98c96a0d1693d4828cbcfed9e558027d788d298b78c9',
    '.artifacts/source-transforms/merge-conflicts-before.py':
        '91fb45d0352fedf748483005877952158d22f0c6af1a75ca2f6ecc59e4efb34f',
}


def preserved(name, path):
    source = ROOT / path
    assert hashlib.sha256(source.read_bytes()).hexdigest() == BASELINES[path]
    spec = importlib.util.spec_from_file_location('maus.domain.' + name, source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


OLD_TIMELINE = preserved('_merge_before', next(iter(BASELINES)))
OLD_CONFLICTS = preserved('_conflict_merge_before', list(BASELINES)[1])
OLD_CONFLICTS.TimelineEditor = OLD_TIMELINE.TimelineEditor


def state(editor):
    history = lambda edits: tuple(
        (edit.before, edit.after, edit.selection_before, edit.selection_after,
         edit.description) for edit in edits
    )
    return (editor.session, editor.selection, editor.warnings, editor.dirty,
            history(editor._undo), history(editor._redo))


def merge_outcome(editor_type, base, incoming, offset):
    editor = editor_type(base)
    editor.select(event.id for event in list(base.events)[:2])
    editor.set_metadata(replace(base.metadata, description='redo marker'))
    editor.undo()
    editor.warnings = ('existing diagnostic',)
    original = state(editor)
    try:
        mapping = editor.merge(incoming, offset_ms=offset)
    except Exception as error:
        assert state(editor) == original
        assert editor.session is base
        return ('error', type(error).__name__, str(error), state(editor))
    accepted = state(editor)
    editor.undo()
    undone = state(editor)
    editor.redo()
    return ('ok', mapping, accepted, undone, state(editor))


def proposal_outcome(module, base, incoming, offset, policy):
    try:
        proposal = module.merge_proposal(base, incoming, offset_ms=offset, policy=policy)
    except Exception as error:
        return ('error', type(error).__name__, str(error))
    assert proposal.before is base
    assert proposal.apply(base) is proposal.preview
    assert proposal.revert(proposal.preview) is base
    return ('ok', proposal.before, proposal.preview, proposal.removed_ids,
            proposal.diagnostics)


def generated(rng, identifiers):
    size = rng.randrange(13)
    near_max = rng.randrange(8) == 0
    times = sorted(rng.randrange(31) for _ in range(size))
    if near_max:
        times = [MAX_INTEGER - 30 + value for value in times]
    ids = rng.sample(identifiers, size)
    events = tuple(
        Event(identifier, time, Grid(rng.choice((0.0, -0.0, 0.25, 1.0)),
                                     rng.choice((0.0, 0.75, 1.0))),
              Action(rng.choice(('move', 'click', 'drag', 'release')),
                     rng.choice(('left', 'right', 'middle')),
                     rng.choice(((), ('alt',), ('ctrl', 'shift')))))
        for identifier, time in zip(ids, times)
    )
    duration = min(MAX_INTEGER, (times[-1] if times else 0) + rng.randrange(8))
    result = MausDataMap(
        Header('1.0', 'merge-differential', duration, (1920, 1080), (-1920, 0)),
        PackedEvents(events) if rng.randrange(2) else events,
        Metadata(tuple(rng.sample(('a', 'b', 'c'), rng.randrange(4))),
                 rng.choice(('', 'notes')), 'source'),
    )
    checksum = rng.randrange(3) == 0
    # Unpaired surrogate IDs are accepted by the in-memory contract, but RFC8785
    # intentionally cannot checksum them. Keep them in unchecksummed cases.
    return with_checksum(result) if checksum and '\ud800' not in ids else result


def deterministic(operation):
    sequence = count()
    # Repeated candidate UUIDs intentionally collide with base and later incoming
    # original IDs before the next available spelling is assigned.
    with patch.object(uuid, 'uuid4', lambda: uuid.UUID(int=next(sequence))):
        return operation()


def main():
    seed = 44044
    rng = random.Random(seed)
    identifiers = ([f'id-{index}' for index in range(10)]
                   + [str(uuid.UUID(int=index)) for index in range(10)]
                   + ['\ud800', 'Case', 'case', 'λ'])
    offsets = [None, 0, -1, 1, -20, 20, MAX_INTEGER, -MAX_INTEGER,
               MAX_INTEGER + 1, -MAX_INTEGER - 1, True, 0.0, '0']
    digest = hashlib.sha256()
    mismatches = []
    outcomes = {'merge_ok': 0, 'merge_error': 0, 'proposal_ok': 0, 'proposal_error': 0}
    for case in range(3000):
        base, incoming = generated(rng, identifiers), generated(rng, identifiers)
        offset = rng.choice(offsets)
        policy = rng.choice((None, 'keep-longest', 'prefer-latest', 'invalid'))
        before = (base.to_json(), incoming.to_json())
        wire = json.dumps([*before, offset, policy], ensure_ascii=True).encode('utf-8')
        digest.update(wire)
        for label, old, new in (
            ('merge', lambda: merge_outcome(OLD_TIMELINE.TimelineEditor, base, incoming, offset),
             lambda: merge_outcome(TimelineEditor, base, incoming, offset)),
            ('proposal', lambda: proposal_outcome(OLD_CONFLICTS, base, incoming, offset, policy),
             lambda: proposal_outcome(conflicts, base, incoming, offset, policy)),
        ):
            expected, actual = deterministic(old), deterministic(new)
            outcomes[label + '_' + actual[0]] += 1
            if expected != actual:
                mismatches.append({'case': case, 'operation': label,
                                   'wire': wire.decode('utf-8'),
                                   'expected': repr(expected), 'actual': repr(actual)})
        assert before == (base.to_json(), incoming.to_json())
    sources = ['src/maus/domain/timeline.py', 'src/maus/domain/conflicts.py', *BASELINES]
    result = {
        'seed': seed, 'input_pairs': 3000, 'comparisons': 6000, 'outcomes': outcomes,
        'mismatches': len(mismatches), 'details': mismatches,
        'input_sha256': digest.hexdigest(),
        'source_sha256': {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                          for path in sources},
        'scope': 'Exact baseline/current merge maps, sessions, diagnostics, selection, history, dirty state and failures; conflict policies and apply/revert; mixed packed/tuple sources, duplicate IDs, deterministic UUID collisions, ties, checksums, tags, portable limits and invalid offsets. Original source values remain unchanged.',
    }
    target = ROOT / '.artifacts/source-transforms/merge_differential.json'
    target.write_text(json.dumps(result, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'details'}))


if __name__ == '__main__':
    main()
