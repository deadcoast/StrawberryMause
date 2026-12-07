"""Declarative plugin lifecycle; manifests contain data, never executable code.

Hook manifests are JSON objects with name, version, app_versions, schema_versions,
priority, capabilities, and hooks. Hooks map phase names to operation arrays, e.g.
{"pre_capture": [{"operation": "drop_button", "value": "right"}]}.

Supported capabilities: event-filter, session-transform, metadata, export. Native
Python/JS execution, network, arbitrary exporters, and plugin filesystem access
are explicitly unsupported. Filesystem opt-in only permits the host to read
bounded manifests from a chosen directory. This is a restricted interpreter,
not a claim that Python subprocesses form a security sandbox.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path

from maus.application.export import ExportArtifact, render_export
from maus.domain.capture import RawMouseEvent
from maus.domain.packed import PackedEvents
from maus.domain.patterns import PatternAnalysis, PatternSuggestion, analyze_patterns
from maus.domain.session import (
    MAX_INTEGER,
    Grid,
    MausDataMap,
    _integer,
    _object,
    _sequence,
    _text,
)

__all__ = [
    'PluginManifest',
    'PluginManager',
    'PluginDiagnostic',
    'CaptureHookResult',
    'SessionHookResult',
    'ExportHookResult',
    'PatternAnalysis',
    'PatternSuggestion',
    'analyze_patterns',
]

_HOOKS = ('pre_capture', 'post_capture', 'pre_playback', 'export')
_CAPABILITIES = ('event-filter', 'session-transform', 'metadata', 'export')
_OPERATIONS = {
    'drop_button': ('event-filter', ('pre_capture',)),
    'add_tag': ('metadata', ('post_capture', 'pre_playback')),
    'mirror_x': ('session-transform', ('post_capture', 'pre_playback')),
    'mirror_y': ('session-transform', ('post_capture', 'pre_playback')),
    'time_scale': ('session-transform', ('pre_playback',)),
    'compress_stationary': ('session-transform', ('post_capture', 'pre_playback')),
    'export_format': ('export', ('export',)),
}
_MAX_MANIFEST_BYTES = 65536


@dataclass(frozen=True, slots=True)
class HookOperation:
    hook: str
    operation: str
    value: str | float | None = None

    def __post_init__(self) -> None:
        _text(self.hook, 'hook', nonempty=True)
        _text(self.operation, 'operation', nonempty=True)
        if (
            self.operation not in _OPERATIONS
            or self.hook not in _OPERATIONS[self.operation][1]
        ):
            raise ValueError('Unsupported operation or hook combination')
        if self.operation == 'drop_button' and self.value not in (
            'left',
            'right',
            'middle',
        ):
            raise ValueError('drop_button requires left, right, or middle')
        if self.operation == 'add_tag':
            _text(self.value, 'tag', nonempty=True)
            if len(str(self.value)) > 128:
                raise ValueError('Plugin tag must be at most 128 characters')
        if self.operation == 'time_scale':
            value = self.value
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not 0 < value <= MAX_INTEGER
                or not math.isfinite(value)
            ):
                raise ValueError(
                    'time_scale requires a finite positive numeric divisor'
                )
        if self.operation == 'export_format' and self.value not in (
            'native',
            'json',
            'applescript',
        ):
            raise ValueError('Unsupported declarative export format')
        if (
            self.operation in ('mirror_x', 'mirror_y', 'compress_stationary')
            and self.value is not None
        ):
            raise ValueError('This operation accepts no value')


@dataclass(frozen=True, slots=True)
class PluginManifest:
    name: str
    version: str
    app_versions: tuple[str, ...]
    schema_versions: tuple[str, ...]
    priority: int
    capabilities: tuple[str, ...]
    hooks: tuple[HookOperation, ...]

    def __post_init__(self) -> None:
        _text(self.name, 'name', nonempty=True)
        if not isinstance(self.version, str) or not re.fullmatch(
            r'\d+\.\d+\.\d+', self.version
        ):
            raise ValueError('Plugin version must be major.minor.patch')
        _integer(self.priority, 'priority', -MAX_INTEGER)
        for field in ('app_versions', 'schema_versions', 'capabilities', 'hooks'):
            object.__setattr__(self, field, _sequence(getattr(self, field), field))
        for versions in (self.app_versions, self.schema_versions):
            if not versions or any(not isinstance(item, str) for item in versions):
                raise ValueError('Compatible versions must be nonempty string arrays')
        if any(capability not in _CAPABILITIES for capability in self.capabilities):
            raise ValueError(
                'Unsupported capability: code, network and plugin filesystem '
                'are unavailable'
            )
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError('Duplicate plugin capability')
        if not self.hooks or len(self.hooks) > 32:
            raise ValueError('Plugin must have 1..32 declarative operations')
        for operation in self.hooks:
            if not isinstance(operation, HookOperation):
                raise ValueError('Plugin hooks must be validated operations')
            if _OPERATIONS[operation.operation][0] not in self.capabilities:
                raise ValueError(f'Missing named capability for {operation.operation}')

    @staticmethod
    def from_json(text: str) -> PluginManifest:
        if len(text.encode('utf-8')) > _MAX_MANIFEST_BYTES:
            raise ValueError('Plugin manifest exceeds 64 KiB')
        data = _object(
            json.loads(text),
            {
                'name',
                'version',
                'app_versions',
                'schema_versions',
                'priority',
                'capabilities',
                'hooks',
            },
        )
        hooks = _object(data['hooks'], set(), set(_HOOKS))
        operations: list[HookOperation] = []
        for hook in _HOOKS:
            for value in _sequence(hooks.get(hook, ()), hook):
                item = _object(value, {'operation'}, {'value'})
                operations.append(
                    HookOperation(hook, item['operation'], item.get('value'))
                )
        return PluginManifest(
            data['name'],
            data['version'],
            data['app_versions'],
            data['schema_versions'],
            data['priority'],
            data['capabilities'],
            tuple(operations),
        )


@dataclass(frozen=True, slots=True)
class PluginDiagnostic:
    plugin: str
    hook: str
    message: str


@dataclass(frozen=True, slots=True)
class CaptureHookResult:
    event: RawMouseEvent | None
    diagnostics: tuple[PluginDiagnostic, ...]


@dataclass(frozen=True, slots=True)
class SessionHookResult:
    session: MausDataMap
    diagnostics: tuple[PluginDiagnostic, ...]


@dataclass(frozen=True, slots=True)
class ExportHookResult:
    artifact: ExportArtifact | None
    diagnostics: tuple[PluginDiagnostic, ...]


def _supports_schema(plugin: PluginManifest, version: str) -> bool:
    # The file contract defines 1.0 and 1.0.0 as two spellings of one schema.
    versions = ('1.0', '1.0.0') if version in ('1.0', '1.0.0') else (version,)
    return any(candidate in plugin.schema_versions for candidate in versions)


def _check_session_schema(plugin: PluginManifest, session: MausDataMap) -> None:
    if not _supports_schema(plugin, session.header.version):
        raise ValueError(
            f'Plugin {plugin.name} is incompatible with session schema '
            f'{session.header.version}'
        )


def _transform(session: MausDataMap, operation: HookOperation) -> MausDataMap:
    name = operation.operation
    if name == 'add_tag':
        tag = str(operation.value)
        tags = session.metadata.tags
        if tag not in tags:
            return replace(
                session, metadata=replace(session.metadata, tags=(*tags, tag))
            )
        return session
    if name == 'compress_stationary':
        analysis = analyze_patterns(session)
        return analysis.suggestions[0].preview if analysis.suggestions else session
    events = session.events
    materialize = PackedEvents if isinstance(events, PackedEvents) else tuple
    duration = session.header.duration
    if name in ('mirror_x', 'mirror_y'):
        events = materialize(
            replace(
                event,
                grid=Grid(
                    1 - event.grid.x if name == 'mirror_x' else event.grid.x,
                    1 - event.grid.y if name == 'mirror_y' else event.grid.y,
                ),
            )
            for event in events
        )
    elif name == 'time_scale':
        factor = operation.value
        if not isinstance(factor, (int, float)):
            raise ValueError('time_scale requires a numeric divisor')
        events = materialize(
            replace(event, time=round(event.time / factor)) for event in events
        )
        duration = round(duration / factor)
    else:
        raise ValueError(f'Operation {name} does not transform sessions')
    unchanged = events == session.events
    if unchanged:
        events = session.events
        if duration == session.header.duration:
            return session
    return replace(
        session,
        events=events,
        header=replace(
            session.header,
            duration=duration,
            checksum=session.header.checksum if unchanged else None,
        ),
    )


class PluginManager:
    def __init__(
        self,
        plugins: tuple[PluginManifest, ...] = (),
        *,
        allow_manifest_files: bool = False,
        app_version: str = '0.1.0',
        schema_version: str = '1.0',
    ) -> None:
        if type(allow_manifest_files) is not bool:
            raise ValueError('Filesystem opt-in must be an explicit boolean')
        self.allow_manifest_files = allow_manifest_files
        self.app_version, self.schema_version = app_version, schema_version
        self._plugins: dict[str, PluginManifest] = {}
        self._disabled: set[str] = set()
        for plugin in plugins:
            self.register(plugin)

    @property
    def plugins(self) -> tuple[PluginManifest, ...]:
        return tuple(
            sorted(
                self._plugins.values(),
                key=lambda plugin: (plugin.priority, plugin.name),
            )
        )

    def register(self, plugin: PluginManifest) -> None:
        if not isinstance(plugin, PluginManifest):
            raise ValueError('Register requires a validated PluginManifest')
        if self.app_version not in plugin.app_versions or not _supports_schema(
            plugin, self.schema_version
        ):
            raise ValueError(
                f'Plugin {plugin.name} is incompatible with this app/schema'
            )
        if plugin.name in self._plugins:
            raise ValueError(f'Duplicate plugin name: {plugin.name}')
        self._plugins[plugin.name] = plugin

    def snapshot(self) -> PluginManager:
        """Independent worker configuration; file loading is always disabled."""
        result = PluginManager(
            self.plugins,
            app_version=self.app_version,
            schema_version=self.schema_version,
        )
        result._disabled = self._disabled.copy()
        return result

    def enable(self, name: str, enabled: bool) -> None:
        if name not in self._plugins:
            raise ValueError(f'Unknown plugin: {name}')
        if type(enabled) is not bool:
            raise ValueError('Plugin enabled state must be boolean')
        self._disabled.discard(name) if enabled else self._disabled.add(name)

    def is_enabled(self, name: str) -> bool:
        if name not in self._plugins:
            raise ValueError(f'Unknown plugin: {name}')
        return name not in self._disabled

    @property
    def export_formats(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                str(operation.value)
                for _, operations in self._active('export')
                for operation in operations
            )
        )

    def unregister(self, name: str) -> None:
        if name not in self._plugins:
            raise ValueError(f'Unknown plugin: {name}')
        del self._plugins[name]
        self._disabled.discard(name)

    def load_directory(self, path: Path) -> tuple[PluginDiagnostic, ...]:
        if not self.allow_manifest_files:
            raise PermissionError('Loading plugin manifests requires filesystem opt-in')
        directory = Path(path).resolve(strict=True)
        if not directory.is_dir():
            raise ValueError('Plugin path must be a directory')
        diagnostics = []
        files = sorted(directory.glob('*.maus-plugin.json'))
        if len(files) > 128:
            raise ValueError('Plugin directory exceeds 128 manifests')
        for file in files:
            try:
                if file.resolve().parent != directory:
                    raise ValueError('Manifest must stay inside the selected directory')
                with file.open('rb') as stream:
                    body = stream.read(_MAX_MANIFEST_BYTES + 1)
                if len(body) > _MAX_MANIFEST_BYTES:
                    raise ValueError('Plugin manifest exceeds 64 KiB')
                self.register(PluginManifest.from_json(body.decode('utf-8-sig')))
            except (OSError, ValueError, RecursionError) as error:
                diagnostics.append(PluginDiagnostic(file.name, 'load', str(error)))
        return tuple(diagnostics)

    def _active(
        self, hook: str
    ) -> tuple[tuple[PluginManifest, tuple[HookOperation, ...]], ...]:
        return tuple(
            (plugin, tuple(op for op in plugin.hooks if op.hook == hook))
            for plugin in self.plugins
            if plugin.name not in self._disabled
        )

    def pre_capture(self, raw: RawMouseEvent) -> CaptureHookResult:
        current: RawMouseEvent | None = raw
        diagnostics = []
        for plugin, operations in self._active('pre_capture'):
            try:
                candidate = current
                for operation in operations:
                    if (
                        candidate is not None
                        and candidate.type != 'move'
                        and candidate.button == operation.value
                    ):
                        candidate = None
                current = candidate
            except (TypeError, ValueError) as error:
                diagnostics.append(
                    PluginDiagnostic(plugin.name, 'pre_capture', str(error))
                )
        return CaptureHookResult(current, tuple(diagnostics))

    def transform(self, hook: str, session: MausDataMap) -> SessionHookResult:
        if hook not in ('post_capture', 'pre_playback'):
            raise ValueError('Session transforms require post_capture or pre_playback')
        current = session
        diagnostics = []
        for plugin, operations in self._active(hook):
            if not operations:
                continue
            try:
                _check_session_schema(plugin, current)
                candidate = current
                for operation in operations:
                    candidate = _transform(candidate, operation)
                current = candidate
            except (TypeError, ValueError, OverflowError) as error:
                diagnostics.append(PluginDiagnostic(plugin.name, hook, str(error)))
        return SessionHookResult(current, tuple(diagnostics))

    def export(self, session: MausDataMap, format: str) -> ExportHookResult:
        diagnostics = []
        for plugin, operations in self._active('export'):
            for operation in operations:
                if operation.value == format:
                    try:
                        _check_session_schema(plugin, session)
                        return ExportHookResult(
                            render_export(session, format), tuple(diagnostics)
                        )
                    except (TypeError, ValueError, OverflowError) as error:
                        diagnostics.append(
                            PluginDiagnostic(plugin.name, 'export', str(error))
                        )
        return ExportHookResult(None, tuple(diagnostics))
