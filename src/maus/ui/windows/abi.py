"""Generated from native/windows/abi.h; edit the header and regenerate."""

import ctypes as c

ABI_HEADER_SHA256 = '060970f9512dcf39219d17f20d47ceed12ac1ce71cf08e0b7816191b3241282a'
MausWakeFn = c.CFUNCTYPE(c.c_int32, c.c_void_p)

MAUS_ABI_V1 = 65536
MAUS_MAX_PACKET_BYTES = 262144
MAUS_MAX_COMMAND_BYTES = 65536
MAUS_MAX_QUEUE_BYTES = 262144
MAUS_MAX_QUEUE_COMMANDS = 256
MAUS_MIN_QUEUE_BYTES = 1024
MAUS_MIN_QUEUE_COMMANDS = 2
MAUS_MAX_EVENT_BATCH = 4096
MAUS_MAX_DIALOG_FIELDS = 256
MAUS_MAX_DIALOG_ITEMS = 512
MAUS_FRAME_MAX_TRAIL = 1024
MAUS_FRAME_MAX_RINGS = 64
MAUS_OK = 0
MAUS_EMPTY = 1
MAUS_E_ARGUMENT = -1
MAUS_E_VERSION = -2
MAUS_E_BUFFER = -3
MAUS_E_THREAD = -4
MAUS_E_STALE = -5
MAUS_E_CAPACITY = -6
MAUS_E_NATIVE = -7
MAUS_E_CALLBACK = -8
MAUS_E_CLOSED = -9
MAUS_E_BUSY = -10
MAUS_E_UNSUPPORTED = -11
MAUS_E_TEXT = -12
MAUS_E_INTERNAL = -13
MAUS_E_CANCELLED = -14
MAUS_CAP_HOST = 1
MAUS_CAP_TIMELINE = 2
MAUS_CAP_OVERLAY = 4
MAUS_CAP_DIALOGS = 8
MAUS_CAP_ACCESSIBILITY = 16
MAUS_CAP_FRAMES = 32
MAUS_CLICK = 1
MAUS_DRAG = 2
MAUS_RELEASE = 3
MAUS_MOVE = 4
MAUS_LEFT = 1
MAUS_RIGHT = 2
MAUS_MIDDLE = 3
MAUS_SHIFT = 1
MAUS_CTRL = 2
MAUS_ALT = 4
MAUS_CMD = 8
MAUS_EVENT_SELECTED = 1
MAUS_EVENT_FOCUSED = 2
MAUS_IDLE = 0
MAUS_RECORDING = 1
MAUS_RECORD_PAUSE_PENDING = 2
MAUS_RECORD_PAUSED = 3
MAUS_PLAYING = 4
MAUS_PLAY_PAUSED = 5
MAUS_STOPPING = 6
MAUS_EXPORTING = 7
MAUS_ERROR = 8
MAUS_RECORD_RESUME_PENDING = 9
MAUS_DIRTY = 1
MAUS_CAN_UNDO = 2
MAUS_CAN_REDO = 4
MAUS_RANGE_SET = 8
MAUS_LOOP = 16
MAUS_OVERLAY_VISIBLE = 32
MAUS_OVERLAY_EDITING = 64
MAUS_GRID_VISIBLE = 128
MAUS_HIGH_CONTRAST = 256
MAUS_PREVIEW_ONLY = 512
MAUS_VIEW_REBUILDING = 1024
MAUS_SOURCE_CONTROL = 1
MAUS_SOURCE_TIMELINE = 2
MAUS_SOURCE_OVERLAY = 3
MAUS_SOURCE_ACCESSIBILITY = 4
MAUS_SOURCE_SYSTEM = 5
MAUS_SELECT_REPLACE = 1
MAUS_SELECT_TOGGLE = 2
MAUS_SELECT_ADD = 3
MAUS_SELECT_BAND = 4
MAUS_SELECT_CLEAR = 5
MAUS_SELECT_REMOVE = 6
MAUS_VALUE_NONE = 0
MAUS_VALUE_U64 = 1
MAUS_VALUE_I64 = 2
MAUS_VALUE_F64 = 3
MAUS_VALUE_BOOL = 4
MAUS_VALUE_TEXT = 5
MAUS_VALUE_TEXT_LIST = 6
MAUS_VALUE_U64_LIST = 7
MAUS_VALUE_TEXT_TOKEN = 8
MAUS_VALUE_TEXT_LIST_TOKEN = 9
MAUS_BLOB_UTF16 = 1
MAUS_BLOB_UTF16_LIST = 2
MAUS_BLOB_SEALED = 1
MAUS_SURFACE_TIMELINE = 1
MAUS_SURFACE_OVERLAY = 2
MAUS_PICK_NO_HIT_SEEK = 1
MAUS_PICK_BEGIN_GESTURE = 2
MAUS_PICK_HIT = 1
MAUS_PICK_SEEK = 2
MAUS_PICK_CANCELLED = 4
MAUS_NAV_CLAMP = 1
MAUS_NAV_LEAVE = 2
MAUS_FOCUS_NODE = 1
MAUS_FOCUS_PROPERTIES = 2
MAUS_FOCUS_NEXT_CONTROL = 3
MAUS_FOCUS_PREVIOUS_CONTROL = 4
MAUS_FOCUS_TIMELINE = 5
MAUS_FOCUS_HOST = 6
MAUS_FOCUS_HAS_INDEX = 1
MAUS_RECEIPT_NONE = 0
MAUS_RECEIPT_REBUILDING = 1
MAUS_RECEIPT_PIXELS_SUBMITTED = 2
MAUS_RECEIPT_EMPTY = 3
MAUS_RECEIPT_OFFSCREEN = 4
MAUS_RECEIPT_FAILED = 5
MAUS_CONTROL_ENABLED = 1
MAUS_CONTROL_VISIBLE = 2
MAUS_CONTROL_CHECKED = 4
MAUS_CONTROL_READONLY = 8
MAUS_FIELD_REQUIRED = 1
MAUS_FIELD_READONLY = 2
MAUS_FIELD_MULTILINE = 4
MAUS_FIELD_HAS_MIN = 8
MAUS_FIELD_HAS_MAX = 16
MAUS_FIELD_HAS_STEP = 32
MAUS_FIELD_CHOICE = 64
MAUS_FIELD_CHANGED = 128
MAUS_DIALOG_FORM = 1
MAUS_DIALOG_OPEN_FILE = 2
MAUS_DIALOG_SAVE_FILE = 3
MAUS_DIALOG_REVIEW = 4
MAUS_DIALOG_MESSAGE = 5
MAUS_DIALOG_CANCEL = 0
MAUS_DIALOG_ACCEPT = 1
MAUS_DIALOG_SAVE = 2
MAUS_DIALOG_DISCARD = 3
MAUS_DIALOG_BUTTON_CANCEL = 1
MAUS_DIALOG_BUTTON_ACCEPT = 2
MAUS_DIALOG_BUTTON_SAVE = 4
MAUS_DIALOG_BUTTON_DISCARD = 8
MAUS_EDIT_TIME = 1
MAUS_EDIT_X = 2
MAUS_EDIT_Y = 4
MAUS_EDIT_ACTION = 8
MAUS_EDIT_BUTTON = 16
MAUS_EDIT_MODIFIERS = 32
MAUS_BATCH_FIRST = 1
MAUS_BATCH_LAST = 2
MAUS_BATCH_APPEND = 4
MAUS_BATCH_ABORT = 8
MAUS_BATCH_TIMELINE = 16
MAUS_BATCH_OVERLAY = 32
MAUS_FRAME_HAS_LAST = 1
MAUS_RGBA8_STRAIGHT = 1
MAUS_RGB8 = 2
MAUS_COMMAND_NEW = 4096
MAUS_COMMAND_OPEN = 4097
MAUS_COMMAND_SAVE = 4098
MAUS_COMMAND_SAVE_AS = 4099
MAUS_COMMAND_CLOSE = 4100
MAUS_COMMAND_RECOVER = 4101
MAUS_COMMAND_REPAIR = 4102
MAUS_COMMAND_MIGRATE = 4103
MAUS_COMMAND_SAVE_VERSION = 4104
MAUS_COMMAND_RECORD_TOGGLE = 4112
MAUS_COMMAND_RECORD_PAUSE = 4113
MAUS_COMMAND_PLAY_PAUSE = 4114
MAUS_COMMAND_STOP = 4115
MAUS_COMMAND_SET_RANGE = 4116
MAUS_COMMAND_CLEAR_RANGE = 4117
MAUS_COMMAND_UNDO = 4128
MAUS_COMMAND_REDO = 4129
MAUS_COMMAND_INSERT = 4130
MAUS_COMMAND_DELETE = 4131
MAUS_COMMAND_SCALE = 4132
MAUS_COMMAND_SPACE = 4133
MAUS_COMMAND_METADATA = 4134
MAUS_COMMAND_MERGE = 4135
MAUS_COMMAND_PROPERTIES = 4136
MAUS_COMMAND_LOAD_PLUGIN = 4144
MAUS_COMMAND_MANAGE_PLUGIN = 4145
MAUS_COMMAND_ANALYZE_PATTERNS = 4146
MAUS_COMMAND_PLUGIN_EXPORT = 4147
MAUS_COMMAND_HELP = 4148
MAUS_COMMAND_SEEK = 4352
MAUS_COMMAND_SPEED = 4353
MAUS_COMMAND_LOOP = 4354
MAUS_COMMAND_DISPLAY = 4355
MAUS_COMMAND_OVERLAY_VISIBLE = 4356
MAUS_COMMAND_OVERLAY_EDITING = 4357
MAUS_COMMAND_OPACITY = 4358
MAUS_COMMAND_GRID = 4359
MAUS_COMMAND_CONTRAST = 4360
MAUS_COMMAND_NODE_SIZE = 4361
MAUS_COMMAND_PATH_WIDTH = 4362
MAUS_COMMAND_EXPORT = 4363
MAUS_COMMAND_NAVIGATE = 4364
MAUS_COMMAND_SELECT = 4608
MAUS_COMMAND_SHIFT = 4609
MAUS_COMMAND_EVENT_EDIT = 4610
MAUS_COMMAND_VIEWPORT = 4611
MAUS_COMMAND_DIALOG_RESULT = 4612
MAUS_COMMAND_GESTURE_CANCEL = 4613
MAUS_COMMAND_NATIVE_ERROR = 4614
MAUS_COMMAND_PICK = 4615
MAUS_COMMAND_GESTURE_BEGIN = 4616
MAUS_COMMAND_DIALOG_CHANGE = 4617
MAUS_UPDATE_STATE = 8192
MAUS_UPDATE_CONTROLS = 8193
MAUS_UPDATE_DISPLAYS = 8194
MAUS_UPDATE_VIEWPORT = 8195
MAUS_UPDATE_EVENTS = 8196
MAUS_UPDATE_CAPTURE = 8197
MAUS_UPDATE_OVERLAY = 8198
MAUS_UPDATE_DIALOG = 8199
MAUS_UPDATE_DIALOG_CLOSE = 8200
MAUS_UPDATE_COMMAND_RESULT = 8201
MAUS_UPDATE_PROPERTY_EVENT = 8202
MAUS_UPDATE_PICK_RESULT = 8203
MAUS_UPDATE_FOCUS = 8204
MAUS_UPDATE_DIALOG_PREVIEW = 8205
MAUS_CONTROL_TITLE = 1
MAUS_CONTROL_STATUS = 2
MAUS_CONTROL_RECORD = 3
MAUS_CONTROL_RECORD_PAUSE = 4
MAUS_CONTROL_PLAY = 5
MAUS_CONTROL_STOP = 6
MAUS_CONTROL_OPEN = 7
MAUS_CONTROL_SAVE = 8
MAUS_CONTROL_DISPLAY = 9
MAUS_CONTROL_POSITION = 10
MAUS_CONTROL_DURATION = 11
MAUS_CONTROL_EVENT_COUNT = 12
MAUS_CONTROL_SPEED = 13
MAUS_CONTROL_LOOP = 14
MAUS_CONTROL_OVERLAY_VISIBLE = 15
MAUS_CONTROL_OVERLAY_EDITING = 16
MAUS_CONTROL_OPACITY = 17
MAUS_CONTROL_GRID = 18
MAUS_CONTROL_CONTRAST = 19
MAUS_CONTROL_NODE_SIZE = 20
MAUS_CONTROL_PATH_WIDTH = 21
MAUS_CONTROL_TIMELINE = 22
MAUS_CONTROL_PROPERTIES = 23
MAUS_CONTROL_APPLY_EVENT = 24
MAUS_CONTROL_DELETE = 25


