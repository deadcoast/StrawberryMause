from __future__ import annotations

import importlib.util
import json
from dataclasses import replace
from pathlib import Path

import pytest

from maus.application.extensions import PluginManager, PluginManifest
from maus.cli import demo_session
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.packed import PackedEvents
from maus.domain.session import (
    Action,
    Event,
    Grid,
    Header,
    MausDataMap,
    Metadata,
    with_checksum,
)
from maus.domain.timeline import TimelineEditor


def test_restricted_extensions_module_is_available() -> None:
    assert importlib.util.find_spec('maus.application.extensions') is not None


def manifest(
    name: str = 'test', priority: int = 0, **changes: object
) -> PluginManifest:
    data: dict[str, object] = {
        'name': name,
        'version': '1.0.0',
        'app_versions': ['0.1.0'],
        'schema_versions': ['1.0', '1.0.0'],
        'priority': priority,
        'capabilities': ['metadata'],
        'hooks': {'post_capture': [{'operation': 'add_tag', 'value': name}]},
    }
    data.update(changes)
    return PluginManifest.from_json(json.dumps(data))


def test_order_enable_unregister_and_source_preservation() -> None:
    source = with_checksum(demo_session(ScreenSpec(100, 100), 30))
    manager = PluginManager((manifest('z', 1), manifest('b'), manifest('a')))
    transformed = manager.transform('post_capture', source)
    assert transformed.session.metadata.tags[-3:] == ('a', 'b', 'z')
    assert transformed.session.header.checksum == source.header.checksum
    assert source.metadata.tags == ('demo', 'synthetic')
    manager.enable('b', False)
    assert manager.transform('post_capture', source).session.metadata.tags[-2:] == (
        'a',
        'z',
    )
    manager.unregister('a')
    assert [plugin.name for plugin in manager.plugins] == ['b', 'z']


@pytest.mark.parametrize('capability', ['network', 'filesystem', 'python', 'shell'])
def test_unsupported_capabilities_are_rejected(capability: str) -> None:
    with pytest.raises(ValueError, match='Unsupported capability'):
        manifest(capabilities=[capability])


def test_unknown_executable_fields_and_wrong_hooks_are_rejected() -> None:
    with pytest.raises(ValueError):
        manifest(code='import os; os.system("unsafe")')
    with pytest.raises(ValueError):
        manifest(hooks={'post_capture': [{'operation': 'exec', 'value': 'unsafe'}]})
    with pytest.raises(ValueError):
        manifest(
            hooks={'pre_capture': [{'operation': 'add_tag', 'value': 'wrong phase'}]}
        )
    with pytest.raises(ValueError):
        manifest(hooks={'post_capture': [{'operation': [], 'value': 'bad type'}]})


def test_manifest_compatibility_and_capability_registration() -> None:
    with pytest.raises(ValueError, match='incompatible'):
        PluginManager((manifest(app_versions=['9.0.0']),))
    with pytest.raises(ValueError, match='Missing named capability'):
        manifest(capabilities=[])
    with pytest.raises(ValueError, match='Duplicate plugin'):
        PluginManager((manifest(), manifest()))


@pytest.mark.parametrize('schema', ['1.0', '1.0.0'])
def test_plugin_schema_aliases_register_and_transform(schema: str) -> None:
    plugin = manifest(schema_versions=[schema])
    manager = PluginManager((plugin,))
    source = demo_session(ScreenSpec(100, 100), 30)
    for version in ('1.0', '1.0.0'):
        session = replace(source, header=replace(source.header, version=version))
        result = manager.transform('post_capture', session)
        assert result.session.metadata.tags[-1] == 'test'
        assert result.diagnostics == ()


@pytest.mark.parametrize('hook', ['post_capture', 'pre_playback', 'export'])
def test_session_hooks_report_actual_schema_mismatch_and_continue(hook: str) -> None:
    operation = (
        {'operation': 'export_format', 'value': 'json'}
        if hook == 'export'
        else {'operation': 'add_tag', 'value': 'compatible'}
    )
    capability = 'export' if hook == 'export' else 'metadata'
    incompatible = manifest(
        'incompatible',
        -1,
        schema_versions=['2.0.0'],
        capabilities=[capability],
        hooks={hook: [operation]},
    )
    compatible = manifest(
        'compatible',
        schema_versions=['1.0', '2.0.0'],
        capabilities=[capability],
        hooks={hook: [operation]},
    )
    manager = PluginManager((incompatible, compatible), schema_version='2.0.0')
    source = demo_session(ScreenSpec(100, 100), 30)
    if hook == 'export':
        exported = manager.export(source, 'json')
        assert exported.artifact is not None
        diagnostics = exported.diagnostics
    else:
        transformed = manager.transform(hook, source)
        assert transformed.session.metadata.tags[-1] == 'compatible'
        diagnostics = transformed.diagnostics
    assert len(diagnostics) == 1
    assert diagnostics[0].plugin == 'incompatible'
    assert 'schema 1.0' in diagnostics[0].message


