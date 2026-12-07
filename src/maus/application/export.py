"""Portable native/coordinate JSON and helper-based AppleScript exports.

JSON retains the legacy pixel field name but declares the actual native units,
resolution, and global origin in its header. Without a live target, stored header
units are unknown and never guessed from display scale or global origins.
AppleScript requires the installed Maus CLI on macOS: its native
scheduler handles down/drag/up/modifiers with the original nonnegative timings.
No imaginary System Events mouse-down/drag commands are generated.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path

from maus.application.publication import publish_text
from maus.application.storage import save_session
from maus.domain.geometry import ScreenSpec, normalized_to_pixel
from maus.domain.session import MausDataMap


@dataclass(frozen=True, slots=True, init=False, eq=False)
class ExportArtifact:
    """Rendered text or a native snapshot rendered only when text is requested."""

    format: str
    _text: str = field(repr=False)
    requirements: tuple[str, ...] = ()
    _session: MausDataMap | None = field(default=None, repr=False)

    def __init__(
        self, format: str, text: str, requirements: tuple[str, ...] = ()
    ) -> None:
        object.__setattr__(self, 'format', format)
        object.__setattr__(self, '_text', text)
        object.__setattr__(self, 'requirements', requirements)
        object.__setattr__(self, '_session', None)

    @property
    def text(self) -> str:
        if self._session is not None:
            return self._session.to_json() + '\n'
        return self._text

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ExportArtifact):
            return NotImplemented
        return (self.format, self.requirements, self.text) == (
            other.format,
            other.requirements,
            other.text,
        )

    def __hash__(self) -> int:
        return hash((self.format, self.text, self.requirements))


def _native_artifact(session: MausDataMap) -> ExportArtifact:
    artifact = ExportArtifact('native', '')
    object.__setattr__(artifact, '_session', session)
    return artifact


def _apple_string(value: str) -> str:
    return (
        '"'
        + value.replace('\\', '\\\\')
        .replace('"', '\\"')
        .replace('\n', '\\n')
        .replace('\r', '\\r')
        + '"'
    )


def render_export(
    session: MausDataMap,
    format: str,
    *,
    screen: ScreenSpec | None = None,
    maus_executable: str = 'maus',
    display_identifier: str | None = None,
) -> ExportArtifact:
    """Render before publication; source objects are never changed.

    screen selects pixel-JSON geometry. Native and AppleScript retain normalized
    source data; AppleScript chooses its live target with display_identifier.
    """
    if not isinstance(session, MausDataMap):
        raise ValueError('Export requires a validated session')
    session.__post_init__()
    target = screen or ScreenSpec(
        *session.header.resolution,
        *session.header.origin,
        coordinate_space='recorded-display-units',
    )
    if format == 'native':
        return _native_artifact(session)
    if format == 'json':
        events = []
        for event in session.events:
            x, y = normalized_to_pixel(event.grid.x, event.grid.y, target)
            events.append(
                {
                    'id': event.id,
                    'time': event.time,
                    'pixel': {'x': x, 'y': y},
                    'type': event.action.type,
                    'button': event.action.button,
                    'modifiers': event.action.modifiers,
                }
            )
        data = {
            'header': {
                'version': '1.0',
                'resolution': [target.width, target.height],
                'origin': [target.origin_x, target.origin_y],
                'duration': session.header.duration,
                'coordinate_space': target.coordinate_space,
            },
            'events': events,
        }
        return ExportArtifact(
            format, json.dumps(data, indent=2, allow_nan=False) + '\n'
        )
    if format != 'applescript':
        raise ValueError(f'Unsupported export format: {format}')
    if (
        not isinstance(maus_executable, str)
        or not maus_executable.strip()
        or '\0' in maus_executable
    ):
        raise ValueError(
            'AppleScript requires a nonempty Maus executable path or command'
        )
    # Validate gesture semantics before emitting an automation artifact.
    from maus.application.playback import PlaybackEngine, PlaybackOptions

    PlaybackEngine._prepare(session, PlaybackOptions())
    timeout_seconds = session.header.duration // 1000 + 61
    if timeout_seconds > (2**31 - 1) // 60:
        raise ValueError('Session exceeds the AppleEvent timeout range')
    payload = base64.b64encode(session.to_json(indent=None).encode('utf-8')).decode(
        'ascii'
    )
    command = 'quoted form of mausExecutable & " play " & quoted form of sessionPath'
    if display_identifier is not None:
        command += ' & " --display " & quoted form of ' + _apple_string(
            display_identifier
        )
    # Helper playback owns all timing; one native run also guarantees final releases.
    script = '\n'.join(
        (
            '-- Generated by StrawberryMaus. Requires the installed Maus CLI on macOS.',
            '-- Set mausExecutable to an absolute path if absent from shell PATH.',
            '-- Uses the chosen/primary display; requires Accessibility access.',
            '-- Embedded data retains ordered times and complete session duration.',
            'property mausExecutable : ' + _apple_string(maus_executable),
            'set sessionPayload to ' + _apple_string(payload),
            'set sessionPath to do shell script "/usr/bin/mktemp -t strawberrymaus"',
            'try',
            '    do shell script ("/usr/bin/printf %s " & '
            'quoted form of sessionPayload & '
            '" | /usr/bin/base64 -D > " & quoted form of sessionPath)',
            f'    with timeout of {timeout_seconds} seconds',
            '        do shell script (' + command + ')',
            '    end timeout',
            'on error errorMessage number errorNumber',
            '    do shell script ("/bin/rm -f -- " & quoted form of sessionPath)',
            '    error errorMessage number errorNumber',
            'end try',
            'do shell script ("/bin/rm -f -- " & quoted form of sessionPath)',
            '',
        )
    )
    return ExportArtifact(
        format,
        script,
        (
            'macOS with StrawberryMaus CLI installed; set mausExecutable to its path',
            'Accessibility permission for the native playback process',
            'AppleScript compilation and native replay must be verified on macOS',
        ),
    )


def export_session(
    session: MausDataMap,
    path: Path,
    format: str,
    *,
    screen: ScreenSpec | None = None,
    maus_executable: str = 'maus',
    display_identifier: str | None = None,
) -> ExportArtifact:
    """Atomically publish the artifact in the chosen directory.

    Native publication streams validated events through storage. Its returned
    artifact keeps the immutable source so accessing text remains compatible,
    without retaining a second complete event graph or reading after commit.
    """
    if format == 'native':
        save_session(path, session)
        return _native_artifact(session)
    artifact = render_export(
        session,
        format,
        screen=screen,
        maus_executable=maus_executable,
        display_identifier=display_identifier,
    )
    publish_text(path, lambda stream: stream.write(artifact.text))
    return artifact
