"""Inert merge allocation/correctness probe; no platform imports or source edits."""

from __future__ import annotations

import gc
import hashlib
import json
import time
import tracemalloc
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from maus.domain.conflicts import merge_proposal
from maus.domain.packed import PackedEvents
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.domain.timeline import TimelineEditor


COUNT = 40_000


def source(start: int, count: int = COUNT) -> MausDataMap:
    return MausDataMap(
        Header('1.0', 'merge-source-probe', count * 7, (1920, 1080)),
        PackedEvents(
            Event(
                str(UUID(int=start + index)),
                index * 7,
                Grid((index % 1920) / 1920, (index % 1080) / 1080),
                Action('move', 'left', ()),
            )
            for index in range(count)
        ),
        Metadata((f'source-{start}',), 'Retain base notes', 'author'),
    )


def measure(label: str, operation: object) -> dict[str, object]:
    gc.collect()
    tracemalloc.start()
    started = time.perf_counter()
    try:
        output = operation()
        elapsed = time.perf_counter() - started
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    result = {
        'label': label,
        'retained_bytes': retained,
        'peak_bytes': peak,
        'elapsed_seconds': elapsed,
    }
    if isinstance(output, tuple):
        editor, mapping = output
        result['output_events'] = len(editor.session.events)
        result['id_map_entries'] = len(mapping)
        merged = editor.session
        editor.undo()
        assert editor.session is BASE
        editor.redo()
        assert editor.session is merged
    else:
        result['output_events'] = len(output.preview.events)
        result['diagnostics'] = len(output.diagnostics)
        assert output.before is BASE
        assert output.apply(BASE) is output.preview
        assert output.revert(output.preview) is BASE
    del output
    return result


BASE = source(0)
INCOMING = source(COUNT)


def merge() -> tuple[TimelineEditor, dict[str, str]]:
    editor = TimelineEditor(BASE)
    mapping = editor.merge(INCOMING)
    assert not editor.warnings
    assert editor.session.metadata.tags == (*BASE.metadata.tags, *INCOMING.metadata.tags)
    assert editor.session.metadata.description == BASE.metadata.description
    assert editor.session.header.duration == BASE.header.duration + INCOMING.header.duration
    assert len(mapping) == COUNT
    return editor, mapping


results = [
    measure('packed_merge_40k_into_40k_append', merge),
    measure('packed_keep_all_proposal_40k_into_40k_append', lambda: merge_proposal(BASE, INCOMING)),
]

staging: dict[str, object] = {}
original_commit = TimelineEditor._commit


def inspect_commit(self: TimelineEditor, proposed: object, description: str, **kwargs: object) -> None:
    changes = kwargs['changes']
    staging['changes_type'] = type(changes).__name__
    staging['changes_count'] = len(changes) if hasattr(changes, '__len__') else None
    staging['retained_bytes_before_commit'], staging['peak_bytes_before_commit'] = tracemalloc.get_traced_memory()
    staging['top_staging_allocations'] = [
        {'location': str(row.traceback[0]), 'bytes': row.size, 'allocations': row.count}
        for row in tracemalloc.take_snapshot().statistics('lineno')[:8]
    ]
    return original_commit(self, proposed, description, **kwargs)


gc.collect()
tracemalloc.start()
try:
    with patch.object(TimelineEditor, '_commit', inspect_commit):
        value = merge()
finally:
    tracemalloc.stop()
del value


# Count the actual membership work for validated tuple callers without timing noise.
tuple_scan: list[dict[str, int]] = []
original_contains = TimelineEditor._contains
for count in (100, 200):
    base = source(0, count)
    incoming = source(count, count)
    base = replace(base, events=tuple(base.events))
    comparisons = [0]

    def counted_contains(events: object, identifier: str) -> bool:
        if isinstance(events, tuple):
            for event in events:
                comparisons[0] += 1
                if event.id == identifier:
                    return True
            return False
        return original_contains(events, identifier)

    with patch.object(TimelineEditor, '_contains', staticmethod(counted_contains)):
        TimelineEditor(base).merge(incoming)
    tuple_scan.append({'base_events': count, 'incoming_events': count, 'identifier_comparisons': comparisons[0]})

payload = {
    'scope': 'Pure Python tracemalloc after prebuilding both packed sources; not RSS/hour/native acceptance',
    'source_hashes': {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (Path('src/maus/domain/timeline.py'), Path('src/maus/domain/conflicts.py'))
    },
    'source_events_each': COUNT,
    'results': results,
    'staging': staging,
    'tuple_membership_work': tuple_scan,
}
output = Path('.artifacts/source-transforms/merge_allocations_after.json')
assert not output.exists(), 'Preserve prior measurements'
output.write_text(json.dumps(payload, indent=2), encoding='utf-8')
print(json.dumps(payload, indent=2))
