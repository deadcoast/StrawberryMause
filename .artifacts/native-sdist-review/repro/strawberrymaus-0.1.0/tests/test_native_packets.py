"""Foreign packet bounds and identity cannot corrupt the Python document."""

import ctypes as c
from dataclasses import replace
from typing import cast

import pytest

from maus.application.video_scene import VideoScene
from maus.domain.session import Action, Event, Grid
from maus.ui.windows import abi
from maus.ui.windows.packets import (
    Payload,
    Reader,
    decode_packet,
    encode_packet,
    frame_scene,
)


def test_unicode_lists_and_large_exact_integers_roundtrip() -> None:
    payload = Payload(abi.MausControlV1(control_id=abi.MAUS_CONTROL_TITLE))
    payload.fixed.label = payload.text('Strawberry · \U0001f353')
    tags = ['  exact  ', '', 'same', 'same', 'comma,tag', 'nul\x00unit', '\ud800']
    payload.fixed.value = payload.value(tags)
    encoded = encode_packet(
        abi.MAUS_UPDATE_CONTROLS,
        payload.finish(),
        document=2**63,
        revision=2**53 + 1,
        request=44,
    )
    packet, reader = decode_packet(encoded, limit=abi.MAUS_MAX_PACKET_BYTES)
    assert packet.document_token == 2**63 and packet.view_revision == 2**53 + 1
    control = reader.record(abi.MausControlV1)
    assert reader.text(control.label) == 'Strawberry · \U0001f353'
    assert reader.value(control.value) == tags


@pytest.mark.parametrize(
    'field,value',
    [
        ('document', -1),
        ('document', 2**64),
        ('revision', True),
        ('request', 1.5),
    ],
)
def test_packet_never_truncates_identifiers(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        encode_packet(abi.MAUS_COMMAND_STOP, b'', **{field: cast(int, value)})


@pytest.mark.parametrize('mutation', ['length', 'version', 'header', 'trailing'])
def test_malformed_native_packet_is_rejected(mutation: str) -> None:
    encoded = encode_packet(abi.MAUS_COMMAND_STOP, bytes(abi.MausCommandContextV1()))
    packet = abi.MausPacketV1.from_buffer_copy(encoded)
    tail = encoded[c.sizeof(packet) :]
    if mutation == 'length':
        packet.payload_bytes = 0xFFFFFFFF
    elif mutation == 'version':
        packet.abi_version += 1
    elif mutation == 'header':
        packet.struct_bytes -= 1
    else:
        tail += b'\x00'
    with pytest.raises(ValueError):
        decode_packet(bytes(packet) + tail)


def test_native_spans_require_alignment_exact_stride_and_bounds() -> None:
    reader = Reader(bytes(80))
    with pytest.raises(ValueError):
        reader.text(abi.MausTextV1(79, 1))
    with pytest.raises(ValueError):
        reader.text(abi.MausTextV1(0, 0xFFFFFFFF))
    with pytest.raises(ValueError):
        reader.array(abi.MausArrayV1(1, 1, 48, 0), abi.MausVisibleEventV1)
    with pytest.raises(ValueError):
        reader.array(abi.MausArrayV1(0, 1, 47, 0), abi.MausVisibleEventV1)
    with pytest.raises(ValueError):
        reader.array(abi.MausArrayV1(0, 2, 48, 0), abi.MausVisibleEventV1)


def test_frame_scene_keeps_exact_values_and_valid_spans() -> None:
    event = Event(
        'exact',
        123,
        Grid(0.12345678901234567, 1.0),
        Action('click', 'right', ('ctrl', 'shift')),
    )
    scene = VideoScene(
        123,
        (event,),
        (event,),
        event,
        frozenset({'right'}),
        'Reference canvas',
        '0.123s · right',
    )
    reader = Reader(frame_scene(scene))
    fixed = reader.record(abi.MausFrameSceneV1)
    assert fixed.timestamp_ms == 123 and fixed.held_button_mask == 2
    assert reader.text(fixed.footer) == scene.footer
    trail = reader.array(fixed.trail, abi.MausVisibleEventV1)
    assert trail[0].normalized_x.hex() == event.grid.x.hex()
    assert trail[0].modifiers == abi.MAUS_CTRL | abi.MAUS_SHIFT
    assert fixed.flags == abi.MAUS_FRAME_HAS_LAST
    with pytest.raises(ValueError):
        frame_scene(replace(scene, trail=(event,) * 1025))
