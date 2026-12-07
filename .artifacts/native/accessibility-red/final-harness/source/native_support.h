#ifndef MAUS_NATIVE_SUPPORT_H
#define MAUS_NATIVE_SUPPORT_H
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "abi.h"
#include <algorithm>
#include <cmath>
#include <cstring>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>
// The Windows SDK GDI+ headers require this dependency order.
// clang-format off
#include <windows.h>
#include <objidl.h>
#include <gdiplus.h>
// clang-format on

namespace maus::nativewin {
struct Error : std::exception {
  MausResult result;
  std::wstring message;
  Error(MausResult code, std::wstring text)
      : result(code), message(std::move(text)) {}
};
inline void require(bool condition, const wchar_t *message,
                    MausResult code = MAUS_E_ARGUMENT) {
  if (!condition)
    throw Error(code, message);
}
inline void native_check(BOOL okay, const wchar_t *operation) {
  if (!okay)
    throw Error(MAUS_E_NATIVE, std::wstring(operation) + L": Win32 " +
                                   std::to_wstring(GetLastError()));
}
inline void gd_check(Gdiplus::Status status, const wchar_t *operation) {
  if (status != Gdiplus::Ok)
    throw Error(MAUS_E_NATIVE,
                std::wstring(operation) + L": GDI+ " + std::to_wstring(status));
}
struct GdiSession {
  ULONG_PTR token = 0;
  GdiSession() {
    Gdiplus::GdiplusStartupInput input;
    gd_check(Gdiplus::GdiplusStartup(&token, &input, nullptr),
             L"GdiplusStartup");
  }
  ~GdiSession() {
    if (token)
      Gdiplus::GdiplusShutdown(token);
  }
  GdiSession(const GdiSession &) = delete;
  GdiSession &operator=(const GdiSession &) = delete;
};
class Body {
  const uint8_t *bytes_;
  uint32_t size_;

public:
  Body(const void *bytes, uint32_t size)
      : bytes_(static_cast<const uint8_t *>(bytes)), size_(size) {
    require(bytes != nullptr || size == 0, L"Missing payload");
    require(size <= MAUS_MAX_PACKET_BYTES, L"Payload exceeds bounded packet");
  }
  uint32_t size() const noexcept { return size_; }
  const uint8_t *bytes() const noexcept { return bytes_; }
  void range(uint64_t offset, uint64_t length, uint32_t alignment = 1) const {
    require(offset <= size_ && length <= size_ - offset &&
                offset % alignment == 0,
            L"Invalid payload span");
  }
  template <class T> T pod(uint32_t offset = 0) const {
    range(offset, sizeof(T), alignof(T));
    T value;
    memcpy(&value, bytes_ + offset, sizeof(T));
    return value;
  }
  template <class T>
  std::vector<T> array(MausArrayV1 span, uint32_t maximum) const {
    require(span.reserved == 0 && span.stride_bytes == sizeof(T) &&
                span.count <= maximum,
            L"Invalid array stride/count/reserved");
    range(span.offset_bytes, uint64_t(span.count) * sizeof(T), alignof(T));
    std::vector<T> result(span.count);
    if (span.count)
      memcpy(result.data(), bytes_ + span.offset_bytes,
             result.size() * sizeof(T));
    return result;
  }
  std::wstring text(MausTextV1 span,
                    uint32_t maximum = MAUS_MAX_PACKET_BYTES / 2) const {
    require(span.length_units <= maximum, L"Text span exceeds packet limit");
    range(span.offset_bytes, uint64_t(span.length_units) * 2, 2);
    std::wstring result(span.length_units, L'\0');
    if (span.length_units)
      memcpy(result.data(), bytes_ + span.offset_bytes, result.size() * 2);
    return result;
  }
};
inline void validate_event(const MausVisibleEventV1 &event) {
  require(std::isfinite(event.normalized_x) &&
              std::isfinite(event.normalized_y) && event.normalized_x >= 0 &&
              event.normalized_x <= 1 && event.normalized_y >= 0 &&
              event.normalized_y <= 1,
          L"Event coordinates must be finite normalized doubles");
  require(event.action >= MAUS_CLICK && event.action <= MAUS_MOVE &&
              event.button >= MAUS_LEFT && event.button <= MAUS_MIDDLE &&
              !(event.modifiers & ~15u) && !(event.flags & ~3u),
          L"Invalid event code");
}
inline const std::wstring &window_text(const std::wstring &text) {
  require(text.find(L'\0') == std::wstring::npos,
          L"Win32 controls cannot represent embedded NUL text", MAUS_E_TEXT);
  return text;
}
inline MausResult copy_error(const std::wstring &text, uint16_t *buffer,
                             uint32_t capacity, uint32_t *required) noexcept {
  if (!required)
    return MAUS_E_ARGUMENT;
  *required = static_cast<uint32_t>(text.size());
  if (capacity < text.size())
    return MAUS_E_BUFFER;
  if (!text.empty() && !buffer)
    return MAUS_E_ARGUMENT;
  if (!text.empty())
    memcpy(buffer, text.data(), text.size() * 2);
  return MAUS_OK;
}
template <class T> inline void output_header(T *value) {
  require(value != nullptr, L"Missing output structure");
  require(value->struct_bytes == sizeof(T) && value->abi_version == MAUS_ABI_V1,
          L"Incompatible structure version/size", MAUS_E_VERSION);
}
} // namespace maus::nativewin
#endif