def test_drop_button_filters_complete_stream_but_keeps_free_motion() -> None:
    plugin = manifest(
        capabilities=['event-filter'],
        hooks={'pre_capture': [{'operation': 'drop_button', 'value': 'right'}]},
    )
    manager = PluginManager((plugin,))
    for kind in ('click', 'drag', 'release'):
        result = manager.pre_capture(RawMouseEvent(0, 0, 'right', kind, (), 0))
        assert result.event is None
    move = RawMouseEvent(0, 0, 'left', 'move', (), 0)
    assert manager.pre_capture(move).event is move


def test_hook_failure_rolls_back_plugin_and_continues_with_diagnostics() -> None:
    bad = manifest(
        'bad',
        capabilities=['metadata', 'session-transform'],
        hooks={
            'pre_playback': [
                {'operation': 'add_tag', 'value': 'must rollback'},
                {'operation': 'time_scale', 'value': 1e-320},
            ]
        },
    )
    good = manifest(
        'good',
        1,
        hooks={'pre_playback': [{'operation': 'add_tag', 'value': 'survives'}]},
    )
    source = demo_session(ScreenSpec(100, 100), 30)
    result = PluginManager((bad, good)).transform('pre_playback', source)
    assert result.session.metadata.tags == (*source.metadata.tags, 'survives')
    assert len(result.diagnostics) == 1 and result.diagnostics[0].plugin == 'bad'
    assert result.session.events == source.events


def test_coordinate_transform_clears_prior_events_checksum() -> None:
    source = with_checksum(demo_session(ScreenSpec(100, 100), 30))
    plugin = manifest(
        capabilities=['session-transform'],
        hooks={'post_capture': [{'operation': 'mirror_x'}]},
    )
    result = PluginManager((plugin,)).transform('post_capture', source)
    assert result.session.events[0].grid.x == 0.75
    assert result.session.header.checksum is None
    assert source.header.checksum is not None


def test_manifest_loading_requires_opt_in_and_reports_bad_files(tmp_path: Path) -> None:
    with pytest.raises(PermissionError, match='opt-in'):
        PluginManager().load_directory(tmp_path)
    (tmp_path / 'bad.maus-plugin.json').write_text('{bad json', encoding='utf-8')
    (tmp_path / 'oversize.maus-plugin.json').write_text(' ' * 65537, encoding='utf-8')
    results = PluginManager(allow_manifest_files=True).load_directory(tmp_path)
    assert len(results) == 2
    assert all(result.hook == 'load' for result in results)


def test_declared_export_returns_rendered_artifact_without_writing() -> None:
    plugin = manifest(
        capabilities=['export'],
        hooks={'export': [{'operation': 'export_format', 'value': 'json'}]},
    )
    result = PluginManager((plugin,)).export(
        demo_session(ScreenSpec(100, 100), 30), 'json'
    )
    assert result.artifact is not None
    assert json.loads(result.artifact.text)['events'][0]['pixel'] == {'x': 25, 'y': 25}
    assert not result.diagnostics


def test_worker_snapshot_preserves_enabled_state_and_has_no_file_opt_in() -> None:
    manager = PluginManager((manifest('a'), manifest('b')), allow_manifest_files=True)
    manager.enable('b', False)
    frozen = manager.snapshot()
    manager.enable('b', True)
    manager.unregister('a')
    source = demo_session(ScreenSpec(100, 100), 30)
    assert frozen.transform('post_capture', source).session.metadata.tags[-1] == 'a'
    assert not frozen.allow_manifest_files


