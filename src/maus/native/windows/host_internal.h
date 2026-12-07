#ifndef MAUS_HOST_INTERNAL_H
#define MAUS_HOST_INTERNAL_H
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include "accessibility.h"
#include "host_api.h"
#include "native_support.h"
#include "overlay.h"
#include <deque>
#include <map>
#include <mutex>
#include <optional>
#include <unordered_map>

namespace maus::nativewin {
class Builder {
public:
  std::vector<uint8_t> bytes;
  explicit Builder(size_t prefix) : bytes(prefix) {}
  template <class T> void set(const T &value) {
    memcpy(bytes.data(), &value, sizeof(T));
  }
  void align(size_t alignment) {
    bytes.resize((bytes.size() + alignment - 1) / alignment * alignment);
  }
  MausTextV1 text(const std::wstring &value) {
    align(2);
    require(bytes.size() + value.size() * 2 <= MAUS_MAX_PACKET_BYTES,
            L"Text needs blob transfer", MAUS_E_CAPACITY);
    MausTextV1 result{static_cast<uint32_t>(bytes.size()),
                      static_cast<uint32_t>(value.size())};
    const auto *data = reinterpret_cast<const uint8_t *>(value.data());
    bytes.insert(bytes.end(), data, data + value.size() * 2);
    return result;
  }
  template <class T> MausArrayV1 array(const std::vector<T> &values) {
    align(alignof(T));
    require(bytes.size() + values.size() * sizeof(T) <= MAUS_MAX_PACKET_BYTES,
            L"Array exceeds packet", MAUS_E_CAPACITY);
    MausArrayV1 result{static_cast<uint32_t>(bytes.size()),
                       static_cast<uint32_t>(values.size()), sizeof(T), 0};
    const auto *data = reinterpret_cast<const uint8_t *>(values.data());
    if (!values.empty())
      bytes.insert(bytes.end(), data, data + values.size() * sizeof(T));
    return result;
  }
};
class Timeline {
public:
  virtual ~Timeline() = default;
  virtual HWND window() const noexcept = 0;
  virtual void dpi(UINT value) = 0;
  virtual void resize(int x, int y, int width, int height) = 0;
  virtual void state(ViewIdentity, const MausStateV1 &) = 0;
  virtual void viewport(const MausViewportV1 &) = 0;
  virtual MausViewportV1 viewport_value() const noexcept = 0;
  virtual void batch(ViewIdentity, const MausEventBatchV1 &,
                     const std::vector<MausVisibleEventV1> &, bool capture) = 0;
  virtual void validate_batch(ViewIdentity, const MausEventBatchV1 &,
                              const std::vector<MausVisibleEventV1> &,
                              bool capture) const = 0;
  virtual void invalidate_transaction(uint64_t sequence) noexcept = 0;
  virtual void pick(ViewIdentity, const MausPickResultV1 &) = 0;
  virtual void focus(const MausFocusV1 &) = 0;
  virtual void cancel() noexcept = 0;
  virtual MausSurfaceReceiptV1 receipt() const noexcept = 0;
  virtual uint64_t owned_bytes() const noexcept = 0;
  virtual void pointer_down(double x, double y, bool ctrl, bool shift) = 0;
  virtual void pointer_move(double x, double y) = 0;
  virtual void pointer_up(double x, double y) = 0;
  virtual void key_down(UINT key, bool ctrl, bool shift) = 0;
  virtual uint32_t pixel(uint32_t x, uint32_t y) const noexcept = 0;
  virtual bool handle_message(HWND window, UINT message, WPARAM w, LPARAM l,
                              LRESULT &result) = 0;
  virtual void property(const MausVisibleEventV1 &event,
                        const std::wstring &original_id) = 0;
};
std::unique_ptr<Timeline> create_timeline(HWND parent, CommandSink sink,
                                          FailureSink failure,
                                          bool create_windows = true);
struct Blob {
  MausBlobInfoV1 info{};
  std::vector<uint8_t> bytes;
  uint32_t references = 1;
};
struct Host;
class DialogManager {
public:
  virtual ~DialogManager() = default;
  virtual void show(const MausDialogV1 &, const Body &) = 0;
  virtual void preview(const MausDialogPreviewV1 &, const Body &) = 0;
  virtual void close(uint64_t dialog_id) = 0;
  virtual bool keyboard(MSG &) = 0;
  virtual void cancel_all() noexcept = 0;
};
std::unique_ptr<DialogManager> create_dialogs(Host &host);
struct Host {
  DWORD owner = GetCurrentThreadId();
  MausCreateV1 create{};
  ViewIdentity identity{};
  MausStateV1 state{};
  MausStateV1 control_state{};
  bool has_control_state = false;
  bool com_initialized = false;
  uint64_t readout_tick = 0;
  std::wstring title_text, status_text;
  HWND window = nullptr;
  HINSTANCE module = GetModuleHandleW(nullptr);
  HHOOK keyboard_hook = nullptr;
  HFONT font = nullptr;
  UINT dpi = 96;
  HBRUSH background = nullptr;
  HACCEL accelerators = nullptr;
  std::wstring class_name, error;
  ATOM atom = 0;
  bool ready = false, closing = false, applying = false, wake_armed = false;
  bool mutation_failed = false;
  MausResult sticky_failure = MAUS_OK;
  uint64_t next_request = 1, next_blob = 1;
  std::mutex queue_mutex;
  std::deque<std::vector<uint8_t>> queue;
  std::optional<std::vector<uint8_t>> stop;
  size_t queue_bytes = 0;
  std::map<uint32_t, HWND> controls;
  std::map<uint32_t, uint64_t> control_tokens;
  std::vector<std::pair<std::wstring, std::wstring>> displays;
  std::unordered_map<uint64_t, Blob> blobs;
  std::unique_ptr<Timeline> timeline;
  std::unique_ptr<Overlay> overlay;
  std::unique_ptr<DialogManager> dialogs;
  MausPropertyEventV1 property{};
  explicit Host(MausCreateV1 options, const std::wstring &title);
  ~Host();
  void check_thread() const;
  void apply(const MausPacketV1 &, const Body &);
  MausResult enqueue(ViewIdentity, uint32_t kind, const void *, uint32_t bytes);
  template <class T> MausResult command(uint32_t kind, const T &value) {
    return enqueue(identity, kind, &value, sizeof(T));
  }
  void action(uint32_t kind, uint32_t source = MAUS_SOURCE_CONTROL);
  void value_command(uint32_t kind, MausValueV1 value);
  void text_command(uint32_t kind, const std::wstring &text);
  MausCommandContextV1 context(uint32_t source = MAUS_SOURCE_CONTROL) const;
  void fail(MausResult, const wchar_t *) noexcept;
  void notify();
  MausResult next(void *buffer, uint32_t capacity, uint32_t *required);
  void wake();
  void close() noexcept;
  uint64_t make_blob(uint64_t owner_id, uint64_t revision, uint32_t kind,
                     std::vector<uint8_t> bytes);
  Blob &blob(uint64_t token, bool sealed = true);
  std::wstring value_text(const MausValueV1 &, const Body &);
  void release_owner(uint64_t owner_id);
  bool keyboard(MSG &);
  static LRESULT CALLBACK procedure(HWND, UINT, WPARAM, LPARAM) noexcept;
  static LRESULT CALLBACK keyboard_proc(int, WPARAM, LPARAM) noexcept;
};
void create_controls(Host &);
void layout_controls(Host &);
void update_dpi(Host &, UINT);
SIZE minimum_host_size(const Host &);
void apply_control(Host &, const MausControlV1 &, const Body &);
void update_state_controls(Host &);
void update_property_controls(Host &);
void handle_control(Host &, uint32_t id, uint32_t notification, HWND child);
std::wstring control_text(HWND control);
} // namespace maus::nativewin
#endif
