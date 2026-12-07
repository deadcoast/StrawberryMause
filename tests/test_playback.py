"""PAC-006 deterministic scheduling and owned-input cleanup contracts."""

from __future__ import annotations

from collections.abc import Callable
from threading import Event as StopEvent

import pytest

from maus.application.playback import (
    PlaybackControl,
    PlaybackEngine,
    PlaybackOptions,
)
from maus.domain.capture import RawMouseEvent
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.platforms.base import Display, NativeError


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.on_wait: Callable[[], None] | None = None
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds
        if self.on_wait:
            self.on_wait()


class Backend:
    def __init__(self, clock: Clock, dispatch_cost: float = 0) -> None:
        self.clock = clock
        self.dispatch_cost = dispatch_cost
        self.sent: list[tuple[float, Event, ScreenSpec]] = []
        self.released: list[float] = []
        self.escape = False
        self.polls: list[float] = []
        self.failure: Exception | None = None
        self.on_dispatch: Callable[[], None] | None = None

    def displays(self) -> tuple[Display, ...]:
        raise AssertionError('Playback must use its supplied target screen')

    def capture(
        self,
        emit: Callable[[RawMouseEvent], None],
        stop: StopEvent,
        duration_ms: int | None = None,
    ) -> None:
        raise AssertionError('Playback must never begin capture')

    def dispatch(self, event: Event, screen: ScreenSpec) -> None:
        self.sent.append((self.clock(), event, screen))
        self.clock.now += self.dispatch_cost
        if self.on_dispatch:
            self.on_dispatch()
        if self.failure:
            raise self.failure

    def release_all(self) -> None:
        self.released.append(self.clock())

    def stop_requested(self) -> bool:
        self.polls.append(self.clock())
        return self.escape


def session(*times: int, duration: int = 1000) -> MausDataMap:
    return MausDataMap(
        Header('1.0', '2026-09-14T00:00:00Z', duration, (1920, 1080), (-1920, 0)),
        tuple(
            Event(str(index), time, Grid(0.5, 0.5), Action('move', 'left', ()))
            for index, time in enumerate(times)
        ),
        Metadata((), '', ''),
    )


def test_deadlines_do_not_accumulate_dispatch_cost_and_wait_final_duration() -> None:
    clock = Clock()
    backend = Backend(clock, dispatch_cost=0.025)
    control = PlaybackControl(clock=clock)
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0, 100, 200, duration=300), PlaybackOptions(), control
    )
    assert [sent[0] for sent in backend.sent] == pytest.approx([0.0, 0.1, 0.2])
    assert clock() == pytest.approx(0.3)
    assert result.status == 'completed'
    assert result.position_ms == 300
    assert result.events_dispatched == 3
    assert backend.released == pytest.approx([0.3])


@pytest.mark.parametrize(('speed', 'expected'), [(2.0, [0.0, 0.2]), (0.5, [0.0, 0.8])])
def test_speed_and_range_offsets_are_relative_to_selected_start(
    speed: float, expected: list[float]
) -> None:
    clock = Clock()
    backend = Backend(clock)
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0, 200, 600, 900),
        PlaybackOptions(speed=speed, start_ms=200, end_ms=600),
        PlaybackControl(clock=clock),
    )
    assert [entry[0] for entry in backend.sent] == pytest.approx(expected)
    assert [entry[1].time for entry in backend.sent] == [200, 600]
    assert result.position_ms == 600


def test_pause_duration_is_removed_from_absolute_schedule() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)
    paused = False

    def operate() -> None:
        nonlocal paused
        if not paused and clock() >= 0.05:
            control.pause()
            paused = True
        if paused and clock() >= 0.25:
            control.resume()

    clock.on_wait = operate
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0, 100, duration=200), PlaybackOptions(), control
    )
    assert [sent[0] for sent in backend.sent] == pytest.approx([0.0, 0.3])
    assert clock() == pytest.approx(0.4)
    assert result.position_ms == 200


def test_escape_interrupts_pause_within_poll_interval() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)
    control.pause()
    clock.on_wait = lambda: setattr(backend, 'escape', clock() >= 0.05)
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0), PlaybackOptions(), control
    )
    assert result.status == 'stopped'
    assert not backend.sent
    assert clock() == pytest.approx(0.05)
    assert max(clock.waits) <= 0.01
    assert backend.released == pytest.approx([0.05])