class MausTextV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('offset_bytes', c.c_uint32),
        ('length_units', c.c_uint32),
    ]


class MausArrayV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('offset_bytes', c.c_uint32),
        ('count', c.c_uint32),
        ('stride_bytes', c.c_uint32),
        ('reserved', c.c_uint32),
    ]


class MausPacketV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('abi_version', c.c_uint32),
        ('struct_bytes', c.c_uint32),
        ('request_id', c.c_uint64),
        ('document_token', c.c_uint64),
        ('view_revision', c.c_uint64),
        ('kind', c.c_uint32),
        ('payload_bytes', c.c_uint32),
    ]


class MausAbiInfoV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('pointer_bits', c.c_uint32),
        ('little_endian', c.c_uint32),
        ('max_packet_bytes', c.c_uint32),
        ('max_command_bytes', c.c_uint32),
        ('max_event_batch', c.c_uint32),
        ('max_queue_bytes', c.c_uint32),
        ('capabilities', c.c_uint64),
    ]


class MausCreateV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('wake', MausWakeFn),
        ('context', c.c_void_p),
        ('instance_token', c.c_uint64),
        ('queue_commands', c.c_uint32),
        ('queue_bytes', c.c_uint32),
        ('title', MausTextV1),
    ]


class MausVisibleEventV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('event_index', c.c_uint64),
        ('time_ms', c.c_uint64),
        ('normalized_x', c.c_double),
        ('normalized_y', c.c_double),
        ('action', c.c_uint32),
        ('button', c.c_uint32),
        ('modifiers', c.c_uint32),
        ('flags', c.c_uint32),
    ]


