"""Repository-local PACER commands. Uses only the Python standard library.

The supplied .PACER schema and operational rules remain authoritative. This
module supplies their missing executable command surface, not a second format.
"""

from __future__ import annotations

import argparse
import ast
import base64
import copy
import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

TYPED_REFS = {
    'todo': {'BlockedBy': ('PAC',), 'RelatedWork': ('PAC', 'OVR', 'OGM', 'NDL')},
    'overlord': {
        'Requires': ('OVR',),
        'RequiredBy': ('OVR',),
        'OGMRefs': ('OGM',),
        'PACRefs': ('PAC',),
        'NDLRefs': ('NDL',),
    },
    'organism': {
        'OVRRefs': ('OVR',),
        'PACRefs': ('PAC',),
        'BlockedByOGM': ('OGM',),
        'AbsorbedFromNDL': ('NDL',),
    },
    'nodule': {'TargetOVR': ('OVR',), 'OGMTargets': ('OGM',), 'SpawnedPACs': ('PAC',)},
}
ARCHIVE = 'archive/nodule.PACER.csv'
JOURNAL = '.pacer-transaction.json'

NAMES = ('todo', 'overlord', 'organism', 'nodule')
PREFIX: dict[str, str] = dict(zip(NAMES, ('PAC', 'OVR', 'OGM', 'NDL'), strict=True))
TRANSITIONS = {
    'TODO': {'DOING'},
    'DOING': {'TODO', 'REVIEW'},
    'REVIEW': {'DOING', 'DONE'},
    'DONE': set(),
}
REF = re.compile(r'\b(?:PAC|OVR|OGM|NDL)-\d+[A-Z]*\b')


def utc() -> str:
    return datetime.now(UTC).isoformat()


def refs(value: str) -> list[str]:
    return [part for part in value.split(';') if part]


def _numeric_part(identifier: str) -> str:
    match = re.search(r'\d+', identifier)
    if match is None:
        raise ValueError(f'Invalid ID without numeric component: {identifier}')
    return match.group()


def append_ref(row: dict, field: str, identifier: str) -> None:
    row[field] = ';'.join(sorted(set(refs(row.get(field, ''))) | {identifier}))