def test_stop_before_run_is_not_reset() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)
    control.stop()
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0), PlaybackOptions(), control
    )
    assert result.status == 'stopped'
    assert backend.sent == []
    assert backend.released == [0.0]


@pytest.mark.parametrize(
    'speed', [0, -1, float('nan'), float('inf'), -float('inf'), True]
)
def test_invalid_speed_has_no_native_side_effects(speed: float) -> None:
    clock = Clock()
    backend = Backend(clock)
    with pytest.raises(ValueError):
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            session(0), PlaybackOptions(speed=speed), PlaybackControl(clock=clock)
        )
    assert not backend.sent and not backend.released and not backend.polls


@pytest.mark.parametrize(
    ('start', 'end', 'loop'),
    [
        (-1, None, False),
        (True, None, False),
        (200, 100, False),
        (0, 1001, False),
        (1001, None, False),
        (0, 0, True),
    ],
)
def test_invalid_range_has_no_native_side_effects(
    start: int, end: int | None, loop: bool
) -> None:
    clock = Clock()
    backend = Backend(clock)
    with pytest.raises(ValueError):
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            session(0),
            PlaybackOptions(start_ms=start, end_ms=end, loop=loop),
            PlaybackControl(clock=clock),
        )
    assert not backend.sent and not backend.released and not backend.polls


def test_loop_boundaries_release_input_without_added_gap() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)

    def stop_after_third() -> None:
        if len(backend.sent) == 3:
            control.stop()

    backend.on_dispatch = stop_after_third
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0, duration=100), PlaybackOptions(loop=True), control
    )
    assert [sent[0] for sent in backend.sent] == pytest.approx([0, 0.1, 0.2])
    assert backend.released == pytest.approx([0.1, 0.2, 0.2])
    assert result.status == 'stopped'
    assert result.loops_completed == 2


def test_mid_drag_range_reconstructs_held_button_at_latest_position() -> None:
    original = session(duration=400)
    recording = MausDataMap(
        original.header,
        (
            Event('press', 0, Grid(0.1, 0.2), Action('click', 'left', ('shift',))),
            Event('drag', 100, Grid(0.3, 0.4), Action('drag', 'left', ('shift',))),
            Event('release', 300, Grid(0.8, 0.9), Action('release', 'left', ())),
        ),
        original.metadata,
    )
    clock = Clock()
    backend = Backend(clock)
    PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        recording, PlaybackOptions(start_ms=200), PlaybackControl(clock=clock)
    )
    assert [sent[0] for sent in backend.sent] == pytest.approx([0, 0.1])
    assert [(sent[1].action.type, sent[1].grid) for sent in backend.sent] == [
        ('click', Grid(0.3, 0.4)),
        ('release', Grid(0.8, 0.9)),
    ]
    assert backend.sent[0][1].action.modifiers == ('shift',)
    assert backend.released == pytest.approx([0.2])


def test_move_while_button_held_is_rejected_before_dispatch() -> None:
    original = session(duration=200)
    invalid = MausDataMap(
        original.header,
        (
            Event('press', 0, Grid(0, 0), Action('click', 'left', ())),
            Event('move', 100, Grid(1, 1), Action('move', 'left', ())),
        ),
        original.metadata,
    )
    clock = Clock()
    backend = Backend(clock)
    with pytest.raises(ValueError, match='held'):
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            invalid, PlaybackOptions(), PlaybackControl(clock=clock)
        )
    assert not backend.sent and not backend.released


def test_dispatch_failure_preserves_error_and_releases_owned_input() -> None:
    clock = Clock()
    backend = Backend(clock)
    failure = NativeError('Partial native insertion')
    backend.failure = failure
    with pytest.raises(NativeError) as raised:
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            session(0), PlaybackOptions(), PlaybackControl(clock=clock)
        )
    assert raised.value is failure
    assert backend.released == [0.0]


def test_callback_failure_releases_input_and_preserves_error() -> None:
    clock = Clock()
    backend = Backend(clock)

    def fail_progress(position: int) -> None:
        if position >= 10:
            raise RuntimeError('UI callback failed')

    with pytest.raises(RuntimeError, match='UI callback failed'):
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            session(0), PlaybackOptions(), PlaybackControl(clock=clock), fail_progress
        )
    assert len(backend.sent) == 1
    assert backend.released == pytest.approx([0.01])


