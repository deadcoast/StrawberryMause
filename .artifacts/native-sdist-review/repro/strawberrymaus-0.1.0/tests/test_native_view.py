"""Native commands resolve against the complete exact Python document."""

from dataclasses import replace

import pytest

from maus.application.controller import empty_session
from maus.domain.session import Action, Event, Grid
from maus.ui.windows import abi
from maus.ui.windows.view import DocumentView


def test_dense_timeline_pick_uses_last_source_event_beyond_render_sample() -> None:
    session = empty_session()
    events = tuple(
        Event(f'id-{i}', 100, Grid(0.2, 0.3), Action('move', 'left', ()))
        for i in range(1000)
    )
    session = replace(
        session, header=replace(session.header, duration=2000), events=events
    )
    view = DocumentView(session, 1)
    request = abi.MausPickRequestV1(
        surface=abi.MAUS_SURFACE_TIMELINE,
        client_x=100,
        client_y=30,
        tolerance_px=10,
        viewport=abi.MausViewportV1(0, 1000, 10, 1000, 0),
        client_content_rect=abi.MausRectV1(0, 0, 1000, 180),
    )
    assert view.pick(request, position=100) == 999


def test_large_timeline_time_does_not_round_away_one_millisecond() -> None:
    timestamp = 2**53 - 100
    session = empty_session()
    event = Event('precise', timestamp + 1, Grid(0.2, 0.3), Action('move', 'left', ()))
    session = replace(
        session,
        header=replace(session.header, duration=timestamp + 10),
        events=(event,),
    )
    view = DocumentView(session, 8)
    request = abi.MausPickRequestV1(
        surface=abi.MAUS_SURFACE_TIMELINE,
        client_x=100,
        client_y=30,
        tolerance_px=1,
        viewport=abi.MausViewportV1(timestamp, 10, 0, 1000, 0),
        client_content_rect=abi.MausRectV1(0, 0, 1000, 180),
    )
    assert view.pick(request, position=timestamp) == 0
    assert view.seek_time(request) == timestamp + 1


def test_revision_rejects_stale_document_and_readonly_preview() -> None:
    session = empty_session()
    view = DocumentView(session, 1)
    identity = view.identity
    view.require(*identity)
    view.set_document(session, 2)
    with pytest.raises(ValueError, match='stale'):
        view.require(*identity)
    document_identity = view.identity
    preview = replace(
        session, metadata=replace(session.metadata, description='preview')
    )
    view.show_preview(preview)
    with pytest.raises(ValueError, match='preview'):
        view.require(*view.identity)
    view.restore()
    with pytest.raises(ValueError, match='stale'):
        view.require(*document_identity)
    assert view.session is session


def test_gesture_targets_remain_frozen_after_selection_changes() -> None:
    session = empty_session()
    session = replace(
        session,
        events=(
            Event('first', 0, Grid(0.2, 0.3), Action('move', 'left', ())),
            Event('second', 0, Grid(0.8, 0.7), Action('move', 'right', ())),
        ),
    )
    view = DocumentView(session, 4)
    selected = {'first'}
    view.begin_gesture(44, selected)
    selected.clear()
    selected.add('second')
    assert view.take_gesture(44) == frozenset({'first'})
    with pytest.raises(ValueError, match='gesture'):
        view.take_gesture(44)
    view.begin_gesture(45, selected)
    view.set_document(session, 5)
    with pytest.raises(ValueError, match='gesture'):
        view.take_gesture(45)


def test_overlay_pick_includes_selected_event_outside_position_window() -> None:
    session = empty_session()
    event = Event('selected', 0, Grid(1, 1), Action('release', 'right', ()))
    session = replace(
        session,
        header=replace(session.header, duration=5000),
        events=(
            event,
            Event('predecessor', 3000, Grid(0, 0), Action('move', 'left', ())),
        ),
    )
    view = DocumentView(session, 1)
    request = abi.MausPickRequestV1(
        surface=abi.MAUS_SURFACE_OVERLAY,
        client_x=2559,
        client_y=1439,
        tolerance_px=8,
        client_content_rect=abi.MausRectV1(0, 0, 2560, 1440),
    )
    assert view.pick(request, position=5000) is None
    assert view.pick(request, position=5000, selection={'selected'}) == 0
    request.client_x = request.client_y = 0
    assert view.pick(request, position=5000) == 1


@pytest.mark.parametrize(
    'coordinate,drawn,width',
    [(0.251, 100, 400), (201 / 1024, 100, 512), (203 / 1024, 102, 512)],
)
def test_overlay_pick_matches_rounded_physical_marker(
    coordinate: float,
    drawn: int,
    width: int,
) -> None:
    session = empty_session()
    session = replace(
        session,
        events=(
            Event('fractional', 0, Grid(coordinate, 0.5), Action('move', 'left', ())),
        ),
    )
    view = DocumentView(session, 1)
    request = abi.MausPickRequestV1(
        surface=abi.MAUS_SURFACE_OVERLAY,
        client_x=drawn + 12.2,
        client_y=width / 2,
        tolerance_px=12,
        client_content_rect=abi.MausRectV1(0, 0, width, width),
    )
    assert view.pick(request, position=0) is None
    request.client_x = drawn + 12
    assert view.pick(request, position=0) == 0
