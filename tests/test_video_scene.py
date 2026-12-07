"""Shared reference-canvas scenes retain source transitions and exact positions."""

from threading import Event as StopEvent

import pytest

from maus.application.video import VideoCancelled
from maus.application.video_scene import VideoSceneBuilder
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata


def test_scene_keeps_cross_button_state_and_short_press_rings() -> None:
    events = (
        Event(
            'first',
            1,
            Grid(0.12345678901234567, 0.9),
            Action('click', 'left', ('ctrl',)),
        ),
        Event('second', 2, Grid(0.2, 0.8), Action('click', 'right', ())),
        Event('third', 3, Grid(0.3, 0.7), Action('release', 'left', ('shift',))),
    )
    session = MausDataMap(
        Header('1.0', '2026-09-14', 1400, (1920, 1080)), events, Metadata((), '', '')
    )
    builder = VideoSceneBuilder(session)
    initial = builder.advance(0)
    assert initial.last is None and not initial.trail and not initial.rings
    scene = builder.advance(3)
    assert scene.last is events[-1]
    assert scene.held == frozenset({'right'})
    assert scene.trail == scene.rings == events
    assert scene.trail[0].grid.x.hex() == events[0].grid.x.hex()
    assert scene.caption == 'StrawberryMaus · mouse activity · reference canvas'
    assert scene.footer == '0.003s · right · shift'
    assert builder.advance(353).rings == (events[-1],)
    assert not builder.advance(354).rings
    final = builder.advance(1400)
    assert final.last is events[-1] and final.held == frozenset({'right'})
    assert not final.trail and not final.rings
    assert scene.trail == events  # prior snapshots must not mutate
    with pytest.raises(ValueError, match='nondecreasing'):
        builder.advance(0)
    assert session.events == events


def test_scene_consumes_all_events_but_bounds_render_samples() -> None:
    events = tuple(
        Event(
            str(i),
            i // 10,
            Grid(0.5, 0.5),
            Action('click' if i % 2 == 0 else 'release', 'left', ()),
        )
        for i in range(2048)
    )
    session = MausDataMap(
        Header('1.0', '2026-09-14', 300, (100, 100)), events, Metadata((), '', '')
    )
    scene = VideoSceneBuilder(session).advance(300)
    assert scene.last is events[-1]
    assert not scene.held
    assert scene.trail == events[-1024:]
    assert scene.rings == events[-64:]
    assert len(session.events) == 2048


def test_scene_cancel_before_advance_preserves_cursor() -> None:
    event = Event('event', 0, Grid(0.1, 0.2), Action('move', 'left', ()))
    session = MausDataMap(
        Header('1.0', '2026-09-14', 10, (100, 100)), (event,), Metadata((), '', '')
    )
    builder = VideoSceneBuilder(session)
    stop = StopEvent()
    stop.set()
    with pytest.raises(VideoCancelled):
        builder.advance(10, stop=stop)
    stop.clear()
    assert builder.advance(0, stop=stop).last is event
