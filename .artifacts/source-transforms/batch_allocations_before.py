"""Measure the remaining full-selection edit path using prebuilt packed input."""

from __future__ import annotations

import gc
import hashlib
import json
import tracemalloc
from pathlib import Path
from uuid import UUID

from maus.domain.packed import PackedEvents
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.domain.timeline import TimelineEditor

ROOT = Path(__file__).resolve().parents[2]
COUNT = 40_000
SOURCE = MausDataMap(
    Header('1.0', 'batch-source-review', COUNT * 7, (1920, 1080)),
    PackedEvents(
        Event(str(UUID(int=index)), index * 7,
              Grid((index % 1920) / 1920, (index % 1080) / 1080),
              Action('move', 'left', ()))
        for index in range(COUNT)
    ),
    Metadata((), '', ''),
)
IDS = tuple(event.id for event in SOURCE.events)


def main():
    source_path = ROOT / 'src/maus/domain/timeline.py'
    baseline = ROOT / '.artifacts/source-transforms/batch-timeline-before.py'
    if baseline.exists():
        assert baseline.read_bytes() == source_path.read_bytes()
    else:
        baseline.write_bytes(source_path.read_bytes())
    results = []
    for operation in ('select', 'shift_all'):
        editor = TimelineEditor(SOURCE)
        gc.collect()
        tracemalloc.start()
        try:
            if operation == 'select':
                editor.select(IDS)
            else:
                editor.shift(IDS, 1)
            retained, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        results.append({'operation': operation, 'retained_bytes': retained,
                        'peak_bytes': peak, 'output_events': len(editor.session.events),
                        'selection_count': len(editor.selection)})
        if operation == 'select':
            assert editor.session is SOURCE and editor.selection == frozenset(IDS)
        else:
            assert editor.session.events[0].time == 1
            assert editor.session.events[-1].time == (COUNT - 1) * 7 + 1
            editor.undo()
            assert editor.session is SOURCE
        del editor
    output = {
        'scope': 'Python allocations inside select or shift of all40000 events; packed input and requested IDs prebuilt; no process-memory or runtime-performance claim.',
        'source_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest(),
        'source': 'src/maus/domain/timeline.py',
        'preserved_source': baseline.relative_to(ROOT).as_posix(),
        'event_count': COUNT, 'results': results,
    }
    path = ROOT / '.artifacts/source-transforms/batch_allocations_before.json'
    path.write_text(json.dumps(output, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(output))


if __name__ == '__main__':
    main()
