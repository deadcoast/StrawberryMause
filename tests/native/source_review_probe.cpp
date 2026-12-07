// Production method excerpts compiled with inert window dependencies. This
// executable neither links User32 nor creates windows, hooks, COM or input.
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "accessibility.h"
#include <commdlg.h>
#include <UIAutomation.h>
#include <algorithm>
#include <cmath>
#include <deque>
#include <iostream>
#include <iomanip>
#include <limits>
#include <map>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <sstream>
#include <unordered_map>
#include <unordered_set>

using namespace maus::nativewin;
namespace {
HWND focus_target = nullptr;
HWND fake_window(uintptr_t value) { return reinterpret_cast<HWND>(value); }
inline HWND inert_focus(HWND target) { focus_target = target; return nullptr; }
inline HWND inert_next(HWND, HWND, BOOL previous) { return fake_window(previous ? 3 : 2); }
BOOL inert_origin(HWND, POINT *point) { *point = {}; return TRUE; }
BOOL inert_show(HWND, int) { return TRUE; }
#define SetFocus inert_focus
#define GetNextDlgTabItem inert_next
#define ClientToScreen inert_origin
#define ShowWindow inert_show
struct Error : std::runtime_error {
  MausResult result;
  Error(MausResult code, const wchar_t*)
      : std::runtime_error("invalid source operation"), result(code) {}
};
void require(bool value, const wchar_t *message, MausResult result = MAUS_E_ARGUMENT) {
  if (!value) throw Error(result, message);
}
void check(bool value, const char *reason) {
  if (!value) throw std::runtime_error(reason);
}
#include "dialog_numbers.inc"
#include "dialog_list_codec.inc"
struct TokenRetentionSource {
  struct Blob { uint32_t references = 1; } token_blob;
  struct Host {
    Blob& retained;
    bool reject_lookup = false;
    Blob& blob(uint64_t) {
      if (reject_lookup) throw Error(MAUS_E_STALE, L"Stale token");
      return retained;
    }
  } host_{token_blob};
  struct Tokens : std::vector<uint64_t> {
    bool reject = false;
    void push_back(uint64_t value) {
      if (reject) throw std::bad_alloc();
      std::vector<uint64_t>::push_back(value);
    }
  };
  struct Dialog { Tokens tokens; } dialog;
  struct Field { MausDialogFieldV1 spec{}; } field;
  void retain() {
    auto *d = &dialog;
#include "dialog_retain_token.inc"
  }
};
struct PickResultSource {
  struct Surface {
    MausResult result = MAUS_OK;
    void pick(ViewIdentity, const MausPickResultV1&) {}
    MausResult pick_result(ViewIdentity, const MausPickResultV1&) { return result; }
  } surface;
  struct Body {
    template<class T> T pod() const {
      T value{};
      value.surface = MAUS_SURFACE_OVERLAY;
      return value;
    }
  } body;
  void apply() {
    auto *timeline = &surface, *overlay = &surface;
    const ViewIdentity identity{};
    switch (MAUS_UPDATE_PICK_RESULT) {
#include "host_pick_result.inc"
    }
  }
};
struct ViewportSource {
  struct Surface {
    MausViewportV1 value{};
    void viewport(MausViewportV1 requested) {
      value = requested;
      value.physical_width = 5216;
    }
    MausViewportV1 viewport_value() const { return value; }
  } surface;
  struct Body {
    MausViewportV1 requested{1000, 10000, 10, 15616, 0};
    template<class T> T pod() const { return requested; }
  } body;
  ViewIdentity identity{9, 17, 24};
  std::vector<MausViewportCommandV1> replies;
  std::vector<ViewIdentity> reply_identities;
  MausResult command_result = MAUS_OK;
  MausCommandContextV1 context(uint32_t source = MAUS_SOURCE_CONTROL) const {
    return {identity.edit_revision, 0, source, 0};
  }
  MausResult command(uint32_t kind, const MausViewportCommandV1& value) {
    check(kind == MAUS_COMMAND_VIEWPORT, "width acknowledgement is a viewport command");
    replies.push_back(value);
    reply_identities.push_back(identity);
    return command_result;
  }
  void apply() {
    auto *timeline = &surface;
    switch (MAUS_UPDATE_VIEWPORT) {
#include "host_viewport.inc"
    }
  }
};
struct TimelineSource {
  bool accessibility_ = true, accessibility_focus_ = false, editable_ = true;
  uint64_t focused_ = UINT64_MAX, gesture_ = 0, next_gesture_ = 1;
  std::optional<MausVisibleEventV1> focus_event_;
  std::vector<AccessibilityItem> accessible_items_;
  std::unordered_map<uint64_t, size_t> accessible_slots_;
  MausStateV1 state_{};
  MausViewportV1 view_{0, 10000, 10, 1000, 0};
  HWND hwnd_ = fake_window(1), parent_ = fake_window(4);
  int width_ = 1000;
  std::vector<uint32_t> commands;
  double x(uint64_t value) const { return static_cast<double>(value); }
  double scale(double value) const { return value; }
  int dip(int value) const { return value; }
  bool editable() const { return editable_; }
  void cancel() { gesture_ = 0; }
  MausCommandContextV1 context() const { return {}; }
  template<class T> void emit(uint32_t kind, const T&) { commands.push_back(kind); }
#include "timeline_cache.inc"
#include "timeline_key.inc"
};
struct OverlaySource {
  bool windows_ = true;
  MausOverlayV1 config_{};
  uint64_t accessible_focus_ = UINT64_MAX;
  std::vector<AccessibilityItem> accessible_items_;
  struct Point { double x, y; };
  Point point(const MausVisibleEventV1&) const { return {0, 0}; }
  float scale() const { return 1; }
#include "overlay_cache.inc"
};
constexpr UINT ACCEPT = 1, CANCEL = 2, SAVE = 3, DISCARD = 4;
struct DialogSource;
struct HostSource {
  // This is a token referenced by a previously queued DIALOG_CHANGE reply.
  bool queued_blob_alive = true;
  void release_owner(uint64_t) { queued_blob_alive = false; }
};
struct ManagerSource {
  std::vector<uint32_t> results;
  void reply(DialogSource&, uint32_t kind, uint32_t result) {
    check(kind == MAUS_COMMAND_DIALOG_RESULT, "cancel uses result command");
    results.push_back(result);
  }
};
struct DialogSource {
  HostSource *host;
  ManagerSource *manager;
  MausDialogV1 spec{};
  bool valid = true;
  uint64_t validated = 0;
};
int dialog_close(DialogSource& dialog, UINT message) {
  auto *d = &dialog;
  const HWND window = fake_window(5);
#include "dialog_close.inc"
  return -1;
}
int dialog_cancel(DialogSource& dialog, UINT id) {
  auto *d = &dialog;
  const HWND window = fake_window(5);
#include "dialog_cancel.inc"
  return -1;
}
MausVisibleEventV1 event(uint64_t index, uint32_t flags = 0) {
  return {index, index, .5, .5, MAUS_CLICK, MAUS_LEFT, 0, flags};
}
template<class Source> void cache_contract(Source& source) {
  for (uint64_t index = 0; index < 4096; ++index)
    source.accessible_event(event(index));
  source.accessible_event(event(5000, MAUS_EVENT_SELECTED | MAUS_EVENT_FOCUSED));
  source.accessible_event(event(5001, MAUS_EVENT_SELECTED));
  auto contains = [&](uint64_t index) {
    return std::any_of(source.accessible_items_.begin(), source.accessible_items_.end(),
        [&](const auto& item) { return item.event.event_index == index; });
  };
  check(source.accessible_items_.size() == 4096, "cache remains bounded");
  check(contains(5000), "later selection must not evict a retained focused selection");
  check(contains(5001), "both selected nodes displace unselected fillers");
  for (uint64_t index = 6000; index < 10100; ++index)
    source.accessible_event(event(index, MAUS_EVENT_SELECTED));
  check(contains(5000), "selection overflow must preserve the focused event");
  check(source.accessible_items_.size() == 4096, "selection overflow remains bounded");
}

inline DWORD inert_thread() { return 10; }
#define GetCurrentThreadId inert_thread
bool registry_locked = false;
namespace inert_std {
using std::mutex;
using std::vector;
template<class Mutex> struct lock_guard {
  explicit lock_guard(Mutex&) { registry_locked = true; }
  ~lock_guard() { registry_locked = false; }
};
}
struct OwnerThread {
  DWORD value = inert_thread();
  operator DWORD() const {
    check(value == inert_thread() || registry_locked,
          "foreign host ownership must never be read after registry unlock");
    return value;
  }
  OwnerThread& operator=(DWORD next) { value = next; return *this; }
};
struct Host {
  OwnerThread owner;
  std::function<void()> route = [] {};
  bool keyboard(MSG&) { route(); return false; }
};
std::mutex registry_mutex;
std::unordered_set<Host*> hosts;
std::vector<Host*> owner_snapshot() {
#define std inert_std
#include "host_snapshot.inc"
#undef std
  return snapshot;
}
void route_snapshot(const std::vector<Host*>& snapshot) {
  MSG message{};
#define std inert_std
#include "host_routing.inc"
#undef std
}

int construction_stage = 0, class_count = 0, window_count = 0, provider_count = 0;
inline HMODULE inert_module(const wchar_t*) { return reinterpret_cast<HMODULE>(1); }
inline HCURSOR inert_cursor(HINSTANCE, const wchar_t*) { return nullptr; }
inline ATOM inert_register(const WNDCLASSEXW*) {
  if (construction_stage == 1) return 0;
  ++class_count;
  return 1;
}
template<class... Args> HWND inert_create(Args...) {
  if (construction_stage == 2) return nullptr;
  ++window_count;
  return fake_window(11);
}
inline BOOL inert_destroy(HWND window) {
  if (window == fake_window(11)) --window_count;
  return TRUE;
}
inline BOOL inert_unregister(const wchar_t*, HINSTANCE) { --class_count; return TRUE; }
#define GetModuleHandleW inert_module
#define LoadCursorW inert_cursor
#define RegisterClassExW inert_register
#define CreateWindowExW inert_create
#define DestroyWindow inert_destroy
#define UnregisterClassW inert_unregister
void native_check(BOOL okay, const wchar_t* text) { require(okay != FALSE, text); }
struct ConstructorProvider {
  ConstructorProvider() { ++provider_count; }
  ~ConstructorProvider() { --provider_count; }
  void close() {}
};
template<class... Args> std::unique_ptr<ConstructorProvider> inert_accessibility(Args...) {
  if (construction_stage == 3) throw std::runtime_error("accessibility allocation failed");
  return std::make_unique<ConstructorProvider>();
}
#define create_accessibility inert_accessibility
struct ConstructorBase { virtual ~ConstructorBase() = default; };
struct ConstructorSource : ConstructorBase {
  HWND parent_ = nullptr, hwnd_ = nullptr;
  CommandSink sink_;
  FailureSink failure_;
  MausSurfaceReceiptV1 receipt_{};
  std::wstring class_;
  ATOM atom_ = 0;
  uint64_t focused_ = UINT64_MAX;
  bool accessibility_focus_ = false;
  std::optional<MausVisibleEventV1> focus_event_;
  std::vector<AccessibilityItem> accessible_items_;
  std::unique_ptr<ConstructorProvider> accessibility_;
  static LRESULT CALLBACK procedure(HWND, UINT, WPARAM, LPARAM) { return 0; }
  void allocate() {
    if (construction_stage == 4) throw std::runtime_error("raster allocation failed");
  }
  void publish_accessibility(bool) {}
  void repaint() {}
  void cancel() {}
#define NativeTimeline ConstructorSource
#include "timeline_constructor.inc"
#undef NativeTimeline
};
#undef create_accessibility

bool picker_dialog_destroyed = false;
int picker_text_writes = 0;
std::function<void()> picker_callback;
BOOL inert_picker(OPENFILENAMEW* request) {
  const auto first_filter_unit = request->lpstrFilter[0];
  picker_callback();
  check(request->lpstrFilter[0] == first_filter_unit,
        "chooser filter storage remains valid throughout nested dispatch");
  return TRUE;
}
DWORD inert_picker_error() { return 0; }
std::wstring control_text(HWND) { return L"C:\\session.maus.json"; }
namespace reply_std {
template<class T> struct vector : std::vector<T> {
  void push_back(const T& value) {
    if constexpr (std::is_same_v<T, uint64_t>)
      if (this->size() == this->capacity()) throw std::bad_alloc();
    std::vector<T>::push_back(value);
  }
};
}
LRESULT inert_dialog_message(HWND, UINT, WPARAM, LPARAM) { return 0; }
struct ReplySource {
  struct Builder {
    std::vector<uint8_t> bytes;
    explicit Builder(size_t count) : bytes(count) {}
    template<class T> MausArrayV1 array(const T& fields) const {
      return {0, static_cast<uint32_t>(fields.size()), sizeof(MausDialogFieldV1), 0};
    }
    void set(const MausDialogReplyV1&) {}
  };
  struct Field {
    MausDialogFieldV1 spec{};
    bool changed = false;
    HWND input = nullptr;
    std::vector<std::pair<uint64_t, std::wstring>> choices;
  };
  struct Dialog {
    MausDialogV1 spec{};
    ViewIdentity identity{};
    std::vector<Field> fields;
  };
  struct Host {
    uint64_t next = 1;
    std::unordered_map<uint64_t, std::vector<uint8_t>> blobs;
    uint64_t make_blob(uint64_t, uint64_t, uint32_t, std::vector<uint8_t> bytes) {
      const auto token = next++;
      blobs.emplace(token, std::move(bytes));
      return token;
    }
    MausResult enqueue(ViewIdentity, uint32_t, const void*, uint32_t) {
      return MAUS_E_CAPACITY;
    }
  } host_;
#define std reply_std
#define SendMessageW inert_dialog_message
#include "dialog_reply.inc"
#undef SendMessageW
#undef std
};
void set_text(HWND, const std::wstring&) { ++picker_text_writes; }
BOOL inert_window_text(HWND, const wchar_t*) { ++picker_text_writes; return TRUE; }
#define SetWindowTextW inert_window_text
#define GetOpenFileNameW inert_picker
#define GetSaveFileNameW inert_picker
#define CommDlgExtendedError inert_picker_error
struct PickerSource;
struct Dialog {
  MausDialogV1 spec{};
  HWND window = fake_window(12), explanation = fake_window(14);
  PickerSource *manager = nullptr;
  bool constructing = false, closed = false;
  struct Field { HWND input = fake_window(13); };
  std::vector<Field> fields{{}};
  std::vector<wchar_t> filters;
  ~Dialog() { picker_dialog_destroyed = true; }
};
struct DialogManagerBase { virtual void close(uint64_t) = 0; };
struct PickerSource : DialogManagerBase {
  HostSource host_;
#include "dialog_storage.inc"
#include "dialog_browse.inc"
#include "dialog_manager_close.inc"
  void dispatch(Dialog* d) {
#include "dialog_dispatch_lifetime.inc"
    try { browse(*d); }
    catch (...) {
      check(!picker_dialog_destroyed,
            "dialog storage must survive unwinding into the outer procedure catch");
      struct { std::wstring message; } error{L"chooser failure"};
#include "dialog_dispatch_error.inc"
    }
  }
};

void validate_event(const MausVisibleEventV1&) {}
bool valid_event(const MausVisibleEventV1&) { return true; }
struct TimelineValidationBase {
  virtual void validate_batch(ViewIdentity, const MausEventBatchV1&,
      const std::vector<MausVisibleEventV1>&, bool) const = 0;
};
struct TimelineTransactionSource : TimelineValidationBase {
  ViewIdentity id_{1, 1, 1};
  bool active_ = false, failed_ = false, append_ = false, capture_ = false, has_last_ = false;
  uint64_t sequence_ = 0, consumed_ = 0, total_ = 0, source_count_ = 0,
      duration_ = 0, last_index_ = 0, last_time_ = 0, capture_watermark_ = 0;
  uint32_t targets_ = 0;
#include "timeline_validate.inc"
  void begin(const MausEventBatchV1& batch) {
    const bool append = false, capture = false;
#include "timeline_begin.inc"
    active_ = true;
  }
};
struct OverlayValidationBase {
  virtual MausResult validate_batch(ViewIdentity, const MausEventBatchV1&,
      const MausVisibleEventV1*, bool) const noexcept = 0;
};
struct OverlayTransactionSource : OverlayValidationBase {
  ViewIdentity identity_{1, 1, 1};
  bool configured_ = true, pixels_ = true, transaction_ = false, failed_ = false,
      tx_capture_ = false, tx_append_ = false, has_index_ = false;
  uint64_t sequence_ = 0, consumed_ = 0, total_ = 0, source_count_ = 0,
      duration_ = 0, last_index_ = 0, last_time_ = 0, capture_watermark_ = 0;
  uint32_t tx_targets_ = 0;
  MausResult check_thread() const { return MAUS_OK; }
#include "overlay_validate.inc"
  void begin(const MausEventBatchV1& batch) {
    const bool append = false, capture = false;
    const uint32_t targets = batch.flags & 48u;
#include "overlay_begin.inc"
  }
};
void transaction_contract(bool overlay, bool count_changed) {
  MausEventBatchV1 batch{};
  batch.edit_revision = 1;
  batch.batch_sequence = 1;
  batch.transaction_event_count = 1;
  batch.source_event_count = 10;
  batch.duration_ms = 1000;
  batch.first_source_index = 9;
  batch.flags = MAUS_BATCH_FIRST | (overlay ? MAUS_BATCH_OVERLAY : MAUS_BATCH_TIMELINE);
  batch.events = {0, 1, sizeof(MausVisibleEventV1), 0};
  const std::vector<MausVisibleEventV1> events{event(9)};
  const auto last = [&] {
    batch.flags &= ~MAUS_BATCH_FIRST;
    batch.flags |= MAUS_BATCH_LAST;
    batch.chunk_offset = 1;
    batch.events.count = 0;
  };
  const auto invalidate_metadata = [&] {
    if (count_changed) batch.source_event_count = 1;
    else batch.duration_ms = 0;
  };
  if (overlay) {
    OverlayTransactionSource source;
    check(source.validate_batch(source.identity_, batch, events.data(), false) == MAUS_OK,
          "first overlay chunk is valid");
    source.begin(batch);
    source.consumed_ = 1;
    source.has_index_ = true;
    source.last_index_ = 9;
    last();
    check(source.validate_batch(source.identity_, batch, nullptr, false) == MAUS_OK,
          "overlay accepts matching final transaction metadata");
    invalidate_metadata();
    check(source.validate_batch(source.identity_, batch, nullptr, false) != MAUS_OK,
          "overlay must reject changed transaction metadata before raster mutation");
  } else {
    TimelineTransactionSource source;
    source.validate_batch(source.id_, batch, events, false);
    source.begin(batch);
    source.consumed_ = 1;
    source.has_last_ = true;
    source.last_index_ = 9;
    last();
    source.validate_batch(source.id_, batch, {}, false);
    invalidate_metadata();
    bool rejected = false;
    try { source.validate_batch(source.id_, batch, {}, false); }
    catch (const std::exception&) { rejected = true; }
    check(rejected, "timeline must reject changed transaction metadata before raster mutation");
  }
}
namespace accessibility_probe {
bool reject_text_copy = false, reject_items_copy = false;
int text_copies_until_failure = 0;
void copy_text() {
  if (reject_text_copy ||
      (text_copies_until_failure > 0 && --text_copies_until_failure == 0))
    throw std::bad_alloc();
}
struct Text : std::wstring {
  using std::wstring::wstring;
  using std::wstring::operator=;
  Text() = default;
  Text(const std::wstring& other) {
    copy_text();
    std::wstring::operator=(other);
  }
  Text(const Text& other) : Text(static_cast<const std::wstring&>(other)) {}
  Text& operator=(const Text& other) {
    copy_text();
    std::wstring::operator=(other);
    return *this;
  }
};
template<class T> struct Items : std::vector<T> {
  using std::vector<T>::vector;
  Items() = default;
  Items(const Items& other) {
    if (reject_items_copy) throw std::bad_alloc();
    std::vector<T>::operator=(other);
  }
  Items& operator=(const Items& other) {
    if (reject_items_copy) throw std::bad_alloc();
    std::vector<T>::operator=(other);
    return *this;
  }
};
namespace aliases {
using std::mutex;
using std::unique_lock;
using std::lock_guard;
using std::shared_ptr;
using std::find_if;
using std::unordered_set;
using std::length_error;
using std::invalid_argument;
using std::to_wstring;
using wstring = Text;
template<class T> using vector = Items<T>;
}
struct Cache {
  std::mutex mutex;
  HWND window = fake_window(55);
  DWORD thread = inert_thread();
  bool alive = true, committed = true, enabled = true, focused = false, visible = false;
  ViewIdentity identity{1, 1, 1};
  MausStateV1 state{};
  RECT bounds{};
  Text name, help;
  Items<AccessibilityItem> items;
  uint64_t focused_index = UINT64_MAX;
};
BOOL rectangle(HWND, RECT* out) { *out = {0, 0, 100, 100}; return TRUE; }
HWND focus() { return fake_window(55); }
BOOL visible(HWND) { return TRUE; }
constexpr size_t MAX_ITEMS = 4096;
struct UpdateBase {
  virtual void update(ViewIdentity, const MausStateV1&, const Text&, const Text&,
                      const Items<AccessibilityItem>&, bool, uint64_t) = 0;
};
struct UpdateSource : UpdateBase {
  std::shared_ptr<Cache> cache_ = std::make_shared<Cache>();
  void owner() const {}
  void notify(bool, bool, bool) {}
#define std aliases
#define GetWindowRect rectangle
#define GetFocus focus
#define IsWindowVisible visible
#include "accessibility_update.inc"
#undef IsWindowVisible
#undef GetFocus
#undef GetWindowRect
#undef std
};
struct Snapshot {
  Text name, help;
  bool enabled = true, focused = false, visible = true;
  RECT bounds{};
};
void initialize(VARIANT* out) { *out = {}; }
HRESULT string_value(const Text&, BSTR* out) { *out = nullptr; return S_OK; }
struct PropertyBase {
  virtual HRESULT STDMETHODCALLTYPE GetPropertyValue(PROPERTYID, VARIANT*) = 0;
};
struct PropertySource : PropertyBase {
  uint64_t index_ = 0;
  bool root() const { return false; }
  HRESULT read(Snapshot& out) {
    out.name = L"Accessible event name longer than inline string storage";
    out.help = L"Accessible event help longer than inline string storage";
    return S_OK;
  }
#define std aliases
#define VariantInit initialize
#include "accessibility_property.inc"
#undef VariantInit
#undef std
};
int live_providers = 0;
struct NoticeProvider {
  NoticeProvider(std::shared_ptr<Cache>, ViewIdentity, uint64_t index) {
    if (index != UINT64_MAX) throw std::bad_alloc();
    ++live_providers;
  }
  ~NoticeProvider() { --live_providers; }
  void Release() { delete this; }
};
BOOL listening() { return TRUE; }
template<class... Args> HRESULT raise_event(Args...) { return S_OK; }
struct NotifySource {
  std::shared_ptr<Cache> cache_ = std::make_shared<Cache>();
#define Provider NoticeProvider
#define UiaClientsAreListening listening
#define UiaRaiseStructureChangedEvent raise_event
#define UiaRaiseAutomationEvent raise_event
#include "accessibility_notify.inc"
#undef UiaRaiseAutomationEvent
#undef UiaRaiseStructureChangedEvent
#undef UiaClientsAreListening
#undef Provider
};
std::mutex description_registry_mutex;
std::unordered_map<HWND, std::weak_ptr<Cache>> description_registry;
BOOL not_listening() { return FALSE; }
HRESULT clear_variant(VARIANT* value) { *value = {}; return S_OK; }
#define std aliases
#define surfaces description_registry
#define surfaces_mutex description_registry_mutex
#define Provider NoticeProvider
#define UiaClientsAreListening not_listening
#define UiaRaiseAutomationPropertyChangedEvent raise_event
#define VariantClear clear_variant
#include "accessibility_describe.inc"
#undef VariantClear
#undef UiaRaiseAutomationPropertyChangedEvent
#undef UiaClientsAreListening
#undef Provider
#undef surfaces_mutex
#undef surfaces
#undef std
void update_contract(bool items_failure) {
  UpdateSource source;
  const Text name(L"Old surface"), help(L"Old help"), next_name(L"New surface");
  Items<AccessibilityItem> previous(1), next(1);
  previous[0].event.event_index = 2;
  next[0].event.event_index = 0;
  MausStateV1 state{};
  state.event_count = 3;
  source.update({1, 1, 1}, state, name, help, previous, true, UINT64_MAX);
  state.event_count = 1;
  reject_text_copy = !items_failure;
  reject_items_copy = items_failure;
  bool rejected = false;
  try { source.update({2, 1, 1}, state, next_name, help, next, true, UINT64_MAX); }
  catch (const std::bad_alloc&) { rejected = true; }
  reject_text_copy = reject_items_copy = false;
  check(rejected, "snapshot copy allocation failure is exercised");
  check(source.cache_->identity == ViewIdentity{1, 1, 1} &&
            source.cache_->state.event_count == 3 && source.cache_->name == name &&
            source.cache_->items[0].event.event_index == 2 && source.cache_->committed,
        "failed accessibility publication must preserve the complete previous identity and snapshot");
  source.update({2, 1, 1}, state, next_name, help, next, true, UINT64_MAX);
  check(source.cache_->identity == ViewIdentity{2, 1, 1} &&
            source.cache_->state.event_count == 1 && source.cache_->name == next_name &&
            source.cache_->items[0].event.event_index == 0 && source.cache_->enabled,
        "retry publishes the complete replacement after allocation recovers");
}
} // namespace accessibility_probe
namespace accessibility_queue_probe {
#include "accessibility_cache.inc"
bool post_ok = true;
int posted = 0;
BOOL post(HWND, UINT, WPARAM, LPARAM) { ++posted; return post_ok; }
DWORD post_error() { return ERROR_NOT_ENOUGH_MEMORY; }
HWND current_focus() { return focus_target; }
#define PostMessageW post
#define GetLastError post_error
#include "accessibility_queries.inc"
#undef GetLastError
#undef PostMessageW
struct QueueProvider {
  QueueProvider(std::shared_ptr<Cache>, ViewIdentity, uint64_t) {}
  void Release() { delete this; }
};
LRESULT return_provider(HWND, WPARAM, LPARAM, QueueProvider*) { return 0; }
struct SurfaceBase {
  virtual bool handle_message(HWND, UINT, WPARAM, LPARAM, LRESULT&) = 0;
  virtual void close() noexcept = 0;
};
struct Surface : SurfaceBase {
  std::shared_ptr<Cache> cache_ = std::make_shared<Cache>();
  void owner() const {}
  void notify(bool, bool, bool) {}
#define Provider QueueProvider
#define UiaReturnRawElementProvider return_provider
#define GetFocus current_focus
#include "accessibility_drain.inc"
#undef GetFocus
#undef UiaReturnRawElementProvider
#undef Provider
#include "accessibility_close.inc"
  void drain() {
    LRESULT result = -1;
    check(handle_message(cache_->owner, DRAIN,
              reinterpret_cast<WPARAM>(cache_.get()), 0, result) && result == 0,
          "owner message drains only its matching cache mailbox");
  }
};
void contract() {
  Surface surface;
  auto cache = surface.cache_;
  cache->owner = fake_window(81);
  cache->window = fake_window(82);
  cache->identity = {3, 4, 5};
  cache->committed = cache->enabled = true;
  AccessibilityItem item;
  item.event.event_index = 7;
  cache->items.push_back(item);
  surfaces[cache->window] = cache;
  std::vector<uint32_t> commands;
  std::vector<uint64_t> focused;
  cache->sink = [&](ViewIdentity identity, uint32_t kind, const void* bytes, uint32_t) {
    check(identity == cache->identity, "owner dispatch preserves source identity");
    const auto& context = *static_cast<const MausCommandContextV1*>(bytes);
    check(context.edit_revision == identity.edit_revision &&
              context.source == MAUS_SOURCE_ACCESSIBILITY,
          "accessibility command context remains exact");
    commands.push_back(kind);
    return MAUS_OK;
  };
  cache->focus = [&](uint64_t index) { focused.push_back(index); };
  check(enqueue(cache, {cache->identity, 7, MAUS_SELECT_REPLACE, true}) == S_OK &&
            commands.empty(), "caller only queues an invoke");
  surface.drain();
  check(commands == std::vector<uint32_t>{MAUS_COMMAND_SELECT, MAUS_COMMAND_PROPERTIES},
        "owner selects exact source node before invoking properties");
  commands.clear();
  check(enqueue(cache, {cache->identity, 7, 0, false, true}) == S_OK, "focus queues");
  surface.drain();
  check(commands.empty() && focused == std::vector<uint64_t>{7} &&
            focus_target == cache->window, "focus remains separate from selection");
  check(enqueue(cache, {cache->identity, 7, MAUS_SELECT_ADD}) == S_OK, "selection queues");
  const auto old = cache->identity;
  ++cache->identity.view_revision;
  surface.drain();
  check(commands.empty(), "source revision invalidates pending selection before dispatch");
  Snapshot snapshot_value;
  check(snapshot(cache, old, 7, snapshot_value) == UIA_E_ELEMENTNOTAVAILABLE,
        "old child provider cannot read a replacement view");
  check(enqueue(cache, {cache->identity, 8, MAUS_SELECT_ADD}) == UIA_E_ELEMENTNOTAVAILABLE,
        "unrepresented child cannot enqueue actions");
  cache->enabled = false;
  check(enqueue(cache, {cache->identity, 7, MAUS_SELECT_ADD}) == UIA_E_ELEMENTNOTENABLED,
        "disabled views reject new mutation requests");
  cache->enabled = true;
  post_ok = false;
  check(FAILED(enqueue(cache, {cache->identity, 7, MAUS_SELECT_ADD})) && cache->queue.empty(),
        "failed wake post rolls back its request");
  post_ok = true;
  for (size_t i = 0; i < MAX_COMMANDS; ++i)
    check(enqueue(cache, {cache->identity, 7, MAUS_SELECT_ADD}) == S_OK, "mailbox capacity");
  check(enqueue(cache, {cache->identity, 7, MAUS_SELECT_ADD}) == HRESULT_FROM_WIN32(ERROR_BUSY),
        "mailbox rejects overflow without discarding earlier requests");
  surface.close();
  check(!cache->alive && cache->queue.empty() && cache->items.empty() && !cache->sink &&
            !cache->focus && !surfaces.count(cache->window),
        "detach releases mailbox, registry and callback ownership");
  surface.drain();
  check(commands.empty() && snapshot(cache, old, UINT64_MAX, snapshot_value) ==
            UIA_E_ELEMENTNOTAVAILABLE, "retained cache after detach cannot read or dispatch");
}
} // namespace accessibility_queue_probe
} // namespace
int main(int argc, char** argv) {
  try {
    check(argc == 2, "one scenario required");
    const std::string scenario = argv[1];
    if (scenario == "dialog-close" || scenario == "dialog-cancel") {
      HostSource host;
      ManagerSource manager;
      DialogSource dialog{&host, &manager};
      if (scenario == "dialog-close") dialog_close(dialog, WM_CLOSE);
      else dialog_cancel(dialog, CANCEL);
      check(manager.results == std::vector<uint32_t>{MAUS_DIALOG_CANCEL},
            "cancel is queued exactly once");
      check(host.queued_blob_alive, "Cancel must retain blobs belonging to queued changes");
      host.release_owner(dialog.spec.dialog_id);
      check(!host.queued_blob_alive, "owner close reclaims retained blobs after drain");
    } else if (scenario == "timeline-cache") {
      TimelineSource timeline;
      cache_contract(timeline);
    } else if (scenario == "overlay-cache") {
      OverlaySource overlay;
      overlay.config_.flags = MAUS_OVERLAY_EDITING;
      cache_contract(overlay);
    } else if (scenario == "busy-tab") {
      TimelineSource timeline;
      timeline.editable_ = false;
      for (bool previous : {false, true}) {
        focus_target = nullptr;
        timeline.key(VK_TAB, false, previous);
        check(focus_target == fake_window(previous ? 3 : 2),
              "Tab must leave a timeline while its event navigation is unavailable");
        check(timeline.commands.empty(), "busy Tab must not enqueue document navigation");
      }
      timeline.key(VK_RIGHT, true, false);
      check(timeline.commands.empty(), "busy arrow must remain non-editing");
      timeline.editable_ = true;
      focus_target = nullptr;
      timeline.key(VK_TAB, false, false);
      check(focus_target == nullptr, "editable Tab retains source navigation semantics");
      check(timeline.commands == std::vector<uint32_t>{MAUS_COMMAND_NAVIGATE},
            "editable Tab traverses the source");
    } else if (scenario == "host-snapshot") {
      Host owner, foreign;
      foreign.owner = owner.owner + 1;
      hosts = {&owner, &foreign};
      check(owner_snapshot() == std::vector<Host*>{&owner},
            "owner routing must not retain foreign-thread hosts after registry unlock");
      hosts.clear();
    } else if (scenario == "host-snapshot-replacement") {
      Host first, later;
      int routed = 0;
      hosts = {&first, &later};
      first.route = [&] {
        ++routed;
        // Deterministic identity replacement at the same address: nested
        // routing deletes the old owner, then a foreign owner occupies its slot.
        hosts.erase(&later);
        later.owner = inert_thread() + 1;
        hosts.insert(&later);
      };
      later.route = [&] { ++routed; };
      route_snapshot({&first, &later});
      check(routed == 1, "nested replacement must not route a foreign-thread host");
      hosts.clear();
    } else if (scenario == "host-pick-result") {
      PickResultSource source;
      for (MausResult result : {MAUS_OK, MAUS_E_STALE, MAUS_E_ARGUMENT, MAUS_E_CAPACITY,
                               MAUS_E_NATIVE}) {
        source.surface.result = result;
        MausResult observed = MAUS_OK;
        try { source.apply(); }
        catch (const Error& error) { observed = error.result; }
        check(observed == result,
              "host must preserve overlay failures instead of calling every failure stale");
      }
    } else if (scenario == "host-viewport") {
      ViewportSource source;
      source.apply();
      check(source.replies.size() == 1, "native must acknowledge its accepted content width");
      const auto& reply = source.replies.front();
      check(source.reply_identities.front() == source.identity &&
                reply.context.edit_revision == source.identity.edit_revision &&
                reply.context.source == MAUS_SOURCE_SYSTEM &&
                reply.viewport.physical_width == 5216 &&
                reply.viewport.start_ms == source.body.requested.start_ms &&
                reply.viewport.span_ms == source.body.requested.span_ms,
            "accepted width carries the current identity and preserves viewport intent");
      source.body.requested = reply.viewport;
      source.replies.clear();
      source.apply();
      check(source.replies.empty(), "equal accepted width must not cause an echo loop");
      source.body.requested.physical_width = 1;
      source.command_result = MAUS_E_CAPACITY;
      MausResult observed = MAUS_OK;
      try { source.apply(); }
      catch (const Error& error) { observed = error.result; }
      check(observed == MAUS_E_CAPACITY, "width acknowledgement queue failure must surface");
    } else if (scenario == "timeline-constructor") {
      for (int stage : {1, 2, 3, 4, 0}) {
        construction_stage = stage;
        class_count = window_count = provider_count = 0;
        bool rejected = false;
        try { ConstructorSource source(nullptr, {}, {}, true); }
        catch (const std::exception&) { rejected = true; }
        check(rejected == (stage != 0), "constructor failure stage is exercised");
        check(class_count == 0 && window_count == 0 && provider_count == 0,
              "failed timeline construction must release every acquired resource");
      }
    } else if (scenario == "dialog-picker" || scenario == "dialog-picker-exception") {
      PickerSource manager;
      using Pointer = decltype(manager.dialogs_)::mapped_type;
      manager.dialogs_.emplace(1, Pointer(new Dialog));
      auto& dialog = *manager.dialogs_.at(1);
      dialog.manager = &manager;
      dialog.spec.dialog_id = 1;
      dialog.spec.kind = MAUS_DIALOG_OPEN_FILE;
      dialog.filters = {L'M', L'a', L'u', L's', 0, L'*', 0, 0};
      picker_callback = [&] {
        manager.close(1);
        check(!picker_dialog_destroyed,
              "dialog storage must survive close during the nested native chooser");
        if (scenario == "dialog-picker-exception")
          throw std::runtime_error("chooser failure after nested close");
      };
      if (scenario == "dialog-picker-exception") manager.dispatch(&dialog);
      else manager.browse(dialog);
      check(picker_dialog_destroyed, "closed dialog storage is released after chooser return");
      check(picker_text_writes == 0, "closed chooser must not write into its old input HWND");
    } else if (scenario == "dialog-token-retain") {
      for (int stage : {0, 1, 2}) {
        TokenRetentionSource source;
        source.field.spec.value.kind = MAUS_VALUE_TEXT_TOKEN;
        source.field.spec.value.data.u64 = 42;
        source.dialog.tokens.reject = stage == 1;
        source.host_.reject_lookup = stage == 2;
        bool rejected = false;
        try { source.retain(); }
        catch (const std::bad_alloc&) { rejected = true; }
        catch (const Error&) { rejected = true; }
        check(rejected == (stage != 0), "retention allocation and lookup failures are exercised");
        check(source.token_blob.references == source.dialog.tokens.size() + 1,
              "failed token tracking must not leave an untracked retained blob reference");
        // Show rollback releases tracked native references; Python releases its
        // upload reference after the failed call. Neither can see untracked refs.
        source.token_blob.references -= static_cast<uint32_t>(source.dialog.tokens.size());
        --source.token_blob.references;
        check(source.token_blob.references == 0, "rollback can release every reference");
      }
    } else if (scenario == "dialog-reply-token-rollback") {
      ReplySource source;
      ReplySource::Dialog dialog;
      dialog.fields.resize(2);
      for (auto& field : dialog.fields) field.spec.value.kind = MAUS_VALUE_TEXT_TOKEN;
      MausResult observed = MAUS_OK;
      try { source.reply(dialog, MAUS_COMMAND_DIALOG_CHANGE, MAUS_DIALOG_ACCEPT); }
      catch (const Error& error) { observed = error.result; }
      catch (const std::exception&) {}
      check(source.host_.blobs.empty(),
            "failed reply token tracking or submission must reclaim every created blob");
      check(observed == MAUS_E_CAPACITY,
            "reserved token tracking reaches the injected queue submission failure");
    } else if (scenario == "dialog-numbers") {
      for (double number : {0.0, -0.0, 0.12345678901234567,
                            std::numeric_limits<double>::max(),
                            std::numeric_limits<double>::min(),
                            std::numeric_limits<double>::denorm_min()}) {
        MausValueV1 value{};
        value.kind = MAUS_VALUE_F64;
        value.data.f64 = number;
        const auto decoded = parse_number(value_number(value), value.kind);
        check(decoded.data.f64 == number &&
                  std::signbit(decoded.data.f64) == std::signbit(number),
              "dialog finite doubles round-trip exactly including signed zero");
      }
      MausValueV1 value{};
      value.kind = MAUS_VALUE_U64;
      value.data.u64 = UINT64_MAX;
      check(parse_number(value_number(value), value.kind).data.u64 == UINT64_MAX,
            "unsigned64 maximum is exact");
      value.kind = MAUS_VALUE_I64;
      value.data.i64 = INT64_MIN;
      check(parse_number(value_number(value), value.kind).data.i64 == INT64_MIN,
            "signed64 minimum is exact");
    } else if (scenario == "dialog-list-codec") {
      const std::vector<std::wstring> values{
          L"", L" duplicate ", L" duplicate ", L"line\r\nquote\"\\", L"\xd800",
          std::wstring(100000, L'\xd83c')};
      check(decode_list(encode_list(values)) == values,
            "dialog list editor retains duplicates, empty entries, escapes and UTF16 units");
    } else if (scenario == "timeline-duration" || scenario == "timeline-source-count" ||
               scenario == "overlay-duration" || scenario == "overlay-source-count") {
      transaction_contract(scenario.find("overlay") == 0,
                           scenario.find("source-count") != std::string::npos);
    } else if (scenario == "accessibility-update-text" || scenario == "accessibility-update-items") {
      accessibility_probe::update_contract(scenario == "accessibility-update-items");
    } else if (scenario == "accessibility-property-failure") {
      accessibility_probe::PropertySource source;
      VARIANT value{};
      accessibility_probe::reject_text_copy = true;
      HRESULT result = S_OK;
      bool escaped = false;
      try { result = source.GetPropertyValue(UIA_NamePropertyId, &value); }
      catch (...) { escaped = true; }
      accessibility_probe::reject_text_copy = false;
      check(!escaped && result == E_OUTOFMEMORY && value.vt == VT_EMPTY,
            "property allocation failure must return HRESULT without crossing COM boundary");
    } else if (scenario == "accessibility-notify-failure") {
      accessibility_probe::NotifySource source;
      source.cache_->focused = true;
      source.cache_->focused_index = 1;
      source.notify(true, true, true);
      check(accessibility_probe::live_providers == 0,
            "focused-child allocation failure must release the notification root provider");
    } else if (scenario == "accessibility-request-lifetime") {
      accessibility_queue_probe::contract();
    } else if (scenario == "accessibility-description-failure") {
      using namespace accessibility_probe;
      auto cache = std::make_shared<Cache>();
      cache->name = L"Old name";
      cache->help = L"Old help";
      description_registry[cache->window] = cache;
      const Text description(L"New name"), help(L"New help");
      text_copies_until_failure = 4;
      const auto result = describe_accessibility(cache->window, UINT64_MAX, description, help);
      text_copies_until_failure = 0;
      check(result == E_OUTOFMEMORY && cache->name == L"Old name" && cache->help == L"Old help",
            "failed contextual description must preserve both committed text fields");
      check(describe_accessibility(cache->window, UINT64_MAX, description, help) == S_OK &&
                cache->name == description && cache->help == help,
            "contextual root description retry publishes both new text fields");
      cache->items.resize(1);
      cache->items[0].event.event_index = 7;
      check(describe_accessibility(cache->window, 7, description, help) == S_OK &&
                cache->items[0].name == description && cache->items[0].help == help,
            "represented child descriptions retain the same publication behavior");
      description_registry.clear();
    } else throw std::runtime_error("unknown scenario");
    std::cout << scenario << ": source contract passed; no native windows or input\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
