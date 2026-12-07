"""PAC041 causal allocation comparison using inert declarative plugin hooks.

The legacy function is the previous tuple-based implementation, restricted to
the three operations reviewed here. Both paths run through PluginManager with
the same immutable 40,000-event packed input; input construction is not measured.
"""

from __future__ import annotations

import gc
import hashlib
import json
import sys
import tracemalloc
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / 'src'))

import maus.application.extensions as extensions
from maus.domain.packed import PackedEvents
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.domain.timeline import TimelineEditor


def legacy_transform(session, operation):
    name = operation.operation
    events = session.events
    duration = session.header.duration
    if name in ('mirror_x', 'mirror_y'):
        events = tuple(
            replace(event, grid=Grid(
                1 - event.grid.x if name == 'mirror_x' else event.grid.x,
                1 - event.grid.y if name == 'mirror_y' else event.grid.y,
            ))
            for event in events
        )
    elif name == 'time_scale':
        factor = operation.value
        if not isinstance(factor, (int, float)):
            raise ValueError('time_scale requires a numeric divisor')
        events = tuple(replace(event, time=round(event.time / factor)) for event in events)
        duration = round(duration / factor)
    else:
        raise AssertionError('Probe only covers simple transforms')
    return replace(session, events=events, header=replace(
        session.header, duration=duration,
        checksum=session.header.checksum if events == session.events else None,
    ))


def main():
    count = 40000
    source = MausDataMap(
        Header('1.0', 'allocation', count, (1920, 1080)),
        PackedEvents(
            Event(
                f'{index:08x}-0000-4000-8000-{index:012x}', index,
                Grid((index % 1001) / 1000, (index % 997) / 996),
                Action('move', 'left', ()),
            )
            for index in range(count)
        ),
        Metadata((), '', ''),
    )
    current_transform = extensions._transform
    results = []
    for operation, factor, hook in (
        ('mirror_x', None, 'post_capture'),
        ('mirror_y', None, 'pre_playback'),
        ('time_scale', 2, 'pre_playback'),
        ('time_scale', 1, 'pre_playback'),
    ):
        manager = extensions.PluginManager((extensions.PluginManifest(
            'probe', '1.0.0', ('0.1.0',), ('1.0',), 0, ('session-transform',),
            (extensions.HookOperation(hook, operation, factor),),
        ),))
        for implementation, transform in (
            ('prior_tuple_algorithm', legacy_transform),
            ('current', current_transform),
        ):
            gc.collect()
            with patch.object(extensions, '_transform', transform):
                tracemalloc.start()
                try:
                    result = manager.transform(hook, source)
                    retained, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
            assert not result.diagnostics
            editor = TimelineEditor(source)
            editor.apply_session(result.session)
            changed = editor.can_undo
            if changed:
                editor.undo()
                assert editor.session is source
                editor.redo()
                assert editor.session is result.session
            results.append({
                'implementation': implementation, 'operation': operation,
                'factor': factor, 'hook': hook,
                'retained_bytes': retained, 'peak_bytes': peak,
                'result_events': type(result.session.events).__name__,
                'equal_to_source': result.session == source,
                'same_session_object': result.session is source,
                'adopted_events': type(editor.session.events).__name__,
                'undo_redo_verified': changed,
            })
            del result, editor
    print(json.dumps({
        'count': count,
        'scope': 'Traced Python allocations for simple plugin transforms; '
        'preconstructed source excluded; no native or desktop runtime',
        'source_sha256': hashlib.sha256((REPOSITORY /
            'src/maus/application/extensions.py').read_bytes()).hexdigest(),
        'results': results,
    }, indent=2))


if __name__ == '__main__':
    main()
