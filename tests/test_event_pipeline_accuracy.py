from __future__ import annotations

import pytest

from maus.python.core.event_pipeline import EventPipeline, RawMouseEvent
from maus.python.core.mathematic_grid import ScreenSpec


def test_pipeline_grid_and_time_mapping() -> None:
    # File-Format specifies 0..1. The former center=50 test codified a bug.
    pipe = EventPipeline(ScreenSpec(1920, 1080), time_scale=2, clock=lambda: 1.0)
    pipe.process(RawMouseEvent(960, 540, 'left', 'click', ('cmd', 'shift'), 1200))
    session = pipe.snapshot()
    event = session.events[0]
    assert event.grid.x == 0.5 and event.grid.y == 0.5
    assert event.time == 100
    assert session.header.duration == 100
    assert event.action.modifiers == ('cmd', 'shift')


def test_pipeline_preserves_precision_origin_and_snapshot_isolation() -> None:
    pipe = EventPipeline(ScreenSpec(1920, 1080, -1920), clock=lambda: 1.0)
    pipe.process(RawMouseEvent(-1919.5, 0.5, 'left', 'move', (), 1001))
    snapshot = pipe.snapshot()
    pipe.process(RawMouseEvent(-960, 540, 'left', 'click', (), 1002))
    assert snapshot.events[0].grid.x == 0.5 / 1920
    assert snapshot.events[0].grid.y == 0.5 / 1080
    assert snapshot.header.origin == (-1920, 0)
    assert len(snapshot.events) == 1


@pytest.mark.parametrize('x,y', [(1920, 1080), (-10, -5), (2000, 1200)])
def test_pipeline_rejects_outside_selected_display(x: int, y: int) -> None:
    pipe = EventPipeline(ScreenSpec(1920, 1080), clock=lambda: 1.0)
    with pytest.raises(ValueError, match='outside'):
        pipe.process(RawMouseEvent(x, y, 'left', 'move', (), 1000))
    assert not pipe.events


def test_pipeline_orders_events_stably_and_scales_duration() -> None:
    pipe = EventPipeline(
        ScreenSpec(100, 100), time_scale=0.5, clock=lambda: 2.0, start_ms=1000
    )
    for stamp, button in [(1200, 'left'), (1100, 'middle'), (1200, 'right')]:
        pipe.process(RawMouseEvent(50, 50, button, 'click', (), stamp))
    snapshot = pipe.snapshot()
    assert [e.time for e in snapshot.events] == [200, 400, 400]
    assert [e.action.button for e in snapshot.events] == ['middle', 'left', 'right']
    assert snapshot.header.duration == 2000


def test_pipeline_rejects_events_before_capture_start() -> None:
    pipe = EventPipeline(ScreenSpec(100, 100), clock=lambda: 1.0)
    with pytest.raises(ValueError):
        pipe.process(RawMouseEvent(50, 50, 'left', 'move', (), 999))