class MausViewportV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('start_ms', c.c_uint64),
        ('span_ms', c.c_uint64),
        ('snap_ms', c.c_uint64),
        ('physical_width', c.c_uint32),
        ('flags', c.c_uint32),
    ]


class MausStateV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('edit_revision', c.c_uint64),
        ('duration_ms', c.c_uint64),
        ('event_count', c.c_uint64),
        ('selection_count', c.c_uint64),
        ('position_ms', c.c_uint64),
        ('range_start_ms', c.c_uint64),
        ('range_end_ms', c.c_uint64),
        ('transport', c.c_uint32),
        ('flags', c.c_uint32),
        ('speed', c.c_double),
        ('overlay_opacity', c.c_double),
        ('node_size_dip', c.c_double),
        ('path_width_dip', c.c_double),
        ('title', MausTextV1),
        ('status', MausTextV1),
    ]


class MausValueDataV1(c.Union):
    _pack_ = 8
    _fields_ = [
        ('u64', c.c_uint64),
        ('i64', c.c_int64),
        ('f64', c.c_double),
        ('text', MausTextV1),
        ('array', MausArrayV1),
    ]


class MausValueV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('kind', c.c_uint32),
        ('reserved', c.c_uint32),
        ('data', MausValueDataV1),
    ]


class MausControlV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('control_id', c.c_uint32),
        ('flags', c.c_uint32),
        ('label', MausTextV1),
        ('accessible_name', MausTextV1),
        ('value', MausValueV1),
    ]