def transform_source(*, packed: bool, center: bool = False) -> MausDataMap:
    events = tuple(
        Event(
            identifier,
            timestamp,
            Grid(0.5, 0.5) if center else Grid(0.25, 0.75),
            Action('move', 'left', ('ctrl',)),
        )
        for identifier, timestamp in (('one', 1), ('mouse-\U0001f353', 3), ('last', 3))
    )
    return with_checksum(
        MausDataMap(
            Header('1.0', 'test', 5, (100, 100)),
            PackedEvents(events) if packed else events,
            Metadata(('retained',), 'description', 'author'),
        )
    )


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('operation', ['mirror_x', 'mirror_y', 'time_scale'])
def test_exact_noop_transform_reuses_session(packed: bool, operation: str) -> None:
    source = transform_source(packed=packed, center=True)
    value = {'value': 1} if operation == 'time_scale' else {}
    plugin = manifest(
        capabilities=['session-transform'],
        hooks={'pre_playback': [{'operation': operation, **value}]},
    )
    result = PluginManager((plugin,)).transform('pre_playback', source)
    assert not result.diagnostics
    assert result.session is source
    assert result.session.header.checksum == source.header.checksum


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('operation', ['mirror_x', 'mirror_y', 'time_scale'])
def test_transform_preserves_values_ties_storage_and_reversible_adoption(
    packed: bool, operation: str
) -> None:
    source = transform_source(packed=packed)
    original_events = tuple(source.events)
    value = {'value': 2} if operation == 'time_scale' else {}
    hook = 'pre_playback' if operation == 'time_scale' else 'post_capture'
    plugin = manifest(
        capabilities=['session-transform'],
        hooks={hook: [{'operation': operation, **value}]},
    )
    result = PluginManager((plugin,)).transform(hook, source)
    candidate = result.session
    assert not result.diagnostics
    assert isinstance(candidate.events, PackedEvents if packed else tuple)
    assert tuple(event.id for event in candidate.events) == (
        'one',
        'mouse-\U0001f353',
        'last',
    )
    assert tuple(event.action for event in candidate.events) == tuple(
        event.action for event in original_events
    )
    assert tuple(event.time for event in candidate.events) == (
        (0, 2, 2) if operation == 'time_scale' else (1, 3, 3)
    )
    expected_grid = {
        'mirror_x': Grid(0.75, 0.75),
        'mirror_y': Grid(0.25, 0.25),
        'time_scale': Grid(0.25, 0.75),
    }[operation]
    assert all(event.grid == expected_grid for event in candidate.events)
    assert candidate.header.duration == (2 if operation == 'time_scale' else 5)
    assert candidate.header.checksum is None
    assert candidate.metadata == source.metadata
    assert (
        tuple(source.events) == original_events and source.header.checksum is not None
    )
    editor = TimelineEditor(source)
    editor.select(('mouse-\U0001f353',))
    editor.apply_session(candidate, 'Apply recording plugins')
    assert editor.session is candidate and editor.dirty
    assert editor.selection == frozenset({'mouse-\U0001f353'})
    editor.undo()
    assert editor.session is source and not editor.dirty
    editor.redo()
    assert editor.session is candidate


@pytest.mark.parametrize('packed', [False, True])
def test_duration_only_scaling_reuses_events_and_checksum(packed: bool) -> None:
    source = transform_source(packed=packed)
    events = tuple(replace(event, time=0) for event in source.events)
    source = with_checksum(
        replace(
            source,
            header=replace(source.header, checksum=None),
            events=PackedEvents(events) if packed else events,
        )
    )
    plugin = manifest(
        capabilities=['session-transform'],
        hooks={'pre_playback': [{'operation': 'time_scale', 'value': 2}]},
    )
    candidate = PluginManager((plugin,)).transform('pre_playback', source).session
    assert candidate is not source and candidate.header.duration == 2
    assert candidate.events is source.events
    assert candidate.header.checksum == source.header.checksum


@pytest.mark.parametrize('packed', [False, True])
def test_later_failure_rolls_back_an_already_mirrored_candidate(packed: bool) -> None:
    source = transform_source(packed=packed)
    bad = manifest(
        'bad',
        capabilities=['session-transform'],
        hooks={
            'pre_playback': [
                {'operation': 'mirror_x'},
                {'operation': 'time_scale', 'value': 1e-320},
            ]
        },
    )
    good = manifest(
        'good',
        1,
        hooks={'pre_playback': [{'operation': 'add_tag', 'value': 'survives'}]},
    )
    result = PluginManager((bad, good)).transform('pre_playback', source)
    assert result.session.events is source.events
    assert result.session.header.checksum == source.header.checksum
    assert result.session.metadata.tags == (*source.metadata.tags, 'survives')
    assert len(result.diagnostics) == 1 and result.diagnostics[0].plugin == 'bad'


@pytest.mark.parametrize('operation', ['mirror_x', 'mirror_y', 'time_scale'])
def test_large_packed_transform_has_no_retained_decoded_event_graph(
    operation: str,
) -> None:
    import tracemalloc

    count = 40000
    source = MausDataMap(
        Header('1.0', 'allocation', count, (1920, 1080)),
        PackedEvents(
            Event(
                f'{index:08x}-0000-4000-8000-{index:012x}',
                index,
                Grid((index % 1001) / 1000, (index % 997) / 996),
                Action('move', 'left', ()),
            )
            for index in range(count)
        ),
        Metadata((), '', ''),
    )
    value = {'value': 2} if operation == 'time_scale' else {}
    plugin = manifest(
        capabilities=['session-transform'],
        hooks={'pre_playback': [{'operation': operation, **value}]},
    )
    manager = PluginManager((plugin,))
    tracemalloc.start()
    try:
        result = manager.transform('pre_playback', source)
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert not result.diagnostics
    assert isinstance(result.session.events, PackedEvents), (retained, peak)
    assert len(result.session.events) == count
    assert result.session.events[-1].id == source.events[-1].id
    # Allows compact columns, the ID index, builder growth and decoded-chunk
    # caches; the previous decoded graph retained over 11 MB for this workload.
    assert peak < 4_000_000
