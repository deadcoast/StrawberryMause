from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from maus.application.extensions import PluginManager, PluginManifest
from maus.cli import demo_session
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import with_checksum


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