class MausDisplayV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('display_token', c.c_uint64),
        ('origin_x', c.c_int32),
        ('origin_y', c.c_int32),
        ('physical_width', c.c_uint32),
        ('physical_height', c.c_uint32),
        ('scale', c.c_double),
        ('primary', c.c_uint32),
        ('selected', c.c_uint32),
        ('identifier', MausTextV1),
        ('name', MausTextV1),
    ]


class MausEventBatchV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('edit_revision', c.c_uint64),
        ('batch_sequence', c.c_uint64),
        ('first_source_index', c.c_uint64),
        ('source_event_count', c.c_uint64),
        ('duration_ms', c.c_uint64),
        ('transaction_event_count', c.c_uint64),
        ('chunk_offset', c.c_uint64),
        ('flags', c.c_uint32),
        ('reserved', c.c_uint32),
        ('events', MausArrayV1),
    ]


class MausOverlayV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('origin_x', c.c_int32),
        ('origin_y', c.c_int32),
        ('physical_width', c.c_uint32),
        ('physical_height', c.c_uint32),
        ('display_scale', c.c_double),
        ('opacity', c.c_double),
        ('node_size_dip', c.c_double),
        ('path_width_dip', c.c_double),
        ('position_ms', c.c_uint64),
        ('flags', c.c_uint32),
        ('reserved', c.c_uint32),
    ]