class Registry:
    """One in-memory view; CLI mutations run under a single writer lock."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        if (self.root / JOURNAL).exists():
            raise ValueError('PACER transaction recovery required: run recover')
        self.rows: dict[str, list[dict[str, str]]] = {}
        self.columns: dict[str, list[str]] = {}
        for name in NAMES:
            with (self.root / f'.PACER/TEMPLATES/{name}.PACER.csv').open(
                encoding='utf-8-sig', newline=''
            ) as stream:
                self.columns[name] = next(csv.reader(stream))
            with (self.root / f'{name}.PACER.csv').open(
                encoding='utf-8-sig', newline=''
            ) as stream:
                reader = csv.DictReader(stream)
                if self.columns[name] != reader.fieldnames:
                    raise ValueError(f'{name}: incorrect required columns')
                self.rows[name] = list(reader)
                if any(
                    None in row or any(value is None for value in row.values())
                    for row in self.rows[name]
                ):
                    raise ValueError(f'{name}: malformed CSV row')
        self.archived: list[dict[str, str]] = []
        archive = self.root / ARCHIVE
        if archive.exists():
            with archive.open(encoding='utf-8-sig', newline='') as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames != self.columns['nodule']:
                    raise ValueError('Archived nodule: incorrect required columns')
                self.archived = list(reader)
        self.original = copy.deepcopy(self.rows)
        self._original_archived = copy.deepcopy(self.archived)
        self._transitions: dict[str, list[str]] = {}
        self._refinements: dict[str, str] = {}
        self._absorption_actions: set[str] = set()
        self._relocations: dict[str, tuple[str, str]] = {}
        self._disk = self._read_disk()
        if (self.root / JOURNAL).exists():
            raise ValueError('PACER transaction recovery required: run recover')

    def find(self, identifier: str) -> dict[str, str]:
        for rows in [*self.rows.values(), self.archived]:
            for row in rows:
                if row['ID'] == identifier:
                    return row
        raise ValueError(f'REFUSAL: Unknown ID {identifier}')

    def blockers(self, row: dict) -> list[str]:
        dependencies = refs(row.get('BlockedBy', ''))
        kinds = refs(row.get('DependencyType', '')) or ['hard']
        if (not dependencies and row.get('DependencyType')) or (
            dependencies and len(kinds) not in (1, len(dependencies))
        ):
            raise ValueError(
                f'{row["ID"]}: DependencyType must be scalar or match BlockedBy'
            )
        if any(kind not in ('hard', 'soft', 'optional') for kind in kinds):
            raise ValueError(f'{row["ID"]}: invalid dependency type')
        return [
            dependency
            for i, dependency in enumerate(dependencies)
            if kinds[0 if len(kinds) == 1 else i] == 'hard'
            and self.find(dependency)['Status'] != 'DONE'
        ]

    def ready(self) -> list[dict]:
        return [
            r
            for r in self.rows['todo']
            if r['Status'] == 'TODO' and not self.blockers(r)
        ]

    def validate(self) -> list[str]:
        errors: list[str] = []
        groups = {**self.rows, 'nodule': self.rows['nodule'] + self.archived}
        all_rows = [r for rows in groups.values() for r in rows]
        index = {r['ID']: r for r in all_rows}
        if len(index) != len(all_rows):
            errors.append('Duplicate IDs')
        for name, rows in groups.items():
            for r in rows:
                identifier = r['ID']
                if not re.fullmatch(PREFIX[name] + r'-\d+[A-Z]*', identifier):
                    errors.append(f'{name}: invalid ID {identifier}')
                if None in r or any(value is None for value in r.values()):
                    errors.append(f'{identifier}: malformed CSV row')
                    continue
                for field, prefixes in TYPED_REFS[name].items():
                    value = r[field]
                    if value and any(
                        not re.fullmatch(
                            '(?:' + '|'.join(prefixes) + r')-\d+[A-Z]*', token
                        )
                        for token in value.split(';')
                    ):
                        errors.append(f'{identifier}.{field}: invalid typed reference')
                for field in (
                    'StartedAt',
                    'DoneAt',
                    'UpdatedAt',
                    'CreatedAt',
                    'AbsorbedAt',
                ):
                    if r.get(field):
                        try:
                            stamp = datetime.fromisoformat(r[field])
                            offset = stamp.utcoffset()
                            if (
                                'T' not in r[field]
                                or offset is None
                                or offset.total_seconds() != 0
                            ):
                                raise ValueError
                        except ValueError:
                            errors.append(
                                f'{identifier}.{field}: valid UTC timestamp required'
                            )
                for field, value in r.items():
                    for reference in REF.findall(str(value)):
                        if reference not in index:
                            errors.append(
                                f'REFUSAL: Unknown ID {reference} '
                                f'in {identifier}.{field}'
                            )
        for r in self.rows['todo']:
            identifier = r['ID']
            if r['Status'] not in TRANSITIONS:
                errors.append(f'{identifier}: illegal status')
            if any(
                t not in ('hard', 'soft', 'optional') for t in refs(r['DependencyType'])
            ):
                errors.append(f'{identifier}: invalid dependency type')
            try:
                self.blockers(r)
            except (ValueError, KeyError) as exc:
                errors.append(str(exc))
            if r['Status'] in ('DOING', 'REVIEW', 'DONE') and not r['StartedAt']:
                errors.append(f'{identifier}: StartedAt required')
            if r['Status'] == 'DONE':
                if not r['DoneAt']:
                    errors.append(f'{identifier}: DoneAt required')
                try:
                    blockers = self.blockers(r)
                    if blockers:
                        errors.append('REFUSAL: Blocked by ' + ';'.join(blockers))
                except ValueError as exc:
                    errors.append(str(exc))
            for field in ('BlockedBy',):
                for target in refs(r[field]):
                    if not target.startswith('PAC-'):
                        errors.append(f'{identifier}.{field}: expected PAC reference')
        doing = Counter(
            r['Assignee'] for r in self.rows['todo'] if r['Status'] == 'DOING'
        )
        errors += [
            f'{agent}: more than three DOING tasks'
            for agent, count in doing.items()
            if count > 3
        ]
        visited: set[str] = set()
        visiting: set[str] = set()

        def visit(identifier: str, dependency_field: str) -> None:
            if identifier in visiting:
                errors.append('REFUSAL: Circular dependency detected')
                return
            if identifier in visited or identifier not in index:
                return
            visiting.add(identifier)
            for dependency in refs(index[identifier].get(dependency_field, '')):
                visit(dependency, dependency_field)
            visiting.remove(identifier)
            visited.add(identifier)

        for r in self.rows['todo']:
            visit(r['ID'], 'BlockedBy')
        # Requirement blockers are a separate directed graph. Source import
        # cycles may be valid, but an acceptance dependency must be achievable.
        visited.clear()
        visiting.clear()
        for r in self.rows['organism']:
            visit(r['ID'], 'BlockedByOGM')
        for r in self.rows['overlord']:
            identifier = r['ID']
            path = (self.root / r['Path']).resolve()
            if not path.is_relative_to(self.root):
                errors.append(f'{identifier}: path leaves repository')
            if not path.is_file() and '#dead' not in r['Tags'].split():
                errors.append(f'{identifier}: missing path {r["Path"]}')
            for field, reverse in [
                ('Requires', 'RequiredBy'),
                ('RequiredBy', 'Requires'),
            ]:
                for target in refs(r[field]):
                    if not target.startswith('OVR-') or target not in index:
                        errors.append(
                            f'{identifier}.{field}: expected existing OVR reference'
                        )
                    elif identifier not in refs(index[target].get(reverse, '')):
                        errors.append(
                            f'{identifier} -> {target}: dependency symmetry missing'
                        )
            for target in refs(r['OGMRefs']):
                if target in index and identifier not in refs(
                    index[target].get('OVRRefs', '')
                ):
                    errors.append(
                        f'{identifier} -> {target}: OGM back-reference missing'
                    )
            for target in refs(r['PACRefs']):
                if target in index and identifier not in refs(
                    index[target].get('RelatedWork', '')
                ):
                    errors.append(
                        f'{identifier} -> {target}: PAC back-reference missing'
                    )
        for r in self.rows['organism']:
            if r['Status'] not in (
                'SCAFFOLD',
                'PACED_REQUIREMENT',
                'VALIDATED_COMPLETE',
            ):
                errors.append(f'{r["ID"]}: illegal organism status')
            if (
                r['Status'] == 'VALIDATED_COMPLETE'
                and not r['AcceptanceEvidence'].strip()
            ):
                errors.append(f'REFUSAL: Evidence required ({r["ID"]})')
            for target in refs(r['OVRRefs']):
                if target in index and r['ID'] not in refs(
                    index[target].get('OGMRefs', '')
                ):
                    errors.append(f'{r["ID"]} -> {target}: OVR back-reference missing')
        occupied: set[str] = set()
        for r in groups['nodule']:
            if r['Status'] == 'ACTIVE':
                if not r['SpawnedPACs']:
                    errors.append(f'{r["ID"]}: ACTIVE requires spawned PACs')
                targets = set(refs(r['TargetOVR']))
                if targets & occupied:
                    errors.append('REFUSAL: Nodule lane occupied')
                occupied |= targets
            elif r['Status'] == 'ABSORBED':
                if not r['AbsorbedAt']:
                    errors.append(f'{r["ID"]}: AbsorbedAt required')
                for target in refs(r['SpawnedPACs']):
                    if target in index and index[target].get('Status') != 'DONE':
                        errors.append(f'{r["ID"]}: absorption blocked by {target}')
                errors.extend(self._absorption_errors(r, index))
                if not self._has_absorption_evidence(r):
                    errors.append(
                        f'{r["ID"]}: absorption criteria evidence required via absorb'
                    )
            else:
                errors.append(f'{r["ID"]}: unsupported nodule status')
        for r in self.archived:
            if r['Status'] != 'ABSORBED':
                errors.append(f'{r["ID"]}: only absorbed nodules may be archived')
        return sorted(set(errors))

    def _read_disk(self) -> dict[str, bytes | None]:
        paths = [f'{name}.PACER.csv' for name in NAMES] + [ARCHIVE]
        return {
            path: (self.root / path).read_bytes()
            if (self.root / path).exists()
            else None
            for path in paths
        }

    @staticmethod
    def recover(root: Path) -> None:
        """Restore every before-image; caller must own the applying-writer lock.

        A journal is a recovery boundary, not a second register. Readers refuse
        while it exists. Recovery is idempotent, including another interruption.
        A stale lock is deliberately never removed here: inspect its PID first.
        """
        root = root.resolve()
        journal = root / JOURNAL
        if not journal.exists():
            return
        records = json.loads(journal.read_text(encoding='utf-8'))
        expected = {f'{name}.PACER.csv' for name in NAMES} | {ARCHIVE}
        if set(records) != expected:
            raise ValueError('Invalid recovery journal paths')
        decoded = {
            key: base64.b64decode(value, validate=True) if value is not None else None
            for key, value in records.items()
        }
        for relative, body in decoded.items():
            target = root / relative
            if not target.resolve().is_relative_to(root):
                raise ValueError('Recovery path leaves repository')
            if body is None:
                target.unlink(missing_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = Registry._stage(target.parent, body)
            try:
                os.replace(staged, target)
            finally:
                staged.unlink(missing_ok=True)
        journal.unlink()

    @staticmethod
    def _stage(directory: Path, body: bytes) -> Path:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            path = Path(stream.name)
            try:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                path.unlink(missing_ok=True)
                raise
        return path

    def _history_errors(self) -> list[str]:
        errors = []
        before = {r['ID']: r for rows in self.original.values() for r in rows}
        before.update({r['ID']: r for r in self._original_archived})
        after = {r['ID']: r for rows in self.rows.values() for r in rows}
        after.update({r['ID']: r for r in self.archived})
        for identifier, original in before.items():
            if identifier not in after:
                errors.append(f'{identifier}: row deletion or ID renumbering forbidden')
                continue
            row = after[identifier]
            if identifier.startswith('OVR-'):
                if any(
                    original[field] != row[field] for field in ('AssetType', 'Symbol')
                ) or (
                    original['Path'] != row['Path']
                    and self._relocations.get(identifier)
                    != (original['Path'], row['Path'])
                ):
                    errors.append(f'{identifier}: asset identity reuse forbidden')
                if (
                    '#dead' in original['Tags'].split()
                    and '#dead' not in row['Tags'].split()
                ):
                    errors.append(
                        f'{identifier}: dead asset requires explicit reconciliation'
                    )
            if identifier.startswith('PAC-'):
                trail = self._transitions.get(identifier, [])
                expected = original['Status']
                for status in trail:
                    if status not in TRANSITIONS.get(expected, set()):
                        errors.append(f'{identifier}: illegal transition history')
                    expected = status
                if row['Status'] != expected:
                    errors.append(
                        f'{identifier}: status changes require transition action'
                    )
                if original['DoD'] != row['DoD']:
                    if self._refinements.get(identifier) != row['DoD']:
                        errors.append(
                            f'{identifier}: DoD change requires refine-dod action'
                        )
                    if 'DONE' in trail or row['Status'] == 'DONE':
                        errors.append(
                            f'{identifier}: DoD refinement requires '
                            'separate review before DONE'
                        )
            if identifier.startswith('NDL-') and original['Status'] != row['Status']:
                if (
                    row['Status'] != 'ABSORBED'
                    or identifier not in self._absorption_actions
                ):
                    errors.append(f'{identifier}: absorption requires absorb action')
            if identifier.startswith('OGM-') and original != row:
                if not row['UpdatedAt']:
                    errors.append(f'{identifier}: UpdatedAt required on change')
        for identifier, row in after.items():
            if identifier in before:
                continue
            prefix, number = identifier.split('-', 1)
            highest = max(
                (
                    int(_numeric_part(key))
                    for key in before
                    if key.startswith(prefix + '-')
                ),
                default=0,
            )
            # Letter-suffixed PAC child IDs are explicitly allowed by PACER.
            if int(_numeric_part(number)) <= highest and not (
                prefix == 'PAC'
                and re.fullmatch(r'\d+[A-Z]+', number)
                and prefix + '-' + _numeric_part(number) in before
            ):
                errors.append(f'{identifier}: ID reuse or non-monotonic allocation')
            if prefix == 'PAC':
                expected = 'TODO'
                for status in self._transitions.get(identifier, []):
                    if status not in TRANSITIONS.get(expected, set()):
                        errors.append(f'{identifier}: illegal transition history')
                    expected = status
                if row['Status'] != expected:
                    errors.append(f'{identifier}: new task must begin TODO')
        return errors

    def save(self) -> None:
        errors = self.validate() + self._history_errors()
        if errors:
            raise ValueError('\n'.join(errors))
        if (self.root / JOURNAL).exists():
            raise ValueError('PACER transaction recovery required')
        if self._read_disk() != self._disk:
            raise ValueError('Registers changed since load; reload before writing')
        bodies: dict[str, bytes] = {}
        for name in NAMES:
            stream = io.StringIO(newline='')
            writer = csv.DictWriter(stream, fieldnames=self.columns[name])
            writer.writeheader()
            writer.writerows(self.rows[name])
            body = stream.getvalue()
            if list(csv.DictReader(io.StringIO(body))) != self.rows[name]:
                raise ValueError(f'{name}: staged CSV round-trip failed')
            bodies[f'{name}.PACER.csv'] = body.encode('utf-8')
        if self.archived or self._disk[ARCHIVE] is not None:
            stream = io.StringIO(newline='')
            writer = csv.DictWriter(stream, fieldnames=self.columns['nodule'])
            writer.writeheader()
            writer.writerows(self.archived)
            bodies[ARCHIVE] = stream.getvalue().encode('utf-8')
        staged: dict[str, Path] = {}
        journal = self.root / JOURNAL
        try:
            for relative, body in bodies.items():
                target = self.root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                staged[relative] = self._stage(target.parent, body)
            # Publish the fully flushed undo journal before the first replacement.
            payload = json.dumps(
                {
                    key: base64.b64encode(value).decode('ascii')
                    if value is not None
                    else None
                    for key, value in self._disk.items()
                }
            ).encode('utf-8')
            staged_journal = self._stage(self.root, payload)
            try:
                os.replace(staged_journal, journal)
            finally:
                staged_journal.unlink(missing_ok=True)
            try:
                for relative, path in staged.items():
                    os.replace(path, self.root / relative)
            except Exception:
                self.recover(self.root)
                raise
            journal.unlink()
            self.original = copy.deepcopy(self.rows)
            self._original_archived = copy.deepcopy(self.archived)
            self._transitions.clear()
            self._refinements.clear()
            self._absorption_actions.clear()
            self._relocations.clear()
            self._disk = self._read_disk()
        finally:
            for path in staged.values():
                path.unlink(missing_ok=True)

    def refine_dod(self, identifier: str, definition: str, note: str) -> None:
        """Record a maintainer's refinement; prose equivalence needs human review.

        The previous DoD stays in Notes. A refinement cannot accompany DONE in
        this transaction, and a REVIEW task returns to DOING for renewed review.
        """
        row = self.find(identifier)
        if not identifier.startswith('PAC-') or row['Status'] == 'DONE':
            raise ValueError('DoD of completed task cannot be changed')
        if not definition.strip() or not note.strip():
            raise ValueError('DoD refinement requires a definition and rationale')
        self.note(identifier, f'DoD refinement: {note}; previous DoD: {row["DoD"]}')
        if row['Status'] == 'REVIEW':
            self.transition(identifier, 'DOING', 'Review revised DoD before completion')
        row['DoD'] = definition
        self._refinements[identifier] = definition

    @staticmethod
    def _absorption_criteria(row: dict[str, str]) -> dict[str, str]:
        return {
            field: row[field]
            for field in (
                'AbsorptionCriteria',
                'NewAssets',
                'OGMTargets',
                'SpawnedPACs',
                'TargetOVR',
            )
        }

    def _has_absorption_evidence(self, row: dict[str, str]) -> bool:
        pattern = r'Absorption evidence \[([a-f0-9]{64})\]: '
        for match in re.finditer(pattern, row['Notes']):
            try:
                payload, _ = json.JSONDecoder().raw_decode(row['Notes'][match.end() :])
                serialized = json.dumps(payload, sort_keys=True)
                digest = hashlib.sha256(serialized.encode()).hexdigest()
                targets = payload['targets']
                if (
                    digest == match[1]
                    and payload['criteria'] == self._absorption_criteria(row)
                    and payload['evidence'].strip()
                    and set(targets) == set(refs(row['OGMTargets']))
                    and all(
                        target['Notes'].strip()
                        and target['Status']
                        in ('SCAFFOLD', 'PACED_REQUIREMENT', 'VALIDATED_COMPLETE')
                        and (
                            target['Status'] != 'VALIDATED_COMPLETE'
                            or target['AcceptanceEvidence'].strip()
                        )
                        for target in targets.values()
                    )
                ):
                    return True
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return False

    def _absorption_errors(self, row: dict[str, str], index: dict) -> list[str]:
        errors = []
        identifier = row['ID']
        if not refs(row['SpawnedPACs']):
            errors.append(f'{identifier}: absorption requires spawned tasks')
        if not row['AbsorptionCriteria'].strip():
            errors.append(f'{identifier}: absorption criteria required')
        for target in refs(row['SpawnedPACs']):
            if target not in index or index[target].get('Status') != 'DONE':
                errors.append(f'{identifier}: absorption blocked by {target}')
        if not refs(row['OGMTargets']):
            errors.append(f'{identifier}: absorption requires organism targets')
        for target in refs(row['OGMTargets']):
            requirement = index.get(target, {})
            if requirement.get('Status') not in (
                'SCAFFOLD',
                'PACED_REQUIREMENT',
                'VALIDATED_COMPLETE',
            ) or (
                requirement.get('Status') == 'VALIDATED_COMPLETE'
                and not requirement.get('AcceptanceEvidence', '').strip()
            ):
                errors.append(
                    f'{identifier}: absorption requires target evidence {target}'
                )
        for literal in refs(row['NewAssets']):
            path, _, symbol = literal.partition(':')
            asset = (self.root / path).resolve()
            if path.endswith('/') and not symbol:
                if not asset.is_relative_to(self.root) or not asset.is_dir():
                    errors.append(f'{identifier}: new asset directory missing {path}')
                    continue
                children = [
                    p
                    for p in asset.rglob('*')
                    if p.is_file()
                    and not self._generated(p.relative_to(self.root).as_posix())
                ]
                registered = {
                    r['Path']
                    for r in self.rows['overlord']
                    if r['AssetType'] == 'FILE' and '#dead' not in r['Tags'].split()
                }
                if not children or any(
                    p.relative_to(self.root).as_posix() not in registered
                    for p in children
                ):
                    errors.append(
                        f'{identifier}: new asset directory lacks OVR coverage {path}'
                    )
                continue
            covered = any(
                r['Path'] == path
                and (r['Symbol'] == symbol if symbol else r['AssetType'] == 'FILE')
                and '#dead' not in r['Tags'].split()
                for r in self.rows['overlord']
            )
            if (
                not asset.is_relative_to(self.root)
                or not asset.is_file()
                or not covered
            ):
                errors.append(
                    f'{identifier}: new asset lacks existing OVR coverage {literal}'
                )
        return errors

    def absorb(self, identifier: str, evidence: str) -> None:
        row = self.find(identifier)
        if not identifier.startswith('NDL-') or row['Status'] != 'ACTIVE':
            raise ValueError('Only ACTIVE nodules can be absorbed')
        index = {r['ID']: r for rows in self.rows.values() for r in rows}
        errors = self._absorption_errors(row, index)
        if errors:
            raise ValueError('\n'.join(errors))
        if not evidence.strip():
            raise ValueError('Explicit absorption criteria evidence required')
        targets = {}
        for target in refs(row['OGMTargets']):
            requirement = self.find(target)
            append_ref(requirement, 'AbsorbedFromNDL', identifier)
            self.note(
                target,
                f'Absorbed {identifier}; target disposition '
                f'{requirement["Status"]}: {evidence}',
            )
            targets[target] = {
                field: requirement[field]
                for field in ('Status', 'Notes', 'AcceptanceEvidence')
            }
        payload = {
            'criteria': self._absorption_criteria(row),
            'targets': targets,
            'evidence': evidence,
        }
        serialized = json.dumps(payload, sort_keys=True)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        self.note(identifier, f'Absorption evidence [{digest}]: {serialized}')
        row.update(Status='ABSORBED', AbsorbedAt=utc())
        self._absorption_actions.add(identifier)

    def relocate(self, old_path: str, new_path: str, note: str) -> None:
        """Record an explicitly reviewed relocation without changing asset IDs."""
        old = (self.root / old_path).resolve()
        new = (self.root / new_path).resolve()
        if not old.is_relative_to(self.root) or not new.is_relative_to(self.root):
            raise ValueError('Relocation paths must stay inside repository')
        if not new.is_file() or not note.strip() or self._generated(new_path):
            raise ValueError('Relocation requires an existing destination and note')
        old_relative = old.relative_to(self.root).as_posix()
        new_relative = new.relative_to(self.root).as_posix()
        rows = [r for r in self.rows['overlord'] if r['Path'] == old_relative]
        if not rows or old_relative == new_relative:
            raise ValueError('Relocation requires a registered old path and new path')
        if any(r['Path'] == new_relative for r in self.rows['overlord']):
            raise ValueError('Relocation destination already has registered identities')
        for row in rows:
            initial = self._relocations.get(row['ID'], (old_relative, new_relative))[0]
            self._relocations[row['ID']] = (initial, new_relative)
            row['Path'] = new_relative
            self.note(row['ID'], f'Relocated {old_relative} -> {new_relative}: {note}')

    def archive_nodule(self, identifier: str) -> None:
        """Move one canonical absorbed row, keeping historical refs resolvable.

        PACER requires both archival and resolving references. We interpret live
        reference as an extant canonical row, including the absorbed archive,
        while the root nodule file remains the lane for new scope. Duplicates in
        root and archive are invalid; archive participates in the same transaction.
        """
        row = self.find(identifier)
        if row not in self.rows['nodule'] or row['Status'] != 'ABSORBED':
            raise ValueError('Only absorbed nodules in the active register can archive')
        self.rows['nodule'].remove(row)
        self.archived.append(row)

    def note(self, identifier: str, message: str, field: str = 'Notes') -> None:
        r = self.find(identifier)
        if (
            field not in ('Notes', 'LearningNotes', 'PreviousAttempts')
            or field not in r
        ):
            raise ValueError(f'{identifier}: unsupported note field {field}')
        if not message.strip():
            raise ValueError('Note cannot be empty')
        r[field] = ' | '.join(filter(None, [r[field], f'{utc()}: {message}']))
        if 'UpdatedAt' in r:
            r['UpdatedAt'] = utc()

    def transition(self, identifier: str, status: str, note: str) -> None:
        r = self.find(identifier)
        previous = r.get('Status', '')
        if not identifier.startswith('PAC-') or status not in TRANSITIONS.get(
            previous, set()
        ):
            raise ValueError(f'REFUSAL: Illegal transition {previous}->{status}')
        if status == 'DONE' and (blockers := self.blockers(r)):
            raise ValueError('REFUSAL: Blocked by ' + ';'.join(blockers))
        if not note.strip():
            raise ValueError('Status transition requires a note')
        if status == 'DOING':
            others = sum(
                other['Status'] == 'DOING' and other['Assignee'] == r['Assignee']
                for other in self.rows['todo']
            )
            if others >= 3:
                raise ValueError('At most three DOING tasks per agent')
            r['StartedAt'] = utc()
        if status == 'DONE':
            r['DoneAt'] = utc()
        r['Status'] = status
        self._transitions.setdefault(identifier, []).append(status)
        self.note(identifier, f'{previous}->{status}: {note}')

    def register(
        self, path: str, purpose: str, *, pac: str, ogm: str, ndl: str
    ) -> dict:
        relative = (self.root / path).resolve()
        if not relative.is_relative_to(self.root) or not relative.is_file():
            raise ValueError('Register an existing file inside the repository')
        path = relative.relative_to(self.root).as_posix()
        if self._generated(path):
            raise ValueError('Generated caches cannot be registered as source assets')
        row = next(
            (
                r
                for r in self.rows['overlord']
                if r['Path'] == path and r['AssetType'] == 'FILE'
            ),
            None,
        )
        if row is None:
            row = {field: '' for field in self.columns['overlord']}
            highest = max(
                (
                    int(_numeric_part(r['ID']))
                    for r in self.rows['overlord']
                ),
                default=0,
            )
            row.update(ID=f'OVR-{highest + 1:03}', AssetType='FILE', Path=path)
            self.rows['overlord'].append(row)
        row['Purpose'] = purpose
        row['UpdatedAt'] = utc()
        for field, identifiers in [
            ('PACRefs', pac),
            ('OGMRefs', ogm),
            ('NDLRefs', ndl),
        ]:
            for identifier in refs(identifiers):
                self.find(identifier)
                append_ref(row, field, identifier)
        self.wire_references()
        return row

    def wire_references(self) -> None:
        """Add specified backlinks; never delete historical task/requirement links."""
        for row in self.rows['overlord']:
            for identifier in refs(row['OGMRefs']):
                requirement = self.find(identifier)
                if row['ID'] not in refs(requirement['OVRRefs']):
                    append_ref(requirement, 'OVRRefs', row['ID'])
                    requirement['UpdatedAt'] = utc()
            for identifier in refs(row['PACRefs']):
                append_ref(self.find(identifier), 'RelatedWork', row['ID'])
            for identifier in refs(row['NDLRefs']):
                nodule = self.find(identifier)
                if nodule['Status'] == 'ACTIVE':
                    append_ref(nodule, 'TargetOVR', row['ID'])
        for row in self.rows['organism']:
            for identifier in refs(row['PACRefs']):
                append_ref(self.find(identifier), 'RelatedWork', row['ID'])

    @staticmethod
    def _generated(path: str) -> bool:
        caches = {
            '.venv',
            '.uv-cache',
            '__pycache__',
            '.pytest_cache',
            '.ruff_cache',
            '.mypy_cache',
            'node_modules',
            '.git',
        }
        return bool(caches.intersection(Path(path).parts)) or path.endswith(
            ('.pyc', '.pyo')
        )

    def sync_source(self) -> None:
        """Refresh public Python symbols and literal imports for registered files.

        Non-Python exports/imports use conservative lexical discovery. Unsupported
        dynamic imports and symbol references remain review obligations; this is
        not a language-server call graph or proof of runtime reachability.
        """
        files = {
            r['Path']: r for r in self.rows['overlord'] if r['AssetType'] == 'FILE'
        }
        definitions = {
            (r['Path'], r['Symbol']): r
            for r in self.rows['overlord']
            if r['AssetType'] != 'FILE'
        }
        imported_symbols = set()
        trees = {}
        for path in files:
            source = self.root / path
            if source.suffix != '.py' or not source.is_file() or self._generated(path):
                continue
            tree = ast.parse(source.read_text(encoding='utf-8-sig'))
            trees[path] = tree
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                module = '.' * node.level + (node.module or '')
                for alias in node.names:
                    for candidate in self._python_candidates(path, module, alias.name):
                        if candidate in files:
                            imported_symbols.add((candidate, alias.name))
                            break
        # Without a separate schema column for provenance, existing edges cannot
        # safely be classified as obsolete static edges versus manual runtime
        # dependencies. Preserve them conservatively for explicit manual review.
        edges = {r['ID']: set(refs(r['Requires'])) for r in self.rows['overlord']}
        for path, row in files.items():
            source = self.root / path
            if self._generated(path):
                row['Tags'] = ' '.join(sorted(set(row['Tags'].split()) | {'#dead'}))
                self.note(row['ID'], 'Generated cache excluded from source map.')
                continue
            if not source.is_file():
                row['Tags'] = ' '.join(sorted(set(row['Tags'].split()) | {'#dead'}))
                continue
            if source.suffix not in ('.py', '.ts', '.js', '.rs'):
                edges[row['ID']] = set(refs(row['Requires']))
                continue
            body = source.read_text(encoding='utf-8-sig')
            imports: list[str] = []
            discovered: list[tuple[str, str, str]] = []
            if source.suffix == '.py':
                tree = trees[path]
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        imports.extend(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom):
                        imports.extend(
                            '.' * node.level + (node.module or '') + ':' + alias.name
                            for alias in node.names
                        )
                if not path.startswith('tests/'):
                    export_names = None
                    for node in tree.body:
                        if isinstance(node, ast.Assign) and any(
                            isinstance(t, ast.Name) and t.id == '__all__'
                            for t in node.targets
                        ):
                            try:
                                names = ast.literal_eval(node.value)
                                if isinstance(names, (list, tuple)) and all(
                                    isinstance(n, str) for n in names
                                ):
                                    export_names = set(names)
                            except (ValueError, TypeError):
                                pass
                    for node in tree.body:
                        if isinstance(
                            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                        ):
                            if (path, node.name) not in imported_symbols and (
                                node.name not in export_names
                                if export_names is not None
                                else node.name.startswith('_')
                            ):
                                continue
                            kind = (
                                'CLASS'
                                if isinstance(node, ast.ClassDef)
                                else 'FUNCTION'
                            )
                            discovered.append(
                                (node.name, kind, ast.get_docstring(node) or '')
                            )
                            if isinstance(node, ast.ClassDef):
                                discovered.extend(
                                    (
                                        node.name + '.' + m.name,
                                        'METHOD',
                                        ast.get_docstring(m) or '',
                                    )
                                    for m in node.body
                                    if isinstance(
                                        m, (ast.FunctionDef, ast.AsyncFunctionDef)
                                    )
                                    and not m.name.startswith('_')
                                )
                        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                            targets = (
                                node.targets
                                if isinstance(node, ast.Assign)
                                else [node.target]
                            )
                            for target in targets:
                                for child in ast.walk(target):
                                    if isinstance(child, ast.Name) and (
                                        (path, child.id) in imported_symbols
                                        or (
                                            child.id in export_names
                                            if export_names is not None
                                            else not child.id.startswith('_')
                                        )
                                    ):
                                        discovered.append(
                                            (child.id, 'MODULE', 'Public assignment')
                                        )
                        elif isinstance(node, (ast.Import, ast.ImportFrom)):
                            for alias in node.names:
                                name = alias.asname or alias.name.split('.')[0]
                                if name == '*':
                                    continue
                                if (
                                    name in export_names
                                    if export_names is not None
                                    else alias.asname == alias.name
                                    or source.name == '__init__.py'
                                ):
                                    if (
                                        not name.startswith('_')
                                        or export_names is not None
                                    ):
                                        discovered.append(
                                            (name, 'MODULE', 'Public re-export')
                                        )
            else:
                imports = re.findall(r'(?:from\s+|import\s+)[\'\"]([^\'\"]+)', body)
                discovered = [
                    (s, 'MODULE', '')
                    for s in re.findall(
                        r'(?:export\s+(?:default\s+)?(?:abstract\s+)?'
                        r'(?:class|function|async function|interface|type|const)'
                        r'|pub\s+(?:fn|struct))\s+(\w+)',
                        body,
                    )
                ]
                for clause, module in re.findall(
                    r'(?:import|export)\s+(?:type\s+)?\{([^}]+)\}\s+from\s+[\'\"]([^\'\"]+)',
                    body,
                ):
                    for item in clause.split(','):
                        name = (
                            re.sub(r'^type\s+', '', item.strip())
                            .split(' as ')[0]
                            .strip()
                        )
                        if re.fullmatch(r'\w+', name):
                            imports.append(module + ':' + name)
                for clause in re.findall(r'export\s+(?:type\s+)?\{([^}]+)\}', body):
                    for item in clause.split(','):
                        name = (
                            re.sub(r'^type\s+', '', item.strip())
                            .split(' as ')[-1]
                            .strip()
                        )
                        if re.fullmatch(r'\w+', name):
                            discovered.append((name, 'MODULE', 'Public re-export'))
            row['Imports'] = ';'.join(sorted(set(imports)))
            row['Exports'] = ';'.join(s for s, _, _ in discovered if '.' not in s)
            row['UpdatedAt'] = utc()
            found = {s for s, _, _ in discovered}
            for symbol, kind, doc in discovered:
                key = (path, symbol)
                existing = definitions.get(key)
                if existing is not None and '#dead' in existing['Tags'].split():
                    raise ValueError(
                        f'{existing["ID"]}: dead symbol reappeared; '
                        'reconcile its identity explicitly'
                    )
                if existing is None:
                    highest = max(
                        int(_numeric_part(r['ID']))
                        for r in self.rows['overlord']
                    )
                    existing = {k: '' for k in self.columns['overlord']}
                    existing.update(
                        ID=f'OVR-{highest + 1:03}',
                        AssetType=kind,
                        Path=path,
                        Symbol=symbol,
                    )
                    definitions[key] = existing
                    self.rows['overlord'].append(existing)
                existing.update(
                    Exports=symbol,
                    Purpose=doc.split('\n')[0] or f'{kind.lower()} {symbol}',
                    UpdatedAt=utc(),
                    PACRefs=row['PACRefs'],
                    OGMRefs=row['OGMRefs'],
                    NDLRefs=row['NDLRefs'],
                )
                existing['Tags'] = ' '.join(
                    tag for tag in row['Tags'].split() if tag != '#dead'
                )
                edges.setdefault(existing['ID'], set()).add(row['ID'])
            for (registered_path, symbol), existing in definitions.items():
                if registered_path == path and symbol not in found:
                    existing['Tags'] = ' '.join(
                        sorted(set(existing['Tags'].split()) | {'#dead'})
                    )
                    if not existing['Notes'].endswith(
                        'Symbol absent on source refresh.'
                    ):
                        self.note(existing['ID'], 'Symbol absent on source refresh.')
        for path, row in files.items():
            for literal in refs(row['Imports']):
                module, _, symbol = literal.partition(':')
                if path.endswith('.py'):
                    candidates = self._python_candidates(path, module, symbol)
                elif module.startswith('.'):
                    target = os.path.relpath(
                        (self.root / Path(path).parent / module).resolve(), self.root
                    ).replace('\\', '/')
                    candidates = [
                        target + suffix for suffix in ('', '.ts', '.js', '/index.ts')
                    ]
                else:
                    continue
                for candidate in candidates:
                    if candidate in files:
                        edges[row['ID']].add(files[candidate]['ID'])
                        if (candidate, symbol) in definitions:
                            edges[row['ID']].add(definitions[(candidate, symbol)]['ID'])
                        else:
                            # Module imports can use any exported member. Include
                            # that conservative dependency in symbol impact.
                            edges[row['ID']].update(
                                definition['ID']
                                for (defined_path, _), definition in definitions.items()
                                if defined_path == candidate
                                and '#dead' not in definition['Tags'].split()
                            )
                        break
        for row in self.rows['overlord']:
            row['Requires'] = ';'.join(sorted(edges.get(row['ID'], set())))
            row['RequiredBy'] = ';'.join(
                sorted(k for k, v in edges.items() if row['ID'] in v)
            )
        self.wire_references()

    @staticmethod
    def _python_candidates(path: str, module: str, symbol: str) -> list[str]:
        if module.startswith('.'):
            level = len(module) - len(module.lstrip('.'))
            base = Path(path).parent
            for _ in range(level - 1):
                base = base.parent
            targets = [(base / module[level:].replace('.', '/')).as_posix()]
        else:
            target = module.replace('.', '/')
            targets = [target, 'src/' + target]
        if symbol:
            targets = [t.rstrip('/') + '/' + symbol for t in targets] + targets
        return [t + suffix for t in targets for suffix in ('.py', '/__init__.py')]

    def impact(self, identifier: str) -> list[dict]:
        self.find(identifier)
        found = {identifier}
        pending = [identifier]
        while pending:
            current = self.find(pending.pop())
            for target in refs(current.get('RequiredBy', '')):
                if target not in found:
                    found.add(target)
                    pending.append(target)
        return [self.find(i) for i in sorted(found)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root', type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument(
        'command',
        choices=[
            'validate',
            'ready',
            'health',
            'active',
            'query',
            'impact',
            'transition',
            'note',
            'register',
            'sync',
            'recover',
            'refine-dod',
            'absorb',
            'archive',
            'relocate',
        ],
    )
    parser.add_argument('value', nargs='?')
    parser.add_argument('--status')
    parser.add_argument('--path')
    parser.add_argument('--tag')
    parser.add_argument('--fields', default='ID,Title,Path,Symbol,Status')
    parser.add_argument('--note', default='')
    parser.add_argument('--field', default='Notes')
    parser.add_argument('--purpose', default='')
    parser.add_argument('--pac', default='')
    parser.add_argument('--ogm', default='')
    parser.add_argument('--ndl', default='')
    parser.add_argument('--dod', default='')
    parser.add_argument('--evidence', default='')
    parser.add_argument('--destination', default='')
    args = parser.parse_args()
    mutation = args.command in (
        'transition',
        'note',
        'register',
        'sync',
        'recover',
        'refine-dod',
        'absorb',
        'archive',
        'relocate',
    )
    lock = args.root / '.pacer-write.lock'
    locked = False
    try:
        if mutation:
            with lock.open('x') as stream:
                stream.write(f'pid={os.getpid()} utc={utc()}\n')
            locked = True
        if args.command == 'recover':
            Registry.recover(args.root)
            print('PACER transaction recovery complete')
            return 0
        registry = Registry(args.root)
        rows: list[dict] = []
        if args.command == 'validate':
            errors = registry.validate()
            print(
                json.dumps(
                    {
                        'valid': not errors,
                        'errors': errors,
                        'rows': {k: len(v) for k, v in registry.rows.items()},
                    },
                    indent=2,
                )
            )
            return 1 if errors else 0
        if args.command == 'ready':
            rows = registry.ready()
        elif args.command == 'health':
            print(
                json.dumps(
                    dict(Counter(r['Status'] for r in registry.rows['organism'])),
                    indent=2,
                )
            )
        elif args.command == 'active':
            rows = [r for r in registry.rows['nodule'] if r['Status'] == 'ACTIVE']
        elif args.command == 'impact':
            rows = registry.impact(args.value)
        elif args.command == 'query':
            rows = [
                r
                for group in [*registry.rows.values(), registry.archived]
                for r in group
                if (not args.value or r['ID'] == args.value)
                and (not args.path or r.get('Path') == args.path.replace('\\', '/'))
                and (not args.status or r.get('Status') == args.status)
                and (not args.tag or args.tag in r.get('Tags', '').split())
            ]
        elif args.command == 'transition':
            registry.transition(args.value, args.status, args.note)
        elif args.command == 'note':
            registry.note(args.value, args.note, args.field)
        elif args.command == 'register':
            rows = [
                registry.register(
                    args.value, args.purpose, pac=args.pac, ogm=args.ogm, ndl=args.ndl
                )
            ]
        elif args.command == 'sync':
            registry.sync_source()
        elif args.command == 'refine-dod':
            registry.refine_dod(args.value, args.dod, args.note)
        elif args.command == 'absorb':
            registry.absorb(args.value, args.evidence)
        elif args.command == 'archive':
            registry.archive_nodule(args.value)
        elif args.command == 'relocate':
            registry.relocate(args.value, args.destination, args.note)
        if mutation:
            registry.save()
        for row in rows:
            fields = row.keys() if args.fields == '*' else args.fields.split(',')
            print(
                json.dumps({k: row[k] for k in fields if k in row}, ensure_ascii=False)
            )
        return 0
    except (ValueError, OSError, SyntaxError) as exc:
        print(str(exc))
        return 2
    finally:
        if locked:
            lock.unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
