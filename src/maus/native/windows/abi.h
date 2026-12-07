#ifndef MAUS_WINDOWS_ABI_H
#define MAUS_WINDOWS_ABI_H

/* PAC-015: authoritative Windows frontend interface, version 1.0.
 * Declarations only. No native frontend capability is implemented by this file.
 *
 * PLATFORM/LAYOUT: Windows x64, little-endian, IEEE754 binary64, pack(8).
 * uint64_t: times in integer milliseconds, indices/counts/revisions; int64_t:
 * signed time shifts; double: exact normalized coordinates and scalar options.
 * Values outside the ABI range must be rejected, never rounded/truncated; Python
 * retains the original session. Enum-valued fields are explicitly uint32_t.
 *
 * AUTHORITIES: Python owns complete events, original generic/UUID string IDs,
 * selection, history, validation, services and domain transformations. Native
 * code owns HWND/GDI/UIA resources and bounded presentation state only. A view
 * index is resolved by Python against packet.document_token/view_revision and
 * command.context.edit_revision. Stale commands fail without mutation. A
 * playback preview has its own view revision and cannot edit the document.
 *
 * PACKETS: struct_bytes is sizeof(MausPacketV1), payload_bytes excludes header.
 * The payload starts with the kind's fixed POD, followed by any span data. All
 * span offsets are byte offsets from the start of that payload, NOT pointers.
 * Text lengths are UTF16 code units, excluding an optional terminator. Embedded
 * NUL/surrogate units are not silently truncated or normalized: a control that
 * cannot represent text must report MAUS_E_TEXT while leaving the model intact.
 * Arrays have exact element strides and reserved=0. Validate offset, alignment,
 * multiplication and addition before dereferencing. Zero count permits offset=0.
 * All input data is borrowed for the call; native code copies anything retained.
 * Caller buffers are caller-owned; no allocator crosses this ABI.
 *
 * THREADS: ui_create/apply/next_command/destroy and native callbacks belong to
 * one QCoreApplication owner thread. Do not start a competing GetMessage loop.
 * UIA/RPC/worker threads use native queues; they never call Python directly.
 * wake(context) only requests a queued Qt drain and returns MAUS_OK. The Python
 * wrapper catches BaseException, records failure and requests service stop;
 * exceptions must never cross ctypes. No domain work inside WM_PAINT/hook/UIA.
 * C++ catches exceptions in every exported function and window procedure.
 *
 * QUEUES: bounded by both item and byte limits; overflow returns MAUS_E_CAPACITY
 * and retains prior queued commands. No edits, input transitions or recorded
 * events may be silently dropped. Only obsolete viewport/readout requests may
 * be explicitly superseded. next_command reports required bytes and leaves the
 * item queued on MAUS_E_BUFFER. A wake remains armed until the queue is drained.
 * One command slot AND sizeof(Packet)+sizeof(CommandContext) bytes are reserved
 * for idempotent STOP; it drains before ordinary
 * commands and cannot be blocked by a saturated edit queue. Duplicate pending
 * STOP requests may be coalesced. Reserve is inside the declared queue limit.
 * Queued callbacks never retain Python-owned pointers.
 * Queue creation minimum:2 slots and1024 bytes. Overflow from WndProc/UIA sets
 * a retrievable sticky error and posts a reserved owner wake independent of the
 * ordinary queue; no error is enqueued into an already full queue. Non-OK wake
 * retains commands, disables mutation and schedules safe-stop handling. Clear
 * armed-wake under the same lock as drain-empty; any later enqueue rearms it.
 * No wake before create successfully returns, during teardown, or after destroy.
 *
 * LIFETIME: caller retains callback/context until ui_destroy succeeds. Close is
 * a command; Python resolves unsaved data and stops/joins services first. Native
 * destruction cancels gestures, releases ONLY its owned mouse capture, stops
 * timers, invalidates UIA objects, destroys windows, restores selected objects,
 * and releases DC/DIB/font resources. Successful destroy sets *handle=NULL;
 * destroy(NULL handle value) is idempotent. Wrong-thread destruction fails and
 * preserves the handle. No callback after successful destruction. UI never
 * injects input; playback remains exclusively in the existing native backend.
 *
 * FRAME RENDERERS: separate worker-owned handles, no HWND, Python callbacks or
 * QtGui. Create/render/copy/destroy on the same worker; separate handles may run
 * concurrently. Scene data is already bounded by the Python frame renderer:
 * at most1024 trail events and64 click/release rings, exact last event and held
 * button mask. Python owns forward event iteration, timing and caption text;
 * native GDI+ draws that scene without inventing interpolation. Failed render
 * invalidates copy output until another successful render. Copy is top-down,
 * straight-alpha RGBA8 (all alpha255 for the opaque reference canvas) or RGB8,
 * explicit stride/byte count. No negative stride or borrowed framebuffer pointer.
 * At most one owned raster plus the explicitly requested caller copy buffer;
 * report all process-resident internal/conversion allocations in diagnostics.
 * get_info/copy return MAUS_E_BUSY before the first successful render and after
 * any failed render. Scene bytes<=MAUS_MAX_PACKET_BYTES; caption/footer each
 * <=8192 UTF16 units (these are derived frame labels, not domain metadata).
 * All coordinates/scalars must be finite; normalized positions in[0,1]. Trail
 * and ring arrays are time-sorted and never later than timestamp_ms; their ages
 * are <=1000ms and<=350ms respectively, checked without unsigned underflow.
 * Rings are click/release events only. Last event may predate the trail, but
 * cannot be in the future. Unknown flags/enum values and held bits outside0..2
 * fail. Caller scene is immutable; no partial output is exposed on failure.
 *
 * LARGE TEXT: blob tokens are native-owned immutable values after sealing;
 * owner_id/revision binds them to one dialog/document transaction. UTF16 blobs
 * Owner IDs use one caller-managed nonzero namespace within the UI handle.
 * contain exact little-endian code units. UTF16_LIST is little-endian uint64
 * item_count followed by repeated uint64 unit_count + units*2 bytes. Order,
 * duplicates, empty items and surrogate units are preserved. No domain text
 * length cap is inferred from packet/queue limits. Chunk append must be
 * contiguous; seal validates exact total bytes and encoding bounds. Before
 * seal, tokens cannot appear in values. Native replies publish sealed tokens;
 * Python reads in bounded chunks and explicitly releases its token reference.
 * Applying a token value retains a native reference until replacement/close;
 * callers release theirs after successful apply. A rejected/stale apply retains
 * no new reference. Cancel, stale owner revision, or destroy invalidates ALL
 * tokens scoped to that owner. UI can report allocation failure while preserving
 * the original Python model; never partially apply streamed data. active blob
 * bytes are included in diagnostics, not hidden outside resource accounting.
 */