class MausPropertyEventV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('edit_revision', c.c_uint64),
        ('event', MausVisibleEventV1),
        ('original_id', MausTextV1),
    ]


class MausCommandContextV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('edit_revision', c.c_uint64),
        ('gesture_id', c.c_uint64),
        ('source', c.c_uint32),
        ('flags', c.c_uint32),
    ]


class MausValueCommandV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('value', MausValueV1),
    ]


class MausSelectionV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('mode', c.c_uint32),
        ('button_mask', c.c_uint32),
        ('event_index', c.c_uint64),
        ('start_ms', c.c_uint64),
        ('end_ms', c.c_uint64),
    ]


class MausShiftV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('delta_ms', c.c_int64),
        ('snap_ms', c.c_uint64),
    ]


class MausEventEditV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('event_index', c.c_uint64),
        ('changed_fields', c.c_uint64),
        ('time_ms', c.c_uint64),
        ('normalized_x', c.c_double),
        ('normalized_y', c.c_double),
        ('action', c.c_uint32),
        ('button', c.c_uint32),
        ('modifiers', c.c_uint32),
        ('reserved', c.c_uint32),
    ]


class MausViewportCommandV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('viewport', MausViewportV1),
    ]


class MausRectV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('left', c.c_int32),
        ('top', c.c_int32),
        ('right', c.c_int32),
        ('bottom', c.c_int32),
    ]


class MausPickRequestV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('geometry_revision', c.c_uint64),
        ('surface', c.c_uint32),
        ('selection_mode', c.c_uint32),
        ('client_x', c.c_double),
        ('client_y', c.c_double),
        ('tolerance_px', c.c_double),
        ('viewport', MausViewportV1),
        ('client_content_rect', MausRectV1),
        ('flags', c.c_uint32),
        ('reserved', c.c_uint32),
    ]


class MausPickResultV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('gesture_id', c.c_uint64),
        ('geometry_revision', c.c_uint64),
        ('surface', c.c_uint32),
        ('flags', c.c_uint32),
        ('event', MausVisibleEventV1),
        ('seek_time_ms', c.c_uint64),
    ]


class MausNavigateV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('direction', c.c_int32),
        ('boundary', c.c_uint32),
        ('reserved0', c.c_uint32),
        ('reserved1', c.c_uint32),
    ]


class MausFocusV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('event_index', c.c_uint64),
        ('target', c.c_uint32),
        ('flags', c.c_uint32),
        ('accessible_description', MausTextV1),
        ('help', MausTextV1),
    ]


class MausChoiceV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('item_id', c.c_uint64),
        ('label', MausTextV1),
        ('flags', c.c_uint32),
        ('reserved', c.c_uint32),
    ]


class MausDialogFieldV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('field_id', c.c_uint32),
        ('flags', c.c_uint32),
        ('label', MausTextV1),
        ('help', MausTextV1),
        ('value', MausValueV1),
        ('minimum', MausValueV1),
        ('maximum', MausValueV1),
        ('step', MausValueV1),
        ('choices', MausArrayV1),
    ]


class MausDialogV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('dialog_id', c.c_uint64),
        ('input_revision', c.c_uint64),
        ('kind', c.c_uint32),
        ('flags', c.c_uint32),
        ('title', MausTextV1),
        ('explanation', MausTextV1),
        ('fields', MausArrayV1),
        ('buttons', c.c_uint32),
        ('default_result', c.c_uint32),
        ('preferred_width_dip', c.c_uint32),
        ('preferred_height_dip', c.c_uint32),
    ]


class MausDialogReplyV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('context', MausCommandContextV1),
        ('dialog_id', c.c_uint64),
        ('input_revision', c.c_uint64),
        ('result', c.c_uint32),
        ('reserved', c.c_uint32),
        ('fields', MausArrayV1),
    ]


class MausDialogPreviewV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('dialog_id', c.c_uint64),
        ('input_revision', c.c_uint64),
        ('valid', c.c_uint32),
        ('reserved', c.c_uint32),
        ('explanation', MausValueV1),
    ]


class MausCommandResultV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('request_id', c.c_uint64),
        ('result', c.c_int32),
        ('reserved', c.c_uint32),
        ('message', MausTextV1),
    ]


