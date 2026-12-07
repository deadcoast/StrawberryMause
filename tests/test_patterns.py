from __future__ import annotations

import gc
import importlib.util
import tracemalloc
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from threading import Event as StopEvent

import pytest

from maus.application.extensions import HookOperation, PluginManager, PluginManifest
from maus.application.playback import PlaybackControl, PlaybackEngine, PlaybackOptions
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.packed import PackedEvents
from maus.domain.patterns import analyze_patterns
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
from maus.platforms.base import Display


def test_pattern_proposals_module_is_available() -> None:
    assert importlib.util.find_spec('maus.domain.patterns') is not None


def session() -> MausDataMap:
    events = []
    for index, start in enumerate((0, 100)):
        for offset, kind in (
            (0, 'click'),
            (10, 'drag'),
            (20, 'drag'),
            (30, 'drag'),
            (40, 'release'),
        ):
            events.append(
                Event(
                    f'{index}-{offset}',
                    start + offset,
                    Grid(0.5, 0.5),
                    Action(kind, 'left', ()),
                )
            )
    return with_checksum(
        MausDataMap(
            Header('1.0', '0', 150, (100, 100)), tuple(events), Metadata((), '', '')
        )
    )


def test_exact_repeated_gestures_and_reversible_stationary_proposal() -> None:
    original = session()
    analysis = analyze_patterns(original)
    assert len(analysis.repeated_workflows) == 1
    repeated = analysis.repeated_workflows[0]
    assert repeated.occurrences == 2
    assert repeated.start_times_ms == (0, 100)
    assert repeated.duration_ms == 40
    proposal = analysis.suggestions[0]
    assert proposal.removed_ids == ('0-20', '1-20')
    candidate = proposal.apply(original)
    assert candidate.header.checksum is None
    assert candidate.header.duration == 150
    assert proposal.revert(candidate) is original
    assert [
        event for event in candidate.events if event.action.type in ('click', 'release')
    ] == [
        event for event in original.events if event.action.type in ('click', 'release')
    ]
    # Piecewise modeled state at every millisecond remains exactly the same.
    for instant in range(151):
        before = [event for event in original.events if event.time <= instant][-1]
        after = [event for event in candidate.events if event.time <= instant][-1]
        assert (before.grid, before.action) == (after.grid, after.action)
    editor = TimelineEditor(original)
    editor.apply_session(candidate)
    assert editor.session is candidate
    editor.undo()
    assert editor.session is original
    editor.redo()
    assert editor.session is candidate


def test_pattern_proposal_rejects_stale_source_and_preserves_incomplete_gesture() -> (
    None
):
    original = session()
    proposal = analyze_patterns(original).suggestions[0]
    changed = replace(original, metadata=Metadata(('edited',), '', ''))
    with pytest.raises(ValueError, match='stale'):
        proposal.apply(changed)
    incomplete = replace(
        original,
        header=replace(original.header, checksum=None),
        events=original.events[:-1],
    )
    assert not analyze_patterns(incomplete).repeated_workflows


class _RangePlayback:
    """Inert cursor state and clock; no native platform operations are available."""

    def __init__(self) -> None:
        self.now = 0.0
        self.cursor = Grid(0.1, 0.1)

    def clock(self) -> float:
        return self.now

    def wait(self, seconds: float) -> None:
        self.now += seconds

    def displays(self) -> tuple[Display, ...]:
        raise AssertionError('Range regression must use recorded screen geometry')

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        raise AssertionError('Range regression must not capture input')

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        self.cursor = event.grid

    def stop_requested(self) -> bool:
        return False

    def release_all(self) -> None:
        pass


def _cursor_after_range(source: MausDataMap) -> Grid:
    backend = _RangePlayback()
    result = PlaybackEngine(backend, backend.clock, backend.wait).run(
        source,
        PlaybackOptions(start_ms=10, end_ms=15),
        PlaybackControl(backend.clock),
    )
    assert result.status == 'completed'
    assert result.position_ms == 15
    return backend.cursor


