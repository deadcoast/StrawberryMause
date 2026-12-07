"""Independent ctypes POD layout report; does not load the native DLL."""

from __future__ import annotations

import argparse
import ctypes as c
import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def layouts() -> dict[str, Any]:
    u32, u64, i32, i64, f64 = c.c_uint32, c.c_uint64, c.c_int32, c.c_int64, c.c_double
    wake = c.CFUNCTYPE(i32, c.c_void_p)
    records: dict[str, type] = {}

    def record(
        name: str, fields: Sequence[tuple[str, object]], *, union: bool = False
    ) -> type:
        cls = type(
            name,
            (c.Union if union else c.Structure,),
            {
                '_pack_': 8,
                '_fields_': fields,
            },
        )
        records[name] = cls
        return cls

    text = record('MausTextV1', [('offset_bytes', u32), ('length_units', u32)])
    array = record(
        'MausArrayV1',
        [(key, u32) for key in ('offset_bytes', 'count', 'stride_bytes', 'reserved')],
    )
    record(
        'MausPacketV1',
        [('abi_version', u32), ('struct_bytes', u32)]
        + [(key, u64) for key in ('request_id', 'document_token', 'view_revision')]
        + [('kind', u32), ('payload_bytes', u32)],
    )
    record(
        'MausAbiInfoV1',
        [
            (key, u32)
            for key in (
                'struct_bytes',
                'abi_version',
                'pointer_bits',
                'little_endian',
                'max_packet_bytes',
                'max_command_bytes',
                'max_event_batch',
                'max_queue_bytes',
            )
        ]
        + [('capabilities', u64)],
    )
    record(
        'MausCreateV1',
        [
            ('struct_bytes', u32),
            ('abi_version', u32),
            ('wake', wake),
            ('context', c.c_void_p),
            ('instance_token', u64),
            ('queue_commands', u32),
            ('queue_bytes', u32),
            ('title', text),
        ],
    )
    event = record(
        'MausVisibleEventV1',
        [
            ('event_index', u64),
            ('time_ms', u64),
            ('normalized_x', f64),
            ('normalized_y', f64),
        ]
        + [(key, u32) for key in ('action', 'button', 'modifiers', 'flags')],
    )
    viewport = record(
        'MausViewportV1',
        [(key, u64) for key in ('start_ms', 'span_ms', 'snap_ms')]
        + [('physical_width', u32), ('flags', u32)],
    )
    record(
        'MausStateV1',
        [
            (key, u64)
            for key in (
                'edit_revision',
                'duration_ms',
                'event_count',
                'selection_count',
                'position_ms',
                'range_start_ms',
                'range_end_ms',
            )
        ]
        + [('transport', u32), ('flags', u32)]
        + [
            (key, f64)
            for key in ('speed', 'overlay_opacity', 'node_size_dip', 'path_width_dip')
        ]
        + [('title', text), ('status', text)],
    )
    value_data = record(
        'MausValueDataV1',
        [('u64', u64), ('i64', i64), ('f64', f64), ('text', text), ('array', array)],
        union=True,
    )
    value = record(
        'MausValueV1', [('kind', u32), ('reserved', u32), ('data', value_data)]
    )
    record(
        'MausControlV1',
        [
            ('control_id', u32),
            ('flags', u32),
            ('label', text),
            ('accessible_name', text),
            ('value', value),
        ],
    )
    record(
        'MausDisplayV1',
        [
            ('display_token', u64),
            ('origin_x', i32),
            ('origin_y', i32),
            ('physical_width', u32),
            ('physical_height', u32),
            ('scale', f64),
            ('primary', u32),
            ('selected', u32),
            ('identifier', text),
            ('name', text),
        ],
    )
    record(
        'MausEventBatchV1',
        [
            (key, u64)
            for key in (
                'edit_revision',
                'batch_sequence',
                'first_source_index',
                'source_event_count',
                'duration_ms',
                'transaction_event_count',
                'chunk_offset',
            )
        ]
        + [('flags', u32), ('reserved', u32), ('events', array)],
    )
    record(
        'MausOverlayV1',
        [
            ('origin_x', i32),
            ('origin_y', i32),
            ('physical_width', u32),
            ('physical_height', u32),
        ]
        + [
            (key, f64)
            for key in ('display_scale', 'opacity', 'node_size_dip', 'path_width_dip')
        ]
        + [('position_ms', u64), ('flags', u32), ('reserved', u32)],
    )
    record(
        'MausPropertyEventV1',
        [('edit_revision', u64), ('event', event), ('original_id', text)],
    )
    context = record(
        'MausCommandContextV1',
        [('edit_revision', u64), ('gesture_id', u64), ('source', u32), ('flags', u32)],
    )
    record('MausValueCommandV1', [('context', context), ('value', value)])
    record(
        'MausSelectionV1',
        [
            ('context', context),
            ('mode', u32),
            ('button_mask', u32),
            ('event_index', u64),
            ('start_ms', u64),
            ('end_ms', u64),
        ],
    )
    record('MausShiftV1', [('context', context), ('delta_ms', i64), ('snap_ms', u64)])
    record(
        'MausEventEditV1',
        [
            ('context', context),
            ('event_index', u64),
            ('changed_fields', u64),
            ('time_ms', u64),
            ('normalized_x', f64),
            ('normalized_y', f64),
            ('action', u32),
            ('button', u32),
            ('modifiers', u32),
            ('reserved', u32),
        ],
    )
    record('MausViewportCommandV1', [('context', context), ('viewport', viewport)])
    record(
        'MausChoiceV1',
        [('item_id', u64), ('label', text), ('flags', u32), ('reserved', u32)],
    )
    record(
        'MausDialogFieldV1',
        [('field_id', u32), ('flags', u32), ('label', text), ('help', text)]
        + [(key, value) for key in ('value', 'minimum', 'maximum', 'step')]
        + [('choices', array)],
    )
    record(
        'MausDialogV1',
        [
            ('dialog_id', u64),
            ('input_revision', u64),
            ('kind', u32),
            ('flags', u32),
            ('title', text),
            ('explanation', text),
            ('fields', array),
            ('buttons', u32),
            ('default_result', u32),
            ('preferred_width_dip', u32),
            ('preferred_height_dip', u32),
        ],
    )
    record(
        'MausDialogReplyV1',
        [
            ('context', context),
            ('dialog_id', u64),
            ('input_revision', u64),
            ('result', u32),
            ('reserved', u32),
            ('fields', array),
        ],
    )
    record(
        'MausCommandResultV1',
        [('request_id', u64), ('result', i32), ('reserved', u32), ('message', text)],
    )
    rect = record(
        'MausRectV1', [(key, i32) for key in ('left', 'top', 'right', 'bottom')]
    )
    record(
        'MausPickRequestV1',
        [
            ('context', context),
            ('geometry_revision', u64),
            ('surface', u32),
            ('selection_mode', u32),
            ('client_x', f64),
            ('client_y', f64),
            ('tolerance_px', f64),
            ('viewport', viewport),
            ('client_content_rect', rect),
            ('flags', u32),
            ('reserved', u32),
        ],
    )
    record(
        'MausPickResultV1',
        [
            ('gesture_id', u64),
            ('geometry_revision', u64),
            ('surface', u32),
            ('flags', u32),
            ('event', event),
            ('seek_time_ms', u64),
        ],
    )
    record(
        'MausNavigateV1',
        [
            ('context', context),
            ('direction', i32),
            ('boundary', u32),
            ('reserved0', u32),
            ('reserved1', u32),
        ],
    )
    record(
        'MausFocusV1',
        [
            ('event_index', u64),
            ('target', u32),
            ('flags', u32),
            ('accessible_description', text),
            ('help', text),
        ],
    )
    record(
        'MausDialogPreviewV1',
        [
            ('dialog_id', u64),
            ('input_revision', u64),
            ('valid', u32),
            ('reserved', u32),
            ('explanation', value),
        ],
    )
    receipt = record(
        'MausSurfaceReceiptV1',
        [('surface', u32), ('status', u32)]
        + [
            (key, u64)
            for key in (
                'document_token',
                'view_revision',
                'batch_sequence',
                'submitted_source_count',
                'paint_count',
                'submission_qpc',
            )
        ]
        + [('damage', rect)],
    )
    record(
        'MausBlobInfoV1',
        [('struct_bytes', u32), ('abi_version', u32)]
        + [(key, u64) for key in ('token', 'owner_id', 'owner_revision', 'total_bytes')]
        + [('kind', u32), ('flags', u32)],
    )
    record(
        'MausDiagnosticsV1',
        [('struct_bytes', u32), ('abi_version', u32)]
        + [
            (key, u64)
            for key in (
                'instance_token',
                'owner_thread_id',
                'process_id',
                'host_hwnd',
                'overlay_hwnd',
                'hit_hwnd',
                'document_token',
                'view_revision',
                'submitted_batch_sequence',
                'submitted_source_count',
                'paint_count',
                'last_submission_qpc',
                'qpc_frequency',
                'owned_raster_bytes',
                'owned_cache_bytes',
            )
        ]
        + [
            (key, u32)
            for key in (
                'queued_commands',
                'queued_bytes',
                'capture_owned',
                'windows_visible',
            )
        ]
        + [
            ('last_submitted_damage', rect),
            ('timeline_receipt', receipt),
            ('overlay_receipt', receipt),
            ('owned_blob_bytes', u64),
            ('sticky_failure', i32),
            ('wake_armed', u32),
        ],
    )
    record(
        'MausFrameOptionsV1',
        [
            (key, u32)
            for key in (
                'struct_bytes',
                'abi_version',
                'width',
                'height',
                'pixel_format',
                'reserved',
            )
        ]
        + [('max_owned_raster_bytes', u64)],
    )
    record(
        'MausFrameSceneV1',
        [
            ('struct_bytes', u32),
            ('abi_version', u32),
            ('timestamp_ms', u64),
            ('caption', text),
            ('footer', text),
            ('trail', array),
            ('rings', array),
            ('last_event', event),
            ('flags', u32),
            ('held_button_mask', u32),
        ],
    )
    record(
        'MausFrameInfoV1',
        [
            (key, u32)
            for key in (
                'struct_bytes',
                'abi_version',
                'width',
                'height',
                'stride_bytes',
                'pixel_format',
            )
        ]
        + [
            (key, u64)
            for key in ('required_bytes', 'timestamp_ms', 'owned_raster_bytes')
        ],
    )
    result = {}
    for name, cls in records.items():
        result[name] = {
            'size': c.sizeof(cls),
            'alignment': c.alignment(cls),
            'fields': {
                key: {'offset': getattr(cls, key).offset, 'size': c.sizeof(kind)}
                for key, kind in cls._fields_
            },
        }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--output', type=Path, default=Path('.PACER/evidence/windows-abi-layout.json')
    )
    parser.add_argument('--assertions', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    result = {
        'pointer_bytes': c.sizeof(c.c_void_p),
        'abi_version': 0x10000,
        'layouts': layouts(),
    }
    hashes = {}
    for path in (
        Path(__file__).resolve(),
        Path(__file__).with_suffix('.cpp'),
        root / 'src/maus/native/windows/abi.h',
    ):
        with path.open('rb') as stream:
            hashes[path.relative_to(root).as_posix()] = hashlib.file_digest(
                stream, 'sha256'
            ).hexdigest()
    result['source_sha256'] = hashes
    if args.assertions:
        lines = ['/* Independent ctypes expectations, verified by C and C++. */']
        for name, layout in result['layouts'].items():
            lines.append(
                f'MAUS_ASSERT(sizeof({name}) == {layout["size"]}, '
                f'"ctypes size {name}");'
            )
            lines.append(
                f'MAUS_ASSERT(MAUS_ALIGNOF({name}) == '
                f'{layout["alignment"]}, "ctypes alignment {name}");'
            )
            for field, info in layout['fields'].items():
                lines.append(
                    f'MAUS_ASSERT(offsetof({name}, {field}) == '
                    f'{info["offset"]}, "ctypes offset {name}.{field}");'
                )
        args.assertions.parent.mkdir(parents=True, exist_ok=True)
        args.assertions.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(
        json.dumps({name: value['size'] for name, value in result['layouts'].items()})
    )
    return 0 if result['pointer_bytes'] == 8 else 1


if __name__ == '__main__':
    raise SystemExit(main())