class MausSurfaceReceiptV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('surface', c.c_uint32),
        ('status', c.c_uint32),
        ('document_token', c.c_uint64),
        ('view_revision', c.c_uint64),
        ('batch_sequence', c.c_uint64),
        ('submitted_source_count', c.c_uint64),
        ('paint_count', c.c_uint64),
        ('submission_qpc', c.c_uint64),
        ('damage', MausRectV1),
    ]


class MausDiagnosticsV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('instance_token', c.c_uint64),
        ('owner_thread_id', c.c_uint64),
        ('process_id', c.c_uint64),
        ('host_hwnd', c.c_uint64),
        ('overlay_hwnd', c.c_uint64),
        ('hit_hwnd', c.c_uint64),
        ('document_token', c.c_uint64),
        ('view_revision', c.c_uint64),
        ('submitted_batch_sequence', c.c_uint64),
        ('submitted_source_count', c.c_uint64),
        ('paint_count', c.c_uint64),
        ('last_submission_qpc', c.c_uint64),
        ('qpc_frequency', c.c_uint64),
        ('owned_raster_bytes', c.c_uint64),
        ('owned_cache_bytes', c.c_uint64),
        ('queued_commands', c.c_uint32),
        ('queued_bytes', c.c_uint32),
        ('capture_owned', c.c_uint32),
        ('windows_visible', c.c_uint32),
        ('last_submitted_damage', MausRectV1),
        ('timeline_receipt', MausSurfaceReceiptV1),
        ('overlay_receipt', MausSurfaceReceiptV1),
        ('owned_blob_bytes', c.c_uint64),
        ('sticky_failure', c.c_int32),
        ('wake_armed', c.c_uint32),
    ]


class MausBlobInfoV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('token', c.c_uint64),
        ('owner_id', c.c_uint64),
        ('owner_revision', c.c_uint64),
        ('total_bytes', c.c_uint64),
        ('kind', c.c_uint32),
        ('flags', c.c_uint32),
    ]


class MausFrameOptionsV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('width', c.c_uint32),
        ('height', c.c_uint32),
        ('pixel_format', c.c_uint32),
        ('reserved', c.c_uint32),
        ('max_owned_raster_bytes', c.c_uint64),
    ]


class MausFrameSceneV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('timestamp_ms', c.c_uint64),
        ('caption', MausTextV1),
        ('footer', MausTextV1),
        ('trail', MausArrayV1),
        ('rings', MausArrayV1),
        ('last_event', MausVisibleEventV1),
        ('flags', c.c_uint32),
        ('held_button_mask', c.c_uint32),
    ]


class MausFrameInfoV1(c.Structure):
    _pack_ = 8
    _fields_ = [
        ('struct_bytes', c.c_uint32),
        ('abi_version', c.c_uint32),
        ('width', c.c_uint32),
        ('height', c.c_uint32),
        ('stride_bytes', c.c_uint32),
        ('pixel_format', c.c_uint32),
        ('required_bytes', c.c_uint64),
        ('timestamp_ms', c.c_uint64),
        ('owned_raster_bytes', c.c_uint64),
    ]


STRUCTURES = (
    MausTextV1,
    MausArrayV1,
    MausPacketV1,
    MausAbiInfoV1,
    MausCreateV1,
    MausVisibleEventV1,
    MausViewportV1,
    MausStateV1,
    MausValueDataV1,
    MausValueV1,
    MausControlV1,
    MausDisplayV1,
    MausEventBatchV1,
    MausOverlayV1,
    MausPropertyEventV1,
    MausCommandContextV1,
    MausValueCommandV1,
    MausSelectionV1,
    MausShiftV1,
    MausEventEditV1,
    MausViewportCommandV1,
    MausRectV1,
    MausPickRequestV1,
    MausPickResultV1,
    MausNavigateV1,
    MausFocusV1,
    MausChoiceV1,
    MausDialogFieldV1,
    MausDialogV1,
    MausDialogReplyV1,
    MausDialogPreviewV1,
    MausCommandResultV1,
    MausSurfaceReceiptV1,
    MausDiagnosticsV1,
    MausBlobInfoV1,
    MausFrameOptionsV1,
    MausFrameSceneV1,
    MausFrameInfoV1,
)