def test_explicit_target_screen_overrides_recorded_display() -> None:
    clock = Clock()
    backend = Backend(clock)
    target = ScreenSpec(2560, 1440, 1920, -500)
    PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0, duration=0),
        PlaybackOptions(),
        PlaybackControl(clock=clock),
        screen=target,
    )
    assert backend.sent[0][2] == target


def test_full_range_does_not_reconstruct_an_extra_press() -> None:
    original = session(duration=100)
    recording = MausDataMap(
        original.header,
        (
            Event('press', 0, Grid(0, 0), Action('click', 'left', ())),
            Event('release', 100, Grid(1, 1), Action('release', 'left', ())),
        ),
        original.metadata,
    )
    clock = Clock()
    backend = Backend(clock)
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        recording, PlaybackOptions(), PlaybackControl(clock=clock)
    )
    assert [entry[1].id for entry in backend.sent] == ['press', 'release']
    assert result.events_dispatched == 2


def test_stop_in_progress_callback_prevents_due_event_dispatch() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)

    def stop(position: int) -> None:
        control.stop()

    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0), PlaybackOptions(), control, stop
    )
    assert result.status == 'stopped'
    assert not backend.sent


def test_progress_freezes_during_pause_and_reaches_selected_end() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)
    readings: list[tuple[float, int]] = []
    control.pause()

    def resume() -> None:
        if clock() >= 0.1:
            control.resume()

    clock.on_wait = resume
    PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(duration=100),
        PlaybackOptions(),
        control,
        lambda position: readings.append((clock(), position)),
    )
    assert readings[0] == (0, 0)
    assert all(position == 0 for stamp, position in readings if stamp <= 0.1)
    assert readings[-1][1] == 100


def test_cleanup_failure_does_not_replace_primary_dispatch_error() -> None:
    clock = Clock()
    primary = NativeError('Partial injection')

    class FailingCleanup(Backend):
        def release_all(self) -> None:
            super().release_all()
            raise NativeError('Release failed')

    backend = FailingCleanup(clock)
    backend.failure = primary
    with pytest.raises(NativeError) as raised:
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            session(0), PlaybackOptions(), PlaybackControl(clock=clock)
        )
    assert raised.value is primary
    assert any('Release failed' in note for note in primary.__notes__)


def test_tiny_speed_overflow_is_rejected_before_native_calls() -> None:
    clock = Clock()
    backend = Backend(clock)
    with pytest.raises(ValueError):
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            session(0), PlaybackOptions(speed=1e-320), PlaybackControl(clock=clock)
        )
    assert not backend.polls and not backend.sent and not backend.released


def test_callback_cost_does_not_add_an_obsolete_wait() -> None:
    clock = Clock()
    backend = Backend(clock)

    def progress(position: int) -> None:
        clock.now += 0.02

    PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(10, duration=10),
        PlaybackOptions(),
        PlaybackControl(clock=clock),
        progress,
    )
    assert backend.sent[0][0] == pytest.approx(0.02)


def test_pause_requested_by_progress_blocks_event_until_resume() -> None:
    clock = Clock()
    backend = Backend(clock)
    control = PlaybackControl(clock=clock)

    def progress(position: int) -> None:
        if position == 0:
            control.pause()

    def resume() -> None:
        if clock() >= 0.05:
            control.resume()

    clock.on_wait = resume
    PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        session(0, duration=0), PlaybackOptions(), control, progress
    )
    assert backend.sent[0][0] == pytest.approx(0.05)


@pytest.mark.parametrize('count', [4000, 40000])
def test_packed_preparation_retains_source_instead_of_decoded_selection(
    count: int,
) -> None:
    import tracemalloc
    from dataclasses import replace

    from maus.domain.packed import PackedEvents

    source = replace(
        session(duration=count),
        events=PackedEvents(
            Event(str(index), index, Grid(0.25, 0.75), Action('move', 'left', ()))
            for index in range(count)
        ),
    )
    tracemalloc.start()
    try:
        end, reconstructed, selected = PlaybackEngine._prepare(
            source, PlaybackOptions()
        )
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The previous preparation retained this decoded tuple. Measure that causal
    # alternative with the same source rather than using a runtime threshold.
    tracemalloc.start()
    try:
        decoded = tuple(source.events)
        decoded_retained = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert end == count and reconstructed == ()
    assert not isinstance(selected, (list, tuple))
    assert selected.source is source.events
    assert len(selected) == count and tuple(selected) == decoded
    # Includes bounded packed coordinate decompression/cache allocations.
    assert peak < 750_000, (count, retained, peak, decoded_retained)
    assert retained < decoded_retained // 4


