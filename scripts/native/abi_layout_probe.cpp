/* Compile-only C11/C++17 ABI assertions. No DLL loading, windows, or input. */
#include "../../src/maus/native/windows/abi.h"
#include "../../.artifacts/native/abi/ctypes-layout.inc"
#define SIZE(type, bytes) MAUS_ASSERT(sizeof(type) == bytes, #type " size")
#define OFFSET(type, field, bytes) MAUS_ASSERT(offsetof(type, field) == bytes, #type "." #field)
SIZE(MausAbiInfoV1, 40);
SIZE(MausCreateV1, 48);
SIZE(MausViewportV1, 32);
SIZE(MausStateV1, 112);
SIZE(MausValueDataV1, 16);
SIZE(MausControlV1, 48);
SIZE(MausDisplayV1, 56);
SIZE(MausEventBatchV1, 80);
SIZE(MausOverlayV1, 64);
SIZE(MausPropertyEventV1, 64);
SIZE(MausCommandContextV1, 24);
SIZE(MausValueCommandV1, 48);
SIZE(MausSelectionV1, 56);
SIZE(MausShiftV1, 40);
SIZE(MausEventEditV1, 80);
SIZE(MausViewportCommandV1, 56);
SIZE(MausChoiceV1, 24);
SIZE(MausDialogFieldV1, 136);
SIZE(MausDialogV1, 72);
SIZE(MausDialogReplyV1, 64);
SIZE(MausCommandResultV1, 24);
SIZE(MausRectV1, 16);
SIZE(MausDiagnosticsV1, 320);
SIZE(MausPickRequestV1, 120);
SIZE(MausPickResultV1, 80);
SIZE(MausNavigateV1, 40);
SIZE(MausFocusV1, 32);
SIZE(MausDialogPreviewV1, 48);
SIZE(MausSurfaceReceiptV1, 72);
SIZE(MausBlobInfoV1, 48);
SIZE(MausFrameOptionsV1, 32);
OFFSET(MausCreateV1, wake, 8);
OFFSET(MausCreateV1, context, 16);
OFFSET(MausCreateV1, instance_token, 24);
OFFSET(MausCreateV1, title, 40);
OFFSET(MausStateV1, transport, 56);
OFFSET(MausStateV1, speed, 64);
OFFSET(MausStateV1, title, 96);
OFFSET(MausValueV1, data, 8);
OFFSET(MausDisplayV1, scale, 24);
OFFSET(MausEventBatchV1, events, 64);
OFFSET(MausOverlayV1, position_ms, 48);
OFFSET(MausEventEditV1, normalized_x, 48);
OFFSET(MausDialogFieldV1, choices, 120);
OFFSET(MausDiagnosticsV1, last_submitted_damage, 144);
OFFSET(MausFrameSceneV1, last_event, 64);
OFFSET(MausFrameInfoV1, required_bytes, 24);