def _compress_plugin(source: MausDataMap) -> MausDataMap:
    plugin = PluginManifest(
        'stationary',
        '1.0.0',
        ('0.1.0',),
        ('1.0',),
        0,
        ('session-transform',),
        (HookOperation('pre_playback', 'compress_stationary'),),
    )
    result = PluginManager((plugin,)).transform('pre_playback', source)
    assert not result.diagnostics
    return result.session


@pytest.mark.parametrize('via_plugin', [False, True])
@pytest.mark.parametrize('times', [(0, 10, 20), (0, 10, 10, 10, 20)])
def test_stationary_free_moves_preserve_cursor_inside_selected_range(
    times: tuple[int, ...], via_plugin: bool
) -> None:
    source = with_checksum(
        MausDataMap(
            Header('1.0', '0', 30, (100, 100)),
            tuple(
                Event(str(index), time, Grid(0.7, 0.8), Action('move', 'left', ()))
                for index, time in enumerate(times)
            ),
            Metadata(('exact',), 'retained description', 'author'),
        )
    )
    if via_plugin:
        candidate = _compress_plugin(source)
    else:
        proposals = analyze_patterns(source).suggestions
        candidate = proposals[0].apply(source) if proposals else source

    assert _cursor_after_range(source) == Grid(0.7, 0.8)
    assert _cursor_after_range(candidate) == _cursor_after_range(source)
    assert candidate.metadata == source.metadata
    assert candidate.header.duration == source.header.duration
    if len(times) == 3:
        assert candidate is source
    else:
        # Compression still removes simultaneous duplicates, retaining one
        # equivalent dispatch at every timestamp a selected range can include.
        assert tuple(event.id for event in candidate.events) == ('0', '1', '4')
        assert candidate.header.checksum is None


def test_pre_playback_plugin_still_compresses_stationary_drag_samples() -> None:
    source = session()
    candidate = _compress_plugin(source)
    proposal = analyze_patterns(source).suggestions[0]
    assert candidate == proposal.preview
    assert len(candidate.events) == len(source.events) - 2
    assert proposal.revert(candidate) is source