#include <stddef.h>
#include <stdint.h>
#include <float.h>

#if !defined(_WIN64)
#error StrawberryMaus native ABI v1 requires Windows x64
#endif
#if defined(MAUS_NATIVE_BUILD)
#define MAUS_API __declspec(dllexport)
#else
#define MAUS_API __declspec(dllimport)
#endif
#define MAUS_CALL __cdecl
#ifdef __cplusplus
#define MAUS_NOEXCEPT noexcept
#define MAUS_ASSERT(condition, message) static_assert(condition, message)
#define MAUS_ALIGNOF(type) alignof(type)
extern "C" {
#else
#define MAUS_NOEXCEPT
#define MAUS_ASSERT(condition, message) _Static_assert(condition, message)
#define MAUS_ALIGNOF(type) _Alignof(type)
#endif

#define MAUS_ABI_V1 UINT32_C(0x00010000)
#define MAUS_MAX_PACKET_BYTES UINT32_C(262144)
#define MAUS_MAX_COMMAND_BYTES UINT32_C(65536)
#define MAUS_MAX_QUEUE_BYTES UINT32_C(262144)
#define MAUS_MAX_QUEUE_COMMANDS UINT32_C(256)
#define MAUS_MIN_QUEUE_BYTES UINT32_C(1024)
#define MAUS_MIN_QUEUE_COMMANDS UINT32_C(2)
#define MAUS_MAX_EVENT_BATCH UINT32_C(4096)
#define MAUS_MAX_DIALOG_FIELDS UINT32_C(256)
#define MAUS_MAX_DIALOG_ITEMS UINT32_C(512)
#define MAUS_FRAME_MAX_TRAIL UINT32_C(1024)
#define MAUS_FRAME_MAX_RINGS UINT32_C(64)

typedef int32_t MausResult;
enum MausResults {
    MAUS_OK = 0, MAUS_EMPTY = 1,
    MAUS_E_ARGUMENT = -1, MAUS_E_VERSION = -2, MAUS_E_BUFFER = -3,
    MAUS_E_THREAD = -4, MAUS_E_STALE = -5, MAUS_E_CAPACITY = -6,
    MAUS_E_NATIVE = -7, MAUS_E_CALLBACK = -8, MAUS_E_CLOSED = -9,
    MAUS_E_BUSY = -10, MAUS_E_UNSUPPORTED = -11, MAUS_E_TEXT = -12,
    MAUS_E_INTERNAL = -13, MAUS_E_CANCELLED = -14
};
enum MausCapabilities {
    MAUS_CAP_HOST = 1, MAUS_CAP_TIMELINE = 2, MAUS_CAP_OVERLAY = 4,
    MAUS_CAP_DIALOGS = 8, MAUS_CAP_ACCESSIBILITY = 16, MAUS_CAP_FRAMES = 32
};
enum MausAction { MAUS_CLICK = 1, MAUS_DRAG = 2, MAUS_RELEASE = 3, MAUS_MOVE = 4 };
enum MausButton { MAUS_LEFT = 1, MAUS_RIGHT = 2, MAUS_MIDDLE = 3 };
enum MausModifiers { MAUS_SHIFT = 1, MAUS_CTRL = 2, MAUS_ALT = 4, MAUS_CMD = 8 };
enum MausEventFlags { MAUS_EVENT_SELECTED = 1, MAUS_EVENT_FOCUSED = 2 };
enum MausTransport {
    MAUS_IDLE = 0, MAUS_RECORDING = 1, MAUS_RECORD_PAUSE_PENDING = 2,
    MAUS_RECORD_PAUSED = 3, MAUS_PLAYING = 4, MAUS_PLAY_PAUSED = 5,
    MAUS_STOPPING = 6, MAUS_EXPORTING = 7, MAUS_ERROR = 8,
    MAUS_RECORD_RESUME_PENDING = 9
};
enum MausStateFlags {
    MAUS_DIRTY = 1, MAUS_CAN_UNDO = 2, MAUS_CAN_REDO = 4,
    MAUS_RANGE_SET = 8, MAUS_LOOP = 16, MAUS_OVERLAY_VISIBLE = 32,
    MAUS_OVERLAY_EDITING = 64, MAUS_GRID_VISIBLE = 128,
    MAUS_HIGH_CONTRAST = 256, MAUS_PREVIEW_ONLY = 512, MAUS_VIEW_REBUILDING = 1024
};
enum MausSource { MAUS_SOURCE_CONTROL = 1, MAUS_SOURCE_TIMELINE = 2,
    MAUS_SOURCE_OVERLAY = 3, MAUS_SOURCE_ACCESSIBILITY = 4, MAUS_SOURCE_SYSTEM = 5 };
enum MausSelectionMode { MAUS_SELECT_REPLACE = 1, MAUS_SELECT_TOGGLE = 2,
    MAUS_SELECT_ADD = 3, MAUS_SELECT_BAND = 4, MAUS_SELECT_CLEAR = 5,
    /* Idempotent removal, including repeated asynchronous UIA requests. */
    MAUS_SELECT_REMOVE = 6 };
enum MausValueKind { MAUS_VALUE_NONE = 0, MAUS_VALUE_U64 = 1,
    MAUS_VALUE_I64 = 2, MAUS_VALUE_F64 = 3, MAUS_VALUE_BOOL = 4,
    MAUS_VALUE_TEXT = 5, MAUS_VALUE_TEXT_LIST = 6, MAUS_VALUE_U64_LIST = 7,
    MAUS_VALUE_TEXT_TOKEN = 8, MAUS_VALUE_TEXT_LIST_TOKEN = 9 };
enum MausBlobKind { MAUS_BLOB_UTF16 = 1, MAUS_BLOB_UTF16_LIST = 2 };
enum MausBlobFlags { MAUS_BLOB_SEALED = 1 };
enum MausSurface { MAUS_SURFACE_TIMELINE = 1, MAUS_SURFACE_OVERLAY = 2 };
enum MausPickFlags { MAUS_PICK_NO_HIT_SEEK = 1, MAUS_PICK_BEGIN_GESTURE = 2 };
enum MausPickResultFlags { MAUS_PICK_HIT = 1, MAUS_PICK_SEEK = 2,
    MAUS_PICK_CANCELLED = 4 };
enum MausNavigationBoundary { MAUS_NAV_CLAMP = 1, MAUS_NAV_LEAVE = 2 };
enum MausFocusTarget { MAUS_FOCUS_NODE = 1, MAUS_FOCUS_PROPERTIES = 2,
    MAUS_FOCUS_NEXT_CONTROL = 3, MAUS_FOCUS_PREVIOUS_CONTROL = 4,
    MAUS_FOCUS_TIMELINE = 5, MAUS_FOCUS_HOST = 6 };
enum MausFocusFlags { MAUS_FOCUS_HAS_INDEX = 1 };
enum MausReceiptStatus { MAUS_RECEIPT_NONE = 0, MAUS_RECEIPT_REBUILDING = 1,
    MAUS_RECEIPT_PIXELS_SUBMITTED = 2, MAUS_RECEIPT_EMPTY = 3,
    MAUS_RECEIPT_OFFSCREEN = 4, MAUS_RECEIPT_FAILED = 5 };
enum MausControlFlags { MAUS_CONTROL_ENABLED = 1, MAUS_CONTROL_VISIBLE = 2,
    MAUS_CONTROL_CHECKED = 4, MAUS_CONTROL_READONLY = 8 };
enum MausFieldFlags { MAUS_FIELD_REQUIRED = 1, MAUS_FIELD_READONLY = 2,
    MAUS_FIELD_MULTILINE = 4, MAUS_FIELD_HAS_MIN = 8, MAUS_FIELD_HAS_MAX = 16,
    MAUS_FIELD_HAS_STEP = 32, MAUS_FIELD_CHOICE = 64, MAUS_FIELD_CHANGED = 128 };
enum MausDialogKind { MAUS_DIALOG_FORM = 1, MAUS_DIALOG_OPEN_FILE = 2,
    MAUS_DIALOG_SAVE_FILE = 3, MAUS_DIALOG_REVIEW = 4, MAUS_DIALOG_MESSAGE = 5 };
enum MausDialogResult { MAUS_DIALOG_CANCEL = 0, MAUS_DIALOG_ACCEPT = 1,
    MAUS_DIALOG_SAVE = 2, MAUS_DIALOG_DISCARD = 3 };
enum MausDialogButtons { MAUS_DIALOG_BUTTON_CANCEL = 1, MAUS_DIALOG_BUTTON_ACCEPT = 2,
    MAUS_DIALOG_BUTTON_SAVE = 4, MAUS_DIALOG_BUTTON_DISCARD = 8 };
enum MausEventEditMask { MAUS_EDIT_TIME = 1, MAUS_EDIT_X = 2, MAUS_EDIT_Y = 4,
    MAUS_EDIT_ACTION = 8, MAUS_EDIT_BUTTON = 16, MAUS_EDIT_MODIFIERS = 32 };
enum MausBatchFlags { MAUS_BATCH_FIRST = 1, MAUS_BATCH_LAST = 2,
    MAUS_BATCH_APPEND = 4, MAUS_BATCH_ABORT = 8,
    MAUS_BATCH_TIMELINE = 16, MAUS_BATCH_OVERLAY = 32 };
enum MausFrameFlags { MAUS_FRAME_HAS_LAST = 1 };
enum MausPixelFormat { MAUS_RGBA8_STRAIGHT = 1, MAUS_RGB8 = 2 };

/* Packet kinds: action-only commands use MausCommandContextV1; data-bearing
 * commands use the named payload below. Stable numeric values; never renumber.
 */
enum MausCommandKind {
    MAUS_COMMAND_NEW = 0x1000, MAUS_COMMAND_OPEN = 0x1001,
    MAUS_COMMAND_SAVE = 0x1002, MAUS_COMMAND_SAVE_AS = 0x1003,
    MAUS_COMMAND_CLOSE = 0x1004, MAUS_COMMAND_RECOVER = 0x1005,
    MAUS_COMMAND_REPAIR = 0x1006, MAUS_COMMAND_MIGRATE = 0x1007,
    MAUS_COMMAND_SAVE_VERSION = 0x1008,
    MAUS_COMMAND_RECORD_TOGGLE = 0x1010, MAUS_COMMAND_RECORD_PAUSE = 0x1011,
    MAUS_COMMAND_PLAY_PAUSE = 0x1012, MAUS_COMMAND_STOP = 0x1013,
    MAUS_COMMAND_SET_RANGE = 0x1014, MAUS_COMMAND_CLEAR_RANGE = 0x1015,
    MAUS_COMMAND_UNDO = 0x1020, MAUS_COMMAND_REDO = 0x1021,
    MAUS_COMMAND_INSERT = 0x1022, MAUS_COMMAND_DELETE = 0x1023,
    MAUS_COMMAND_SCALE = 0x1024, MAUS_COMMAND_SPACE = 0x1025,
    MAUS_COMMAND_METADATA = 0x1026, MAUS_COMMAND_MERGE = 0x1027,
    MAUS_COMMAND_PROPERTIES = 0x1028,
    MAUS_COMMAND_LOAD_PLUGIN = 0x1030, MAUS_COMMAND_MANAGE_PLUGIN = 0x1031,
    MAUS_COMMAND_ANALYZE_PATTERNS = 0x1032, MAUS_COMMAND_PLUGIN_EXPORT = 0x1033,
    MAUS_COMMAND_HELP = 0x1034,
    /* MausValueCommandV1: seek=U64; speed/opacity/node/path=F64;
     * flags=BOOL; display/export=TEXT. NAVIGATE uses MausNavigateV1. */
    MAUS_COMMAND_SEEK = 0x1100, MAUS_COMMAND_SPEED = 0x1101,
    MAUS_COMMAND_LOOP = 0x1102, MAUS_COMMAND_DISPLAY = 0x1103,
    MAUS_COMMAND_OVERLAY_VISIBLE = 0x1104, MAUS_COMMAND_OVERLAY_EDITING = 0x1105,
    MAUS_COMMAND_OPACITY = 0x1106, MAUS_COMMAND_GRID = 0x1107,
    MAUS_COMMAND_CONTRAST = 0x1108, MAUS_COMMAND_NODE_SIZE = 0x1109,
    MAUS_COMMAND_PATH_WIDTH = 0x110a, MAUS_COMMAND_EXPORT = 0x110b,
    MAUS_COMMAND_NAVIGATE = 0x110c,
    MAUS_COMMAND_SELECT = 0x1200,       /* MausSelectionV1 */
    MAUS_COMMAND_SHIFT = 0x1201,        /* MausShiftV1 */
    MAUS_COMMAND_EVENT_EDIT = 0x1202,   /* MausEventEditV1 */
    MAUS_COMMAND_VIEWPORT = 0x1203,     /* MausViewportCommandV1 */
    MAUS_COMMAND_DIALOG_RESULT = 0x1204,/* MausDialogReplyV1 */
    MAUS_COMMAND_GESTURE_CANCEL = 0x1205, /* MausCommandContextV1 */
    MAUS_COMMAND_NATIVE_ERROR = 0x1206, /* MausValueCommandV1(TEXT) */
    MAUS_COMMAND_PICK = 0x1207,         /* MausPickRequestV1 */
    MAUS_COMMAND_GESTURE_BEGIN = 0x1208,/* MausCommandContextV1 */
    MAUS_COMMAND_DIALOG_CHANGE = 0x1209/* MausDialogReplyV1; no model mutation */
};
enum MausUpdateKind {
    MAUS_UPDATE_STATE = 0x2000,         /* MausStateV1 */
    MAUS_UPDATE_CONTROLS = 0x2001,      /* MausArrayV1 -> MausControlV1 */
    MAUS_UPDATE_DISPLAYS = 0x2002,      /* MausArrayV1 -> MausDisplayV1 */
    MAUS_UPDATE_VIEWPORT = 0x2003,      /* MausViewportV1 */
    MAUS_UPDATE_EVENTS = 0x2004,        /* MausEventBatchV1 */
    MAUS_UPDATE_CAPTURE = 0x2005,       /* MausEventBatchV1 */
    MAUS_UPDATE_OVERLAY = 0x2006,       /* MausOverlayV1 */
    MAUS_UPDATE_DIALOG = 0x2007,        /* MausDialogV1 */
    MAUS_UPDATE_DIALOG_CLOSE = 0x2008,  /* MausDialogReplyV1 */
    MAUS_UPDATE_COMMAND_RESULT = 0x2009,/* MausCommandResultV1 */
    MAUS_UPDATE_PROPERTY_EVENT = 0x200a,/* MausPropertyEventV1 */
    MAUS_UPDATE_PICK_RESULT = 0x200b,   /* MausPickResultV1 */
    MAUS_UPDATE_FOCUS = 0x200c,         /* MausFocusV1 */
    MAUS_UPDATE_DIALOG_PREVIEW = 0x200d /* MausDialogPreviewV1 */
};
/* Stable control IDs for the known host; dynamic dialog fields have separate IDs. */
/* A control_id >=0x1000 addresses the menu/accelerator for that command kind;
 * known IDs below address host controls. No pointer/HWND is a control ID. */
enum MausControlId {
    MAUS_CONTROL_TITLE = 1, MAUS_CONTROL_STATUS = 2, MAUS_CONTROL_RECORD = 3,
    MAUS_CONTROL_RECORD_PAUSE = 4, MAUS_CONTROL_PLAY = 5, MAUS_CONTROL_STOP = 6,
    MAUS_CONTROL_OPEN = 7, MAUS_CONTROL_SAVE = 8, MAUS_CONTROL_DISPLAY = 9,
    MAUS_CONTROL_POSITION = 10, MAUS_CONTROL_DURATION = 11, MAUS_CONTROL_EVENT_COUNT = 12,
    MAUS_CONTROL_SPEED = 13, MAUS_CONTROL_LOOP = 14, MAUS_CONTROL_OVERLAY_VISIBLE = 15,
    MAUS_CONTROL_OVERLAY_EDITING = 16, MAUS_CONTROL_OPACITY = 17, MAUS_CONTROL_GRID = 18,
    MAUS_CONTROL_CONTRAST = 19, MAUS_CONTROL_NODE_SIZE = 20, MAUS_CONTROL_PATH_WIDTH = 21,
    MAUS_CONTROL_TIMELINE = 22, MAUS_CONTROL_PROPERTIES = 23,
    MAUS_CONTROL_APPLY_EVENT = 24, MAUS_CONTROL_DELETE = 25
};

#pragma pack(push, 8)
typedef struct MausUiOpaque* MausUiHandle;
typedef struct MausFrameOpaque* MausFrameHandle;
typedef MausResult (MAUS_CALL *MausWakeFn)(void* context);
typedef struct MausTextV1 { uint32_t offset_bytes, length_units; } MausTextV1;
typedef struct MausArrayV1 {
    uint32_t offset_bytes, count, stride_bytes, reserved;
} MausArrayV1;
typedef struct MausPacketV1 {
    uint32_t abi_version, struct_bytes;
    uint64_t request_id, document_token, view_revision;
    uint32_t kind, payload_bytes;
} MausPacketV1;
typedef struct MausAbiInfoV1 {
    uint32_t struct_bytes, abi_version, pointer_bits, little_endian;
    uint32_t max_packet_bytes, max_command_bytes, max_event_batch, max_queue_bytes;
    uint64_t capabilities;
} MausAbiInfoV1;
typedef struct MausCreateV1 {
    uint32_t struct_bytes, abi_version;
    MausWakeFn wake;
    void* context;
    uint64_t instance_token; /* caller-generated, nonzero, diagnostic attribution */
    uint32_t queue_commands, queue_bytes; /* 0 selects published maxima */
    MausTextV1 title; /* span into separate create blob; must include unique nonce */
} MausCreateV1;
typedef struct MausVisibleEventV1 {
    uint64_t event_index, time_ms;
    double normalized_x, normalized_y;
    uint32_t action, button, modifiers, flags;
} MausVisibleEventV1;
typedef struct MausViewportV1 {
    uint64_t start_ms, span_ms, snap_ms;
    uint32_t physical_width, flags; /* width is current content width; span>0 */
} MausViewportV1;
typedef struct MausStateV1 {
    uint64_t edit_revision, duration_ms, event_count, selection_count;
    uint64_t position_ms, range_start_ms, range_end_ms;
    uint32_t transport, flags;
    double speed, overlay_opacity, node_size_dip, path_width_dip;
    MausTextV1 title, status;
} MausStateV1;
typedef union MausValueDataV1 {
    uint64_t u64; /* also token for TEXT_TOKEN/TEXT_LIST_TOKEN */
    int64_t i64;
    double f64;
    MausTextV1 text;
    MausArrayV1 array; /* TEXT_LIST -> MausTextV1; U64_LIST -> uint64_t */
} MausValueDataV1;
typedef struct MausValueV1 { uint32_t kind, reserved; MausValueDataV1 data; } MausValueV1;
typedef struct MausControlV1 {
    uint32_t control_id, flags;
    MausTextV1 label, accessible_name;
    MausValueV1 value;
} MausControlV1;
typedef struct MausDisplayV1 {
    uint64_t display_token; /* opaque Python map key; no narrowing native display ID */
    int32_t origin_x, origin_y;
    uint32_t physical_width, physical_height;
    double scale;
    uint32_t primary, selected;
    MausTextV1 identifier, name;
} MausDisplayV1;
typedef struct MausEventBatchV1 {
    uint64_t edit_revision, batch_sequence, first_source_index, source_event_count;
    uint64_t duration_ms;
    uint64_t transaction_event_count, chunk_offset;
    uint32_t flags, reserved;
    MausArrayV1 events; /* stride sizeof(MausVisibleEventV1), count<=4096 */
} MausEventBatchV1;
/* Sequence scope is(document_token,view_revision,target surface). New view starts
 * at1; chunks in one transaction share sequence,total,targets and append mode.
 * FIRST requires chunk_offset=0 and no active transaction; chunk_offset counts
 * records in this transaction and must equal records already consumed. LAST
 * requires final count==transaction_event_count. source_event_count is the
 * complete Python session count, NOT transaction count. first_source_index is
 * the first record's actual index (ignored for empty chunks); all indices are
 * ordered and in range. Capture append additionally requires contiguous source
 * indices with prior committed capture. APPEND does not imply all events reside
 * natively. Validate each entire packet before changing any native state.
 * FIRST marks targets rebuilding: picking/UIA edit actions are disabled. A
 * single raster can show honest partial preview, but cannot claim committed
 * revision or paint receipt until LAST. A failed chunk marks transaction failed
 * and retains no editable partial view. ABORT has no events and cancels only
 * the named active/failed sequence; next FIRST is sequence+1, or a new view at1.
 * Interleaved capture/rebuild on an active target returns MAUS_E_BUSY atomically;
 * caller aborts/retries with source data intact. DLL does not queue event arrays.
 * Full rebuilds stream every requested source event in bounded chunks into one
 * viewport raster; picking/marquee/navigation resolve against Python's full data.
 */
typedef struct MausOverlayV1 {
    int32_t origin_x, origin_y;
    uint32_t physical_width, physical_height;
    double display_scale, opacity, node_size_dip, path_width_dip;
    uint64_t position_ms;
    uint32_t flags, reserved; /* applicable MausStateFlags */
} MausOverlayV1;
typedef struct MausPropertyEventV1 {
    uint64_t edit_revision;
    MausVisibleEventV1 event;
    MausTextV1 original_id; /* display only; identity remains revision/index */
} MausPropertyEventV1;
typedef struct MausCommandContextV1 {
    uint64_t edit_revision, gesture_id;
    uint32_t source, flags; /* flags reserved0 in v1 */
} MausCommandContextV1;
/* BEGIN freezes selected original IDs in Python by nonzero gesture_id. A first
 * successful SELECT carrying that gesture_id freezes the post-selection IDs.
 * SHIFT commits against that frozen snapshot, never a later unrelated selection.
 * Cancel, failed/stale pick/commit or changed document/view invalidates it. Native
 * drag preview is transient; one successful commit is one editor/undo operation.
 */
typedef struct MausValueCommandV1 {
    MausCommandContextV1 context;
    MausValueV1 value;
} MausValueCommandV1;
typedef struct MausSelectionV1 {
    MausCommandContextV1 context;
    uint32_t mode, button_mask; /* bit0 left, bit1 right, bit2 middle */
    uint64_t event_index, start_ms, end_ms; /* BAND uses inclusive time bounds */
} MausSelectionV1;
typedef struct MausShiftV1 {
    MausCommandContextV1 context;
    int64_t delta_ms;
    uint64_t snap_ms;
} MausShiftV1;
typedef struct MausEventEditV1 {
    MausCommandContextV1 context;
    uint64_t event_index, changed_fields, time_ms;
    double normalized_x, normalized_y;
    uint32_t action, button, modifiers, reserved;
} MausEventEditV1;
typedef struct MausViewportCommandV1 {
    MausCommandContextV1 context;
    MausViewportV1 viewport;
} MausViewportCommandV1;
typedef struct MausRectV1 { int32_t left, top, right, bottom; } MausRectV1;
typedef struct MausPickRequestV1 {
    MausCommandContextV1 context;
    uint64_t geometry_revision; /* native-monotonic for resize/DPI/viewport changes */
    uint32_t surface, selection_mode;
    double client_x, client_y, tolerance_px;
    MausViewportV1 viewport;
    MausRectV1 client_content_rect; /* actual physical geometry for this request */
    uint32_t flags, reserved;
} MausPickRequestV1;
typedef struct MausPickResultV1 {
    uint64_t gesture_id, geometry_revision;
    uint32_t surface, flags;
    MausVisibleEventV1 event;
    uint64_t seek_time_ms;
} MausPickResultV1;
/* PICK is a pure Python full-source query; no ID inference from sampled rasters.
 * Project candidates with supplied physical content rect/viewport, apply actual
 * squared-distance tolerance, choose highest source index among all qualifying
 * candidates (last painted node wins). Overlay mapping uses normalized positions
 * and content width/height. Native rejects result after revision/geometry change.
 * No hit: unchanged selection; optional timeline SEEK result only if requested.
 * Native emits SELECT/BEGIN after a valid hit. Escape, capture loss, state change
 * or an outstanding drag's mouse-up cancels pending drag and rejects later drag
 * results. A completed click without motion may still resolve selection/seek;
 * it must never become a delayed drag/edit after the button is released.
 */
typedef struct MausNavigateV1 {
    MausCommandContextV1 context;
    int32_t direction; /* -1/+1 */
    uint32_t boundary, reserved0, reserved1;
} MausNavigateV1;
typedef struct MausFocusV1 {
    uint64_t event_index;
    uint32_t target, flags;
    MausTextV1 accessible_description, help;
} MausFocusV1;
/* Tab uses LEAVE and returns next/previous host control at the boundary; arrows
 * CLAMP. Enter with one node focuses properties. Escape cancels gesture before
 * returning timeline/host focus. Deleting/undoing the last node returns focus to
 * the empty timeline (no stale node provider). Python sends explicit FOCUS;
 * focus changes never silently edit selection. UIA descriptions/help may be
 * transported here; providers expose current committed cached data, marshal
 * commands to the owner thread and never call Python on RPC threads. Rebuilding,
 * stale or destroyed items reject edits/realization until a committed view.
 */
typedef struct MausChoiceV1 {
    uint64_t item_id;
    MausTextV1 label;
    uint32_t flags, reserved;
} MausChoiceV1;
typedef struct MausDialogFieldV1 {
    uint32_t field_id, flags;
    MausTextV1 label, help;
    MausValueV1 value, minimum, maximum, step;
    MausArrayV1 choices; /* stride sizeof(MausChoiceV1); <=512 */
} MausDialogFieldV1;
typedef struct MausDialogV1 {
    uint64_t dialog_id, input_revision;
    uint32_t kind, flags; /* flags reserved0 */
    MausTextV1 title, explanation;
    MausArrayV1 fields; /* <=256; integers use integer controls/parsing */
    uint32_t buttons, default_result;
    uint32_t preferred_width_dip, preferred_height_dip;
} MausDialogV1;
typedef struct MausDialogReplyV1 {
    MausCommandContextV1 context;
    uint64_t dialog_id, input_revision;
    uint32_t result, reserved;
    MausArrayV1 fields; /* result fields use same IDs; only changed flagged */
} MausDialogReplyV1;
typedef struct MausDialogPreviewV1 {
    uint64_t dialog_id, input_revision;
    uint32_t valid, reserved;
    MausValueV1 explanation; /* TEXT or TEXT_TOKEN */
} MausDialogPreviewV1;
/* Every changed field increments input_revision and emits DIALOG_CHANGE. Python
 * computes preview/validation and returns matching PREVIEW(valid,explanation).
 * Native ignores obsolete replies; Apply is disabled until the latest input is
 * validated. ACCEPT includes that exact input_revision; Python revalidates before
 * one atomic domain edit. CANCEL never applies field changes. A stale document
 * cancels the dialog transaction; token cleanup follows the owner lifetime.
 */
typedef struct MausCommandResultV1 {
    uint64_t request_id;
    MausResult result;
    uint32_t reserved;
    MausTextV1 message;
} MausCommandResultV1;
typedef struct MausSurfaceReceiptV1 {
    uint32_t surface, status;
    uint64_t document_token, view_revision, batch_sequence;
    uint64_t submitted_source_count, paint_count, submission_qpc;
    MausRectV1 damage;
} MausSurfaceReceiptV1;
typedef struct MausDiagnosticsV1 {
    uint32_t struct_bytes, abi_version;
    uint64_t instance_token, owner_thread_id, process_id;
    uint64_t host_hwnd, overlay_hwnd, hit_hwnd;
    uint64_t document_token, view_revision;
    uint64_t submitted_batch_sequence, submitted_source_count;
    uint64_t paint_count, last_submission_qpc, qpc_frequency;
    uint64_t owned_raster_bytes, owned_cache_bytes;
    uint32_t queued_commands, queued_bytes;
    uint32_t capture_owned, windows_visible;
    MausRectV1 last_submitted_damage;
    MausSurfaceReceiptV1 timeline_receipt, overlay_receipt;
    uint64_t owned_blob_bytes;
    MausResult sticky_failure;
    uint32_t wake_armed;
    /* Submission proves only successful painting/ULW return, not DWM display.
     * Aggregate sequence advances only when EVERY targeted visible surface has
     * submitted its changed pixels. Empty/offscreen batches have distinct receipt
     * status and never certify pixel latency. Per-surface receipts are authoritative.
     * Working set/private/peak remain external process measurements, not estimates.
     */
} MausDiagnosticsV1;
typedef struct MausBlobInfoV1 {
    uint32_t struct_bytes, abi_version;
    uint64_t token, owner_id, owner_revision, total_bytes;
    uint32_t kind, flags;
} MausBlobInfoV1;
typedef struct MausFrameOptionsV1 {
    uint32_t struct_bytes, abi_version;
    uint32_t width, height, pixel_format, reserved; /* reserved0; dimensions16..4096 even */
    uint64_t max_owned_raster_bytes; /* 0=implementation default; fail above limit */
} MausFrameOptionsV1;
typedef struct MausFrameSceneV1 {
    uint32_t struct_bytes, abi_version;
    uint64_t timestamp_ms;
    MausTextV1 caption, footer;
    MausArrayV1 trail, rings; /* exact VisibleEvent records; <=1024/64 */
    MausVisibleEventV1 last_event;
    uint32_t flags, held_button_mask; /* frame flags; left/right/middle bits0..2 */
} MausFrameSceneV1;
typedef struct MausFrameInfoV1 {
    uint32_t struct_bytes, abi_version;
    uint32_t width, height, stride_bytes, pixel_format;
    uint64_t required_bytes, timestamp_ms, owned_raster_bytes;
} MausFrameInfoV1;
#pragma pack(pop)

/* Output PODs with struct_bytes/abi_version must be initialized by the caller.
 * Reject mismatched sizes/versions before writing. create writes NULL to its
 * output handle before any allocation and cleans up partial initialization.
 * All reserved fields must be zero. No unknown flags/kinds are silently accepted.
 */
MAUS_API MausResult MAUS_CALL maus_ui_get_abi(MausAbiInfoV1* info) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_create(const MausCreateV1* options,
    const void* text_blob, uint32_t blob_bytes, MausUiHandle* handle) MAUS_NOEXCEPT;
/* packet_bytes must equal sizeof(header)+payload_bytes; total bounded above. */
MAUS_API MausResult MAUS_CALL maus_ui_apply(MausUiHandle handle,
    const MausPacketV1* packet, uint32_t packet_bytes) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_next_command(MausUiHandle handle,
    void* packet_buffer, uint32_t capacity, uint32_t* required_bytes) MAUS_NOEXCEPT;
/* Error buffers are UTF16 without terminator; required_units always written.
 * Error is thread-local for NULL handle (e.g. create failure), otherwise handle
 * owned. Retrieval never replaces the stored error. A small buffer returns
 * MAUS_E_BUFFER without writing a partial string. */
MAUS_API MausResult MAUS_CALL maus_ui_copy_error(MausUiHandle handle,
    uint16_t* buffer, uint32_t capacity_units, uint32_t* required_units) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_get_diagnostics(MausUiHandle handle,
    MausDiagnosticsV1* diagnostics) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_destroy(MausUiHandle* handle) MAUS_NOEXCEPT;

/* Blob input/output is UI-owner-thread only; no callbacks during transfer.
 * begin accepts token=0,flags=0 and writes a new unsealed token. append copies
 * <=MAX_PACKET_BYTES at the next expected byte offset. read returns up to capacity
 * bytes, always reports copied_bytes, and requires a sealed token. info supplies
 * the immutable total length. seal/release are explicit; release sets *token=0.
 * No field reply/edit may reference incomplete or differently-scoped token data.
 */
MAUS_API MausResult MAUS_CALL maus_ui_blob_begin(MausUiHandle handle,
    const MausBlobInfoV1* info, uint64_t* token) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_blob_append(MausUiHandle handle,
    uint64_t token, uint64_t offset_bytes, const void* bytes,
    uint32_t byte_count) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_blob_seal(MausUiHandle handle,
    uint64_t token) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_blob_info(MausUiHandle handle,
    uint64_t token, MausBlobInfoV1* info) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_blob_read(MausUiHandle handle,
    uint64_t token, uint64_t offset_bytes, void* buffer, uint32_t capacity_bytes,
    uint32_t* copied_bytes) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_ui_blob_release(MausUiHandle handle,
    uint64_t* token) MAUS_NOEXCEPT;

MAUS_API MausResult MAUS_CALL maus_frame_create(const MausFrameOptionsV1* options,
    MausFrameHandle* handle) MAUS_NOEXCEPT;
/* scene_bytes includes fixed scene and its trailing data; spans relative to scene.
 * Render is synchronous and must preserve the input scene values. */
MAUS_API MausResult MAUS_CALL maus_frame_render(MausFrameHandle handle,
    const MausFrameSceneV1* scene, uint32_t scene_bytes) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_frame_get_info(MausFrameHandle handle,
    MausFrameInfoV1* info) MAUS_NOEXCEPT;
/* Caller obtains required_bytes/stride from get_info. copy writes exactly that
 * many bytes, including any explicitly reported row padding; no partial writes. */
MAUS_API MausResult MAUS_CALL maus_frame_copy(MausFrameHandle handle,
    void* pixels, uint64_t capacity_bytes, uint64_t* written_bytes) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_frame_copy_error(MausFrameHandle handle,
    uint16_t* buffer, uint32_t capacity_units, uint32_t* required_units) MAUS_NOEXCEPT;
MAUS_API MausResult MAUS_CALL maus_frame_destroy(MausFrameHandle* handle) MAUS_NOEXCEPT;

MAUS_ASSERT(sizeof(void*) == 8, "x64 pointer ABI");
MAUS_ASSERT(sizeof(double) == 8, "binary64 storage");
MAUS_ASSERT(DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024, "IEEE754 binary64");
MAUS_ASSERT(sizeof(MausTextV1) == 8, "text span ABI");
MAUS_ASSERT(sizeof(MausArrayV1) == 16, "array span ABI");
MAUS_ASSERT(sizeof(MausPacketV1) == 40, "packet ABI");
MAUS_ASSERT(offsetof(MausPacketV1, request_id) == 8, "request offset");
MAUS_ASSERT(offsetof(MausPacketV1, kind) == 32, "kind offset");
MAUS_ASSERT(sizeof(MausVisibleEventV1) == 48, "event ABI");
MAUS_ASSERT(offsetof(MausVisibleEventV1, normalized_x) == 16, "coordinate offset");
MAUS_ASSERT(offsetof(MausVisibleEventV1, action) == 32, "action offset");
MAUS_ASSERT(sizeof(MausValueV1) == 24, "value ABI");
MAUS_ASSERT(sizeof(MausFrameSceneV1) == 120, "frame scene ABI");
MAUS_ASSERT(sizeof(MausFrameInfoV1) == 48, "frame info ABI");

#ifdef __cplusplus
}
#endif
#endif
