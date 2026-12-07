#ifndef MAUS_WINDOWS_OVERLAY_H
#define MAUS_WINDOWS_OVERLAY_H
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "host_api.h"
#include <windows.h>
#include <functional>
#include <memory>

namespace maus::nativewin {
/* Owner-thread only. Host validates packet spans before passing batch records.
 * The overlay independently validates values/transaction ordering. Static view
 * style/geometry changes need a fresh Python event rebuild; no complete session
 * or original string IDs are retained here. Offscreen mode never creates HWNDs
 * and never claims a native pixel-submission receipt.
 */
class Overlay {
public:
    virtual ~Overlay() = default;
    virtual MausResult configure(ViewIdentity, const MausOverlayV1&) = 0;
    virtual MausResult set_state(ViewIdentity, const MausStateV1&) = 0;
    virtual MausResult batch(ViewIdentity, const MausEventBatchV1&,
        const MausVisibleEventV1*, bool capture) = 0;
    // Host preflights every targeted surface before mutating either renderer.
    virtual MausResult validate_batch(ViewIdentity, const MausEventBatchV1&,
        const MausVisibleEventV1*, bool capture) const noexcept = 0;
    virtual void invalidate_transaction(uint64_t sequence) noexcept = 0;
    virtual MausResult pick_result(ViewIdentity, const MausPickResultV1&) = 0;
    virtual MausResult focus(const MausFocusV1&) = 0;
    virtual bool accessibility_message(HWND, UINT, WPARAM, LPARAM, LRESULT&) = 0;
    virtual void cancel() noexcept = 0;
    virtual void close() noexcept = 0;
    virtual MausSurfaceReceiptV1 receipt() const noexcept = 0;
    virtual HWND visual_hwnd() const noexcept = 0;
    virtual HWND hit_hwnd() const noexcept = 0;
    virtual uint64_t owned_bytes() const noexcept = 0;
    // Mechanical raster diagnostics only; these never certify HWND submission.
    virtual uint64_t live_raster_passes() const noexcept = 0;
    virtual RECT raster_damage() const noexcept = 0;
    virtual bool owns_capture() const noexcept = 0;
    /* The same handlers are used by WndProc and non-injected mechanical tests. */
    virtual MausResult pointer_down(double x, double y) = 0;
    virtual void pointer_move(double x, double y) = 0;
    virtual void pointer_up(double x, double y) = 0;
    virtual void key_down(UINT key, bool ctrl, bool shift) = 0;
    virtual void tick() = 0;
    virtual uint32_t pixel(uint32_t x, uint32_t y) const noexcept = 0;
    virtual bool node_hit(int32_t x, int32_t y) const noexcept = 0;
};
std::unique_ptr<Overlay> create_overlay(HWND owner, CommandSink sink,
    bool create_windows = true, FailureSink failure = {},
    std::function<uint64_t()> clock = {});
}
#endif
