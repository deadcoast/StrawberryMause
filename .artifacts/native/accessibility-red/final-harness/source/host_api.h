#ifndef MAUS_WINDOWS_HOST_API_H
#define MAUS_WINDOWS_HOST_API_H
#include "abi.h"
#include <functional>

namespace maus::nativewin {
struct ViewIdentity {
  uint64_t document_token = 0;
  uint64_t view_revision = 0;
  uint64_t edit_revision = 0;
};
inline bool operator==(const ViewIdentity &a, const ViewIdentity &b) noexcept {
  return a.document_token == b.document_token &&
         a.view_revision == b.view_revision &&
         a.edit_revision == b.edit_revision;
}
inline bool operator!=(const ViewIdentity &a, const ViewIdentity &b) noexcept {
  return !(a == b);
}
/* Commands carry the originating view identity explicitly. The sink copies all
 * payload bytes synchronously and returns failure without retaining pointers.
 * Owner-thread only. Host assigns request IDs, preserves queued FIFO identity,
 * and contains callback exceptions. A gesture keeps its BEGIN identity even if
 * the presenter subsequently publishes a different view.
 */
using CommandSink = std::function<MausResult(
    ViewIdentity, uint32_t kind, const void *payload, uint32_t bytes)>;
using FailureSink = std::function<void(MausResult, const wchar_t *)>;
} // namespace maus::nativewin
#endif