def _large_pattern_source(kind: str, count: int = 40_000) -> MausDataMap:
    def events() -> Iterator[Event]:
        for index in range(count):
            if kind == 'repeated':
                offset = index % 5
                action = (
                    'click' if offset == 0 else 'release' if offset == 4 else 'drag'
                )
                timestamp = (index // 5) * 50 + offset * 8
            else:
                action = (
                    'click'
                    if index == 0
                    else 'release'
                    if index == count - 1
                    else 'drag'
                )
                timestamp = index * 8
            grid = (
                Grid((index % 1920) / 1920, ((index * 7) % 1080) / 1080)
                if kind == 'moving_drag'
                or (kind == 'late_stationary' and index < count - 5)
                else Grid(0.5, 0.5)
            )
            yield Event(
                f'{index:08x}-1234-5678-9012-123456789abc',
                timestamp,
                grid,
                Action(action, 'left', ()),
            )

    packed = PackedEvents(events())
    return MausDataMap(
        Header('1.0', '2026-09-15', packed.time_at(-1) + 8, (1920, 1080)),
        packed,
        Metadata((), '', ''),
    )


@pytest.mark.parametrize(
    ('kind', 'via_plugin', 'budget'),
    [
        ('moving_drag', False, 2_000_000),
        ('late_stationary', False, 4_000_000),
        ('stationary_drag', False, 6_000_000),
        ('repeated', False, 8_000_000),
        ('repeated', True, 8_000_000),
    ],
)
def test_long_pattern_analysis_and_preview_keep_compact_storage(
    kind: str, via_plugin: bool, budget: int
) -> None:
    source = _large_pattern_source(kind)
    gc.collect()
    before = sum(isinstance(value, Event) for value in gc.get_objects())
    tracemalloc.start()
    try:
        if via_plugin:
            candidate = _compress_plugin(source)
        else:
            result = analyze_patterns(source)
            candidate = result.suggestions[0].preview if result.suggestions else source
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    after = sum(isinstance(value, Event) for value in gc.get_objects())
    assert peak < budget
    assert after == before
    assert type(candidate.events) is PackedEvents
    assert candidate.header.duration == source.header.duration
    assert candidate.metadata == source.metadata
    if kind == 'moving_drag':
        assert candidate is source
    elif kind == 'stationary_drag':
        assert len(candidate.events) == 4
    elif kind == 'late_stationary':
        assert len(candidate.events) == 39_998
    else:
        assert len(candidate.events) == 32_000


@pytest.mark.parametrize('difference', ['grid', 'modifiers', 'timing'])
def test_fingerprint_collisions_require_exact_values_and_first_seen_group_order(
    monkeypatch: pytest.MonkeyPatch, difference: str
) -> None:
    import maus.domain.patterns as patterns

    fingerprinted: list[int] = []

    def collide(events: Sequence[Event], start: int, stop: int) -> int:
        # A/C share a bucket, B does not. Flattening bucket order would produce
        # A/C/B instead of the required global first-seen A/B/C order.
        fingerprinted.append(start)
        return 1 if events[start].id.startswith('b') else 0

    monkeypatch.setattr(patterns, '_fingerprint', collide, raising=False)
    events = []
    for occurrence, name in enumerate(('a', 'b', 'c', 'a', 'b', 'c')):
        group = ord(name) - ord('a')
        grid = Grid((group + 1) / 10, 0.5) if difference == 'grid' else Grid(0.5, 0.5)
        modifiers = (
            (('ctrl', 'shift'), ('alt',), ('shift', 'ctrl'))[group]
            if difference == 'modifiers'
            else ()
        )
        middle = 4 + group if difference == 'timing' else 4
        for offset, action in ((0, 'click'), (middle, 'drag'), (12, 'release')):
            events.append(
                Event(
                    f'{name}-{occurrence}-{action}',
                    occurrence * 100 + offset,
                    grid,
                    Action(action, 'left', modifiers),
                )
            )
    source = MausDataMap(
        Header('1.0', '0', 600, (100, 100)), tuple(events), Metadata((), '', '')
    )
    result = analyze_patterns(source)
    assert len(fingerprinted) == 6
    assert len(result.repeated_workflows) == 3
    assert [pattern.start_times_ms for pattern in result.repeated_workflows] == [
        (0, 300),
        (100, 400),
        (200, 500),
    ]
    assert [pattern.event_groups[0][0] for pattern in result.repeated_workflows] == [
        'a-0-click',
        'b-1-click',
        'c-2-click',
    ]
    assert not result.suggestions


def test_repeated_gestures_keep_signed_zero_value_equality() -> None:
    events = tuple(
        Event(
            f'{occurrence}-{kind}',
            occurrence * 100 + offset,
            Grid(-0.0 if occurrence else 0.0, 0.5),
            Action(kind, 'left', ()),
        )
        for occurrence in range(2)
        for offset, kind in ((0, 'click'), (10, 'release'))
    )
    source = MausDataMap(
        Header('1.0', '0', 120, (100, 100)), events, Metadata((), '', '')
    )
    result = analyze_patterns(source)
    assert len(result.repeated_workflows) == 1
    assert result.repeated_workflows[0].event_groups == (
        ('0-click', '0-release'),
        ('1-click', '1-release'),
    )


def test_gesture_spans_preserve_multi_button_and_incomplete_boundaries() -> None:
    events = []
    for occurrence in range(3):
        for offset, kind, button in (
            (0, 'click', 'left'),
            (0, 'click', 'right'),
            (10, 'drag', 'left'),
            (20, 'release', 'left'),
            (30, 'release', 'right'),
        ):
            if occurrence == 2 and button == 'right' and kind == 'release':
                continue
            events.append(
                Event(
                    f'{occurrence}-{kind}-{button}',
                    occurrence * 100 + offset,
                    Grid(0.5, 0.5),
                    Action(kind, button, ()),
                )
            )
    source = MausDataMap(
        Header('1.0', '0', 250, (100, 100)), tuple(events), Metadata((), '', '')
    )
    result = analyze_patterns(source)
    assert len(result.repeated_workflows) == 1
    repeated = result.repeated_workflows[0]
    assert repeated.start_times_ms == (0, 100) and repeated.duration_ms == 30
    assert repeated.event_groups == (
        tuple(event.id for event in events[:5]),
        tuple(event.id for event in events[5:10]),
    )
    assert not result.suggestions and len(source.events) == 14
