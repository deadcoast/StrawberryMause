"""PAC-001: corrupt register state must never become accepted project state."""

from __future__ import annotations

import csv
import importlib.util
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.pacer import Registry

import pytest


@pytest.fixture
def registry(tmp_path: Path) -> Registry:
    source = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('pacer', source / 'scripts/pacer.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    templates = tmp_path / '.PACER/TEMPLATES'
    templates.mkdir(parents=True)
    seed = {
        'todo': [
            dict(ID='PAC-001', Title='First', Status='TODO', RelatedWork='NDL-001'),
            dict(
                ID='PAC-002',
                Title='Second',
                Status='TODO',
                BlockedBy='PAC-001',
                DependencyType='hard',
                RelatedWork='NDL-001',
            ),
        ],
        'overlord': [
            dict(
                ID='OVR-001',
                AssetType='FILE',
                Path='main.py',
                OGMRefs='OGM-001',
                NDLRefs='NDL-001',
            )
        ],
        'organism': [
            dict(ID='OGM-001', Title='App', Status='SCAFFOLD', OVRRefs='OVR-001')
        ],
        'nodule': [
            dict(
                ID='NDL-001',
                Status='ACTIVE',
                TargetOVR='OVR-001',
                OGMTargets='OGM-001',
                SpawnedPACs='PAC-001;PAC-002',
            )
        ],
    }
    (tmp_path / 'main.py').write_text('value = 1\n')
    for name, rows in seed.items():
        template = (source / f'.PACER/TEMPLATES/{name}.PACER.csv').read_text()
        (templates / f'{name}.PACER.csv').write_text(template)
        fields = next(csv.reader(template.splitlines()))
        with (tmp_path / f'{name}.PACER.csv').open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    return module.Registry(tmp_path)


def test_dependency_gate_and_legal_transitions(registry: Registry) -> None:
    assert registry.validate() == []
    assert [r['ID'] for r in registry.ready()] == ['PAC-001']
    with pytest.raises(ValueError, match='Illegal transition'):
        registry.transition('PAC-001', 'DONE', 'Cannot bypass review')
    registry.transition('PAC-002', 'DOING', 'Begin independently reviewable work')
    registry.transition('PAC-002', 'REVIEW', 'Review evidence')
    with pytest.raises(ValueError, match='Blocked by PAC-001'):
        registry.transition('PAC-002', 'DONE', 'Cannot bypass prerequisite')
    for status in ['DOING', 'REVIEW', 'DONE']:
        registry.transition('PAC-001', status, 'Observed test evidence')
    registry.transition('PAC-002', 'DONE', 'Prerequisite complete')
    registry.save()
    assert registry.find('PAC-001')['StartedAt']
    assert registry.find('PAC-002')['DoneAt']


def test_rejects_asymmetric_source_dependencies(registry: Registry) -> None:
    registry.rows['overlord'].append(
        {
            **registry.find('OVR-001'),
            'ID': 'OVR-002',
            'Requires': 'OVR-001',
            'OGMRefs': '',
            'NDLRefs': '',
        }
    )
    assert any('symmetry' in error for error in registry.validate())


def test_rejects_unknown_refs_cycles_and_missing_evidence(registry: Registry) -> None:
    registry.find('PAC-001')['RelatedWork'] += ';OGM-999'
    registry.find('PAC-001')['BlockedBy'] = 'PAC-002'
    registry.find('PAC-001')['DependencyType'] = 'hard'
    registry.find('OGM-001')['Status'] = 'VALIDATED_COMPLETE'
    errors = registry.validate()
    assert any('Unknown ID OGM-999' in error for error in errors)
    assert any('Circular dependency' in error for error in errors)
    assert any('Evidence required' in error for error in errors)


def test_invalid_write_preserves_original_bytes(registry: Registry) -> None:
    path = registry.root / 'organism.PACER.csv'
    original = path.read_bytes()
    registry.find('OGM-001')['Status'] = 'VALIDATED_COMPLETE'
    with pytest.raises(ValueError, match='Evidence required'):
        registry.save()
    assert path.read_bytes() == original


@pytest.mark.parametrize('length', [1, 3])
def test_requirement_dependency_cycles_cannot_be_persisted(
    registry: Registry, length: int,
) -> None:
    before = {path: path.read_bytes()
              for path in registry.root.glob('*.PACER.csv')}
    for index in range(2, length + 1):
        registry.rows['organism'].append({
            **registry.find('OGM-001'), 'ID': f'OGM-{index:03}', 'OVRRefs': '',
        })
    for index in range(1, length + 1):
        registry.find(f'OGM-{index:03}')['BlockedByOGM'] = (
            f'OGM-{index % length + 1:03}'
        )
        registry.note(f'OGM-{index:03}', 'Introduce dependency for cycle regression')
    # This includes a Windows approval -> performance -> deferred Mac ->
    # Windows approval loop, even when the task graph itself is acyclic.
    with pytest.raises(ValueError, match='Circular dependency'):
        registry.save()
    assert all(path.read_bytes() == content for path, content in before.items())


def test_shared_requirement_prerequisites_do_not_form_a_cycle(
    registry: Registry,
) -> None:
    for index, blockers in ((2, 'OGM-001'), (3, 'OGM-001'),
                            (4, 'OGM-002;OGM-003')):
        registry.rows['organism'].append({
            **registry.find('OGM-001'), 'ID': f'OGM-{index:03}',
            'OVRRefs': '', 'BlockedByOGM': blockers,
        })
    registry.save()
    assert registry.validate() == []


def test_overlapping_active_nodules_are_rejected(registry: Registry) -> None:
    registry.rows['nodule'].append({**registry.find('NDL-001'), 'ID': 'NDL-002'})
    assert any('Nodule lane occupied' in error for error in registry.validate())


def test_public_source_index_and_reverse_impact(registry: Registry) -> None:
    (registry.root / 'main.py').write_text('from child import calculate\n')
    (registry.root / 'child.py').write_text(
        'def calculate(value):\n    return value + 1\n'
    )
    registry.register(
        'child.py', 'Computation', pac='PAC-001', ogm='OGM-001', ndl='NDL-001'
    )
    registry.sync_source()
    function = next(r for r in registry.rows['overlord'] if r['Symbol'] == 'calculate')
    assert function['AssetType'] == 'FUNCTION'
    assert any(r['Path'] == 'main.py' for r in registry.impact(function['ID']))
    assert registry.validate() == []


def test_refresh_never_reuses_deleted_symbol_id(registry: Registry) -> None:
    path = registry.root / 'main.py'
    path.write_text('def first():\n    return 1\n')
    registry.sync_source()
    old_id = next(r['ID'] for r in registry.rows['overlord'] if r['Symbol'] == 'first')
    path.write_text('def second():\n    return 2\n')
    registry.sync_source()
    assert '#dead' in registry.find(old_id)['Tags']
    assert (
        next(r['ID'] for r in registry.rows['overlord'] if r['Symbol'] == 'second')
        != old_id
    )


def test_failed_second_replace_restores_all_registers(
    registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {p: p.read_bytes() for p in registry.root.glob('*.PACER.csv')}
    (registry.root / 'child.py').write_text('answer = 42\n')
    registry.register('child.py', 'Child', pac='PAC-001', ogm='OGM-001', ndl='NDL-001')
    replace = os.replace
    calls = 0

    def fail_second(source: Path, target: Path) -> None:
        nonlocal calls
        if target.name.endswith('.PACER.csv'):
            calls += 1
        if calls == 2:
            raise OSError('injected replacement failure')
        replace(source, target)

    monkeypatch.setattr(os, 'replace', fail_second)
    with pytest.raises(OSError, match='injected'):
        registry.save()
    assert {p: p.read_bytes() for p in before} == before
    assert type(registry)(registry.root).validate() == []


def test_interrupted_transaction_requires_recovery(
    registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {p: p.read_bytes() for p in registry.root.glob('*.PACER.csv')}
    registry.note('PAC-001', 'A transaction interrupted by process death')
    replace = os.replace
    calls = 0

    def die_second(source: Path, target: Path) -> None:
        nonlocal calls
        if target.name.endswith('.PACER.csv'):
            calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        replace(source, target)

    monkeypatch.setattr(os, 'replace', die_second)
    with pytest.raises(KeyboardInterrupt):
        registry.save()
    assert (registry.root / 'todo.PACER.csv').read_bytes() != before[
        registry.root / 'todo.PACER.csv'
    ]
    with pytest.raises(ValueError, match='recovery'):
        type(registry)(registry.root)
    monkeypatch.setattr(os, 'replace', replace)
    type(registry).recover(registry.root)
    assert {p: p.read_bytes() for p in before} == before


def test_save_rejects_direct_status_bypass(registry: Registry) -> None:
    registry.find('PAC-001').update(
        Status='DONE', StartedAt='2026-09-14T00:00:00Z', DoneAt='2026-09-14T00:01:00Z'
    )
    with pytest.raises(ValueError, match='transition'):
        registry.save()


def test_save_rejects_deletion_and_identity_reuse(registry: Registry) -> None:
    registry.rows['todo'].pop()
    registry.find('NDL-001')['SpawnedPACs'] = 'PAC-001'
    with pytest.raises(ValueError, match='delet'):
        registry.save()


def test_save_rejects_asset_identity_replacement(registry: Registry) -> None:
    (registry.root / 'other.py').write_text('')
    registry.find('OVR-001')['Path'] = 'other.py'
    with pytest.raises(ValueError, match='identity'):
        registry.save()


def test_dod_change_requires_explicit_refinement_and_review(registry: Registry) -> None:
    registry.find('PAC-001')['DoD'] = 'Just say done'
    with pytest.raises(ValueError, match='DoD'):
        registry.save()
    registry.find('PAC-001')['DoD'] = ''
    registry.refine_dod('PAC-001', 'Prove all contracts', 'Clarify test scope')
    for status in ['DOING', 'REVIEW', 'DONE']:
        registry.transition('PAC-001', status, 'Test evidence')
    with pytest.raises(ValueError, match='DoD'):
        registry.save()


@pytest.mark.parametrize(
    ('identifier', 'field', 'value'),
    [
        ('NDL-001', 'SpawnedPACs', 'garbage'),
        ('NDL-001', 'SpawnedPACs', 'OGM-001'),
        ('OGM-001', 'BlockedByOGM', 'PAC-001'),
        ('PAC-002', 'DependencyType', 'hard;soft'),
        ('PAC-001', 'StartedAt', 'yesterday'),
        ('OGM-001', 'UpdatedAt', '2026-09-14T12:00:00+01:00'),
    ],
)
def test_rejects_malformed_typed_fields(
    registry: Registry, identifier: str, field: str, value: str
) -> None:
    registry.find(identifier)[field] = value
    assert registry.validate()


def test_absorption_requires_recorded_criteria_and_asset_coverage(
    registry: Registry,
) -> None:
    for identifier in ['PAC-001', 'PAC-002']:
        for status in ['DOING', 'REVIEW', 'DONE']:
            registry.transition(identifier, status, 'Tests passed')
    node = registry.find('NDL-001')
    node.update(
        Status='ABSORBED',
        AbsorbedAt='2026-09-14T00:00:00Z',
        AbsorptionCriteria='Native test evidence accepted',
        NewAssets='absent.py',
    )
    assert registry.validate()
    node['Status'] = 'ACTIVE'
    with pytest.raises(ValueError, match='asset'):
        registry.absorb('NDL-001', 'Dated native test report')
    node['NewAssets'] = 'main.py'
    registry.find('OGM-001').update(
        Status='VALIDATED_COMPLETE',
        AcceptanceEvidence='Dated native test report',
        UpdatedAt='2026-09-14T00:00:00Z',
    )
    registry.absorb('NDL-001', 'Dated native test report, criteria reviewed')
    registry.save()
    registry.archive_nodule('NDL-001')
    registry.save()
    reloaded = type(registry)(registry.root)
    assert reloaded.find('NDL-001')['Status'] == 'ABSORBED'
    assert not reloaded.rows['nodule']
    assert reloaded.validate() == []


def test_source_sync_resolves_child_modules_and_exported_constants(
    registry: Registry,
) -> None:
    package = registry.root / 'pkg'
    package.mkdir()
    (package / '__init__.py').write_text('from .child import ANSWER as PUBLIC\n')
    (package / 'child.py').write_text('ANSWER: int = 42\n')
    (package / 'consumer.py').write_text('from . import child\n')
    (registry.root / 'main.py').write_text('from pkg import child\n')
    for path in ['pkg/__init__.py', 'pkg/child.py', 'pkg/consumer.py']:
        registry.register(path, 'Package', pac='PAC-001', ogm='OGM-001', ndl='NDL-001')
    registry.sync_source()
    child = next(r for r in registry.rows['overlord'] if r['Symbol'] == 'ANSWER')
    impacted = {r['Path'] for r in registry.impact(child['ID'])}
    assert {'main.py', 'pkg/consumer.py', 'pkg/__init__.py'} <= impacted
    assert any(r['Symbol'] == 'PUBLIC' for r in registry.rows['overlord'])


def test_typescript_named_import_symbol_impact(registry: Registry) -> None:
    (registry.root / 'schema.ts').write_text('export const MausSchema = {};\n')
    (registry.root / 'consumer.ts').write_text(
        "import { MausSchema as Schema } from './schema';\nexport const x = Schema;\n"
    )
    for path in ['schema.ts', 'consumer.ts']:
        registry.register(
            path, 'TypeScript', pac='PAC-001', ogm='OGM-001', ndl='NDL-001'
        )
    registry.sync_source()
    symbol = next(r for r in registry.rows['overlord'] if r['Symbol'] == 'MausSchema')
    assert any(r['Path'] == 'consumer.ts' for r in registry.impact(symbol['ID']))


def test_sync_preserves_manual_edges_and_rejects_dead_symbol_revival(
    registry: Registry,
) -> None:
    (registry.root / 'other.py').write_text('')
    other = registry.register(
        'other.py', 'Runtime import', pac='PAC-001', ogm='OGM-001', ndl='NDL-001'
    )
    other['Requires'] = 'OVR-001'
    registry.find('OVR-001')['RequiredBy'] = other['ID']
    (registry.root / 'main.py').write_text('def public(): pass\n')
    registry.sync_source()
    assert 'OVR-001' in other['Requires']
    (registry.root / 'main.py').write_text('')
    registry.sync_source()
    (registry.root / 'main.py').write_text('def public(): return "different"\n')
    with pytest.raises(ValueError, match='dead'):
        registry.sync_source()


def test_stale_registry_cannot_overwrite_another_writer(registry: Registry) -> None:
    other = type(registry)(registry.root)
    other.note('PAC-001', 'Another writer committed evidence')
    other.save()
    registry.note('PAC-002', 'Stale view')
    with pytest.raises(ValueError, match='changed since load'):
        registry.save()
    assert 'Another writer' in type(registry)(registry.root).find('PAC-001')['Notes']


def test_dod_refinement_can_be_saved_and_reviewed(registry: Registry) -> None:
    registry.refine_dod('PAC-001', 'Verify the contract with tests', 'Clarify scope')
    registry.save()
    for status in ['DOING', 'REVIEW', 'DONE']:
        registry.transition('PAC-001', status, 'Observed test evidence')
    registry.save()
    assert type(registry)(registry.root).find('PAC-001')['Status'] == 'DONE'


def test_new_task_can_follow_legal_transition_trail(registry: Registry) -> None:
    row = {**registry.find('PAC-001'), 'ID': 'PAC-003', 'Title': 'New scope'}
    registry.rows['todo'].append(row)
    registry.transition('PAC-003', 'DOING', 'Begin newly spawned task')
    registry.save()
    assert type(registry)(registry.root).find('PAC-003')['Status'] == 'DOING'


def test_generated_cache_exclusion_preserves_runtime_models(registry: Registry) -> None:
    cache = registry.root / '__pycache__'
    cache.mkdir()
    (cache / 'module.pyc').write_bytes(b'cache')
    with pytest.raises(ValueError, match='cache'):
        registry.register(
            '__pycache__/module.pyc',
            'Cache',
            pac='PAC-001',
            ogm='OGM-001',
            ndl='NDL-001',
        )
    model = registry.root / 'models/runtime.bin'
    model.parent.mkdir()
    model.write_bytes(b'model')
    registered = registry.register(
        'models/runtime.bin',
        'Runtime model',
        pac='PAC-001',
        ogm='OGM-001',
        ndl='NDL-001',
    )
    registry.sync_source()
    assert '#dead' not in registered['Tags']
    assert registry.validate() == []


def test_directory_absorption_requires_every_asset_registered(
    registry: Registry,
) -> None:
    for identifier in ['PAC-001', 'PAC-002']:
        for status in ['DOING', 'REVIEW', 'DONE']:
            registry.transition(identifier, status, 'Tests passed')
    registry.find('OGM-001').update(
        Status='VALIDATED_COMPLETE', AcceptanceEvidence='Acceptance report'
    )
    registry.find('NDL-001').update(
        NewAssets='pkg/', AbsorptionCriteria='Package verified'
    )
    package = registry.root / 'pkg'
    package.mkdir()
    (package / 'code.py').write_text('API = 1\n')
    (package / 'model.bin').write_bytes(b'runtime model')
    registry.register(
        'pkg/code.py', 'Code', pac='PAC-001', ogm='OGM-001', ndl='NDL-001'
    )
    with pytest.raises(ValueError, match='coverage'):
        registry.absorb('NDL-001', 'Reviewed all criteria')
    registry.register(
        'pkg/model.bin', 'Runtime model', pac='PAC-001', ogm='OGM-001', ndl='NDL-001'
    )
    registry.absorb('NDL-001', 'Reviewed all criteria')
    registry.save()


def test_explicit_python_exports_and_typescript_reexports(registry: Registry) -> None:
    (registry.root / 'main.py').write_text(
        '__all__ = ["_declared", "API"]\n_declared = 1\nAPI = 2\ninternal = 3\n'
    )
    (registry.root / 'api.ts').write_text('export const Value = 1;\n')
    (registry.root / 'entry.ts').write_text(
        "export { Value as Public } from './api';\n"
    )
    for path in ['api.ts', 'entry.ts']:
        registry.register(path, 'API', pac='PAC-001', ogm='OGM-001', ndl='NDL-001')
    registry.sync_source()
    assert set(registry.find('OVR-001')['Exports'].split(';')) == {'_declared', 'API'}
    value = next(r for r in registry.rows['overlord'] if r['Symbol'] == 'Value')
    assert any(r['Path'] == 'entry.ts' for r in registry.impact(value['ID']))
    assert any(r['Symbol'] == 'Public' for r in registry.rows['overlord'])


def test_absorption_records_retained_requirement_disposition(
    registry: Registry,
) -> None:
    for identifier in ['PAC-001', 'PAC-002']:
        for status in ['DOING', 'REVIEW', 'DONE']:
            registry.transition(identifier, status, 'Tests passed')
    registry.find('OGM-001')['Status'] = 'PACED_REQUIREMENT'
    registry.find('NDL-001')['AbsorptionCriteria'] = (
        'Local rebuild accepted; future feature OGM-001 retained as paced requirement'
    )
    registry.absorb('NDL-001', 'Local test report; future scope remains open')
    registry.save()
    restored = type(registry)(registry.root)
    assert restored.find('OGM-001')['Status'] == 'PACED_REQUIREMENT'
    assert 'PACED_REQUIREMENT' in restored.find('NDL-001')['Notes']
    assert 'future scope remains open' in restored.find('OGM-001')['Notes']


def test_explicit_relocation_preserves_file_and_symbol_ids(registry: Registry) -> None:
    (registry.root / 'main.py').write_text('def public(): pass\n')
    registry.sync_source()
    registry.save()
    prior = {r['ID'] for r in registry.rows['overlord'] if r['Path'] == 'main.py'}
    (registry.root / 'main.py').rename(registry.root / 'relocated.py')
    registry.relocate('main.py', 'relocated.py', 'Move same API into new layout')
    registry.sync_source()
    registry.save()
    assert {
        r['ID'] for r in registry.rows['overlord'] if r['Path'] == 'relocated.py'
    } == prior
    assert all(
        'Move same API' in registry.find(identifier)['Notes'] for identifier in prior
    )


def test_cross_file_private_imports_and_compatibility_exports(
    registry: Registry,
) -> None:
    (registry.root / 'main.py').write_text(
        'from session import _integer\nfrom domain import Event\n__all__ = ["Event"]\n'
    )
    (registry.root / 'session.py').write_text(
        'def _integer(value): return int(value)\ndef _unused(): pass\n'
    )
    (registry.root / 'domain.py').write_text('class Event: pass\n')
    for path in ['session.py', 'domain.py']:
        registry.register(path, 'Domain', pac='PAC-001', ogm='OGM-001', ndl='NDL-001')
    registry.sync_source()
    private = next(r for r in registry.rows['overlord'] if r['Symbol'] == '_integer')
    assert not any(r['Symbol'] == '_unused' for r in registry.rows['overlord'])
    assert any(r['Path'] == 'main.py' for r in registry.impact(private['ID']))
    assert any(
        r['Path'] == 'main.py' and r['Symbol'] == 'Event'
        for r in registry.rows['overlord']
    )


def test_failed_rollback_keeps_recoverable_journal(
    registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {p: p.read_bytes() for p in registry.root.glob('*.PACER.csv')}
    registry.note('PAC-001', 'Recover after persistent disk failure')
    replace = os.replace
    calls = 0

    def fail_disk(source: Path, target: Path) -> None:
        nonlocal calls
        if target.name.endswith('.PACER.csv'):
            calls += 1
        if calls >= 2:
            raise OSError('disk unavailable')
        replace(source, target)

    monkeypatch.setattr(os, 'replace', fail_disk)
    with pytest.raises(OSError, match='disk unavailable'):
        registry.save()
    with pytest.raises(ValueError, match='recovery'):
        type(registry)(registry.root)
    monkeypatch.setattr(os, 'replace', replace)
    type(registry).recover(registry.root)
    assert {p: p.read_bytes() for p in before} == before


def test_absorption_evidence_cannot_be_reused_for_changed_criteria(
    registry: Registry,
) -> None:
    for identifier in ['PAC-001', 'PAC-002']:
        for status in ['DOING', 'REVIEW', 'DONE']:
            registry.transition(identifier, status, 'Tests passed')
    registry.find('NDL-001')['AbsorptionCriteria'] = 'Local tests passed'
    registry.absorb('NDL-001', 'Local evidence report')
    registry.find('NDL-001')['AbsorptionCriteria'] = 'Native macOS behavior proved'
    assert any('criteria evidence' in error for error in registry.validate())
