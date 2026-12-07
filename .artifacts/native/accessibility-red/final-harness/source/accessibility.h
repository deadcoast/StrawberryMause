#ifndef MAUS_WINDOWS_ACCESSIBILITY_H
#define MAUS_WINDOWS_ACCESSIBILITY_H
#include "host_api.h"
#include <windows.h>
#include <memory>
#include <string>
#include <vector>
struct IRawElementProviderSimple;

namespace maus::nativewin {
struct AccessibilityItem {
  MausVisibleEventV1 event{};
  RECT bounds{}; // Physical desktop coordinates, supplied on the owner thread.
  std::wstring name, help;
};
// At capacity, preserve focused and selected nodes while unselected fillers
// remain. SIZE_MAX means that all retained nodes have equal or higher priority;
// the represented tree stays bounded and does not churn existing selections.
inline size_t accessibility_replacement_slot(
    const std::vector<AccessibilityItem> &items,
    const MausVisibleEventV1 &incoming, uint64_t focused_index) {
  const auto priority = [focused_index](const MausVisibleEventV1 &event) {
    if (event.event_index == focused_index || (event.flags & MAUS_EVENT_FOCUSED))
      return 2;
    return (event.flags & MAUS_EVENT_SELECTED) ? 1 : 0;
  };
  int lowest = priority(incoming);
  size_t slot = SIZE_MAX;
  for (size_t i = items.size(); i > 0 && lowest > 0; --i) {
    const int existing = priority(items[i - 1].event);
    if (existing < lowest) {
      slot = i - 1;
      lowest = existing;
    }
  }
  return slot;
}
/* Providers read immutable committed copies. COM callers never enter Python or
 * the host queue: commands are copied into a bounded owner-thread mailbox.
 * Children describe the represented viewport, not a fabricated full-source tree.
 * Full-source traversal is the existing Python NAVIGATE contract.
 */
class AccessibilitySurface {
public:
  virtual ~AccessibilitySurface() = default;
  virtual void update(ViewIdentity identity, const MausStateV1 &state,
                      const std::wstring &name, const std::wstring &help,
                      const std::vector<AccessibilityItem> &items,
                      bool committed, uint64_t focused_index = UINT64_MAX) = 0;
  virtual bool handle_message(HWND window, UINT message, WPARAM w, LPARAM l,
                              LRESULT &result) = 0;
  // Returns one owned COM reference; useful for owner-thread automation events.
  virtual IRawElementProviderSimple *provider() = 0;
  virtual uint64_t owned_bytes() const noexcept = 0;
  virtual void close() noexcept = 0;
};
std::unique_ptr<AccessibilitySurface>
create_accessibility(HWND owner, HWND surface, uint32_t kind, CommandSink sink,
                     FailureSink failure = {},
                     std::function<void(uint64_t)> focus = {});
// Native standard-control providers keep their Invoke/Value/RangeValue behavior.
// Call on the owning COM-initialized UI thread; errors are returned to the host.
HRESULT annotate_control(HWND control, const std::wstring &name,
                         const std::wstring &help) noexcept;
// Owner-thread private integration; updates committed provider text without
// editing selection, replacing the source view or retaining caller pointers.
HRESULT describe_accessibility(HWND surface, uint64_t index,
                               const std::wstring &description,
                               const std::wstring &help) noexcept;
HWND node_focus_surface(HWND timeline, HWND overlay, HWND current) noexcept;
} // namespace maus::nativewin
#endif