def test_packed_loops_dispatch_without_materializing_each_cycle() -> None:
    import tracemalloc
    from dataclasses import replace

    from maus.domain.packed import PackedEvents

    count = 20000
    source = replace(
        session(duration=1),
        events=PackedEvents(
            Event(str(index), 0, Grid(0.25, 0.75), Action('move', 'left', ()))
            for index in range(count)
        ),
    )
    clock = Clock()
    control = PlaybackControl(clock=clock)

    class CountingBackend(Backend):
        dispatched = 0

        def dispatch(self, event: Event, screen: ScreenSpec) -> None:
            assert event.id == str(self.dispatched % count) and event.time == 0
            self.dispatched += 1
            if self.dispatched == count * 2:
                control.stop()

        def stop_requested(self) -> bool:
            return False

    backend = CountingBackend(clock)
    tracemalloc.start()
    try:
        result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            source, PlaybackOptions(loop=True), control
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result.status == 'stopped' and result.events_dispatched == count * 2
    assert result.loops_completed == 1
    assert backend.released == pytest.approx([0.001, 0.001])
    assert peak < 750_000
    assert len(source.events) == count and source.events[0].id == '0'


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('start,end', [(10, 20), (15, 20), (25, 29), (35, 40)])
def test_prepared_ranges_preserve_inclusive_order_reconstruction_and_source(
    packed: bool, start: int, end: int
) -> None:
    from dataclasses import replace

    from maus.domain.packed import PackedEvents

    events = (
        Event('left', 0, Grid(0.1, 0.2), Action('click', 'left', ('shift',))),
        Event('right', 0, Grid(0.2, 0.3), Action('click', 'right', ('ctrl',))),
        Event('drag', 10, Grid(0.3, 0.4), Action('drag', 'left', ('ctrl',))),
        Event('right-up', 20, Grid(0.4, 0.5), Action('release', 'right', ())),
        Event('left-up', 20, Grid(0.5, 0.6), Action('release', 'left', ())),
        Event('free', 30, Grid(0.6, 0.7), Action('move', 'left', ())),
    )
    source = replace(
        session(duration=40), events=PackedEvents(events) if packed else events
    )
    original_storage = source.events
    clock = Clock()
    backend = Backend(clock)
    result = PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
        source,
        PlaybackOptions(start_ms=start, end_ms=end),
        PlaybackControl(clock=clock),
    )
    sent = [event for _, event, _ in backend.sent]
    if start in (10, 15):
        previous = events[1] if start == 10 else events[2]
        assert [
            (event.action.button, event.grid, event.action.modifiers)
            for event in sent[:2]
        ] == [
            ('left', previous.grid, previous.action.modifiers),
            ('right', previous.grid, previous.action.modifiers),
        ]
        assert sent[2:] == [event for event in events if start <= event.time <= end]
    else:
        assert sent == []
    assert [timestamp for timestamp, _, _ in backend.sent] == pytest.approx(
        [(event.time - start) / 1000 for event in sent]
    )
    assert result.position_ms == end
    assert backend.released == pytest.approx([(end - start) / 1000])
    assert source.events is original_storage and tuple(source.events) == events


@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('start,end', [(0, 0), (10, 10)])
def test_preparation_validates_invalid_gestures_outside_selected_range(
    packed: bool, start: int, end: int
) -> None:
    from dataclasses import replace

    from maus.domain.packed import PackedEvents

    events = (
        Event('press', 0, Grid(0.1, 0.2), Action('click', 'left', ())),
        Event('invalid', 1, Grid(0.2, 0.3), Action('move', 'left', ())),
        Event('release', 2, Grid(0.3, 0.4), Action('release', 'left', ())),
        Event('free', 10, Grid(0.4, 0.5), Action('move', 'left', ())),
    )
    source = replace(
        session(duration=10), events=PackedEvents(events) if packed else events
    )
    clock = Clock()
    backend = Backend(clock)
    with pytest.raises(ValueError, match='while a mouse button is held'):
        PlaybackEngine(backend, clock=clock, wait=clock.wait).run(
            source,
            PlaybackOptions(start_ms=start, end_ms=end),
            PlaybackControl(clock=clock),
        )
    assert not backend.sent and not backend.polls and not backend.released
