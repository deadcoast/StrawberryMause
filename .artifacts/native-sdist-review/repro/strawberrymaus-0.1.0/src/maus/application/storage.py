"""Validated session reads and atomic same-directory publication."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from maus.domain.session import MausDataMap, _integer


def load_session(path: Path) -> MausDataMap:
    """Load strictly; corruption and incompatible versions remain visible errors."""
    return MausDataMap.from_json(Path(path).read_text(encoding='utf-8-sig'))


def save_session(path: Path, session: MausDataMap) -> None:
    """Validate before writing, flush a sibling, then atomically replace target.

    The caller chooses whether to overwrite. A failure before replacement leaves
    existing bytes intact. Recording recovery and migration choose separate paths.
    Directory power-loss durability depends on the host filesystem; fsync here
    establishes the written file's durability, without claiming power-cut proof.
    """
    _save(path, session, overwrite=True)


def save_version(path: Path, session: MausDataMap) -> None:
    """Publish a named milestone atomically, refusing to overwrite an existing one.

    A same-directory hard link publishes the completed file without replacement
    on Windows and POSIX. Unsupported filesystems fail explicitly rather than
    weakening the no-overwrite promise. This is file versioning, not schema changes.
    """
    _save(path, session, overwrite=False)


def _save(path: Path, session: MausDataMap, *, overwrite: bool) -> None:
    if not isinstance(session, MausDataMap):
        raise ValueError('Save requires a validated MausDataMap')
    session.__post_init__()
    target = Path(path)
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            newline='\n',
            dir=target.parent,
            prefix=f'.{target.name}.',
            suffix='.tmp',
            delete=False,
        ) as stream:
            staged = Path(stream.name)
            header = asdict(session.header)
            if session.header.checksum is None:
                header.pop('checksum')
            stream.write('{"header":')
            json.dump(header, stream, allow_nan=False, separators=(',', ':'))
            stream.write(',"events":[')
            for index, event in enumerate(session.events):
                if index:
                    stream.write(',')
                json.dump(asdict(event), stream, allow_nan=False, separators=(',', ':'))
            stream.write('],"metadata":')
            json.dump(
                asdict(session.metadata), stream, allow_nan=False, separators=(',', ':')
            )
            stream.write('}\n')
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(staged, target)
        else:
            os.link(staged, target)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class MigrationResult:
    session: MausDataMap
    source_sha256: str
    steps: tuple[str, ...]


def migrate_legacy_grid(
    source: Path, target: Path, *, grid_size: int
) -> MigrationResult:
    """Explicitly migrate legacy integer-grid coordinates using supplied scale.

    Historical files did not store their grid size, so neither coordinate maxima
    nor a familiar center value can determine it. The caller provides the scale
    and selects a separate new file; valid normalized files are never auto-migrated.
    The 1.0 legacy spelling becomes its full 1.0.0 semantic spelling. Other major
    formats require their own migration instead of reinterpreting unknown data.
    """
    _integer(grid_size, 'grid_size', 1)
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve():
        raise ValueError('Migration requires a separate target path')
    if target.exists():
        raise FileExistsError('Migration target already exists')
    body = source.read_bytes()
    data = json.loads(body)
    try:
        if data['header']['version'] not in ('1.0', '1.0.0'):
            raise ValueError('Unsupported legacy version')
        for event in data['events']:
            for coordinate in ('x', 'y'):
                value = event['grid'][coordinate]
                if (
                    type(value) not in (int, float)
                    or not math.isfinite(value)
                    or value != int(value)
                    or not 0 <= value <= grid_size
                ):
                    raise ValueError(
                        'Legacy coordinates must be integers within supplied grid'
                    )
                event['grid'][coordinate] = value / grid_size
        data['header']['version'] = '1.0.0'
        had_checksum = 'checksum' in data['header']
        data['header'].pop('checksum', None)
        migrated = MausDataMap.from_json(json.dumps(data))
    except (KeyError, TypeError) as error:
        raise ValueError('Malformed legacy session') from error
    checksum = hashlib.sha256(body).hexdigest()
    steps = (
        f'Source SHA256 {checksum}',
        f'Divided legacy coordinates by explicit grid_size={grid_size}',
        'Wrote normalized schema version 1.0.0 to separate target',
    )
    if had_checksum:
        steps += ('Removed obsolete events checksum after coordinate transformation',)
    save_version(target, migrated)
    return MigrationResult(migrated, checksum, steps)
