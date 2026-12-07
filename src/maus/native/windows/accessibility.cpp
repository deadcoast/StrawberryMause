#include "accessibility.h"
#include <initguid.h>
#include <oleacc.h>
#include <UIAutomation.h>
#include <algorithm>
#include <atomic>
#include <deque>
#include <mutex>
#include <stdexcept>
#include <unordered_set>
#include <unordered_map>

namespace maus::nativewin {
namespace {
constexpr UINT DRAIN = WM_APP + 93;
constexpr size_t MAX_ITEMS = 4096, MAX_COMMANDS = 64;
struct Request {
  ViewIdentity identity;
  uint64_t index;
  uint32_t mode;
  bool invoke = false, focus = false;
};
struct Cache {
  std::mutex mutex;
  HWND owner = nullptr, window = nullptr;
  DWORD thread = GetCurrentThreadId();
  uint32_t kind = 0;
  bool alive = true, committed = false, enabled = false, focused = false;
  bool visible = false;
  ViewIdentity identity;
  uint64_t focused_index = UINT64_MAX;
  MausStateV1 state{};
  RECT bounds{};
  std::wstring name, help;
  std::vector<AccessibilityItem> items;
  std::deque<Request> queue;
  CommandSink sink;
  FailureSink failure;
  std::function<void(uint64_t)> focus;
};
std::mutex surfaces_mutex;
std::unordered_map<HWND,std::weak_ptr<Cache>> surfaces;
struct Snapshot {
  HWND window{};
  ViewIdentity identity;
  RECT bounds{};
  MausVisibleEventV1 event{};
  std::wstring name, help;
  bool enabled = false, focused = false, selected = false, visible = false;
  uint64_t focused_index = UINT64_MAX;
  uint64_t source_count = 0, selection_count = 0, position = 0;
  std::vector<uint64_t> children, selected_children;
};
bool same(const ViewIdentity &a, const ViewIdentity &b) { return a == b; }
HRESULT snapshot(const std::shared_ptr<Cache> &cache, ViewIdentity identity,
                 uint64_t index, Snapshot &out) try {
  std::lock_guard<std::mutex> guard(cache->mutex);
  if (!cache->alive || !cache->committed ||
      (index != UINT64_MAX && !same(identity, cache->identity)))
    return UIA_E_ELEMENTNOTAVAILABLE;
  out.window = cache->window;
  out.identity = cache->identity;
  out.enabled = cache->enabled;
  out.visible = cache->visible;
  out.focused_index = cache->focused_index;
  out.source_count = cache->state.event_count;
  out.selection_count = cache->state.selection_count;
  out.position = cache->state.position_ms;
  if (index == UINT64_MAX) {
    out.bounds = cache->bounds;
    out.name = cache->name;
    out.help = cache->help;
    out.focused = cache->focused && cache->focused_index == UINT64_MAX;
    for (const auto &item : cache->items) {
      out.children.push_back(item.event.event_index);
      if (item.event.flags & MAUS_EVENT_SELECTED)
        out.selected_children.push_back(item.event.event_index);
    }
    return S_OK;
  }
  for (const auto &item : cache->items) {
    if (item.event.event_index != index) continue;
    out.bounds = item.bounds;
    out.name = item.name;
    out.help = item.help;
    out.event = item.event;
    out.selected = (item.event.flags & MAUS_EVENT_SELECTED) != 0;
    out.focused = cache->focused && cache->focused_index == index;
    return S_OK;
  }
  return UIA_E_ELEMENTNOTAVAILABLE;
} catch (...) {
  return E_OUTOFMEMORY;
}
HRESULT enqueue(const std::shared_ptr<Cache> &cache, Request request) try {
  std::lock_guard<std::mutex> guard(cache->mutex);
  if (!cache->alive || !cache->committed || cache->identity != request.identity)
    return UIA_E_ELEMENTNOTAVAILABLE;
  if (!cache->enabled) return UIA_E_ELEMENTNOTENABLED;
  if (request.index != UINT64_MAX) {
    bool exists = false;
    for (const auto &item : cache->items)
      exists = exists || item.event.event_index == request.index;
    if (!exists) return UIA_E_ELEMENTNOTAVAILABLE;
  }
  if (cache->queue.size() >= MAX_COMMANDS) return HRESULT_FROM_WIN32(ERROR_BUSY);
  cache->queue.push_back(request);
  if (!PostMessageW(cache->owner, DRAIN,
                    reinterpret_cast<WPARAM>(cache.get()), 0)) {
    cache->queue.pop_back();
    return HRESULT_FROM_WIN32(GetLastError());
  }
  return S_OK;
} catch (...) {
  return E_OUTOFMEMORY;
}
HRESULT string_value(const std::wstring &value, BSTR *out) {
  if (!out) return E_POINTER;
  *out = SysAllocStringLen(value.data(), static_cast<UINT>(value.size()));
  return *out ? S_OK : E_OUTOFMEMORY;
}
class Provider final : public IRawElementProviderSimple,
                       public IRawElementProviderFragmentRoot,
                       public IRawElementProviderFragment,
                       public ISelectionProvider,
                       public ISelectionItemProvider,
                       public IInvokeProvider,
                       public IValueProvider {
  std::atomic<ULONG> refs_{1};
  std::shared_ptr<Cache> cache_;
  ViewIdentity identity_;
  uint64_t index_;
  bool root() const { return index_ == UINT64_MAX; }
  HRESULT read(Snapshot &value) const {
    return snapshot(cache_, identity_, index_, value);
  }
  Provider *child(uint64_t index, ViewIdentity identity) const {
    return new (std::nothrow) Provider(cache_, identity, index);
  }
public:
  Provider(std::shared_ptr<Cache> cache, ViewIdentity identity, uint64_t index)
      : cache_(std::move(cache)), identity_(identity), index_(index) {}
  HRESULT STDMETHODCALLTYPE QueryInterface(REFIID id, void **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    if (id == __uuidof(IUnknown) || id == __uuidof(IRawElementProviderSimple))
      *out = static_cast<IRawElementProviderSimple *>(this);
    else if (id == __uuidof(IRawElementProviderFragment))
      *out = static_cast<IRawElementProviderFragment *>(this);
    else if (root() && id == __uuidof(IRawElementProviderFragmentRoot))
      *out = static_cast<IRawElementProviderFragmentRoot *>(this);
    else if (root() && id == __uuidof(ISelectionProvider))
      *out = static_cast<ISelectionProvider *>(this);
    else if (!root() && id == __uuidof(ISelectionItemProvider))
      *out = static_cast<ISelectionItemProvider *>(this);
    else if (!root() && id == __uuidof(IInvokeProvider))
      *out = static_cast<IInvokeProvider *>(this);
    else if (id == __uuidof(IValueProvider))
      *out = static_cast<IValueProvider *>(this);
    else return E_NOINTERFACE;
    AddRef();
    return S_OK;
  }
  ULONG STDMETHODCALLTYPE AddRef() override { return ++refs_; }
  ULONG STDMETHODCALLTYPE Release() override {
    ULONG left = --refs_;
    if (!left) delete this;
    return left;
  }
  HRESULT STDMETHODCALLTYPE get_ProviderOptions(ProviderOptions *out) override {
    if (!out) return E_POINTER;
    *out = static_cast<ProviderOptions>(ProviderOptions_ServerSideProvider |
                                      ProviderOptions_UseComThreading);
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetPatternProvider(PATTERNID id, IUnknown **out)
      override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    if (id == UIA_ValuePatternId)
      return QueryInterface(__uuidof(IValueProvider), reinterpret_cast<void **>(out));
    if (root() && id == UIA_SelectionPatternId)
      return QueryInterface(__uuidof(ISelectionProvider), reinterpret_cast<void **>(out));
    if (!root() && id == UIA_SelectionItemPatternId)
      return QueryInterface(__uuidof(ISelectionItemProvider), reinterpret_cast<void **>(out));
    if (!root() && id == UIA_InvokePatternId)
      return QueryInterface(__uuidof(IInvokeProvider), reinterpret_cast<void **>(out));
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetPropertyValue(PROPERTYID id, VARIANT *out)
      override try {
    if (!out) return E_POINTER;
    VariantInit(out);
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    if (id == UIA_NamePropertyId || id == UIA_HelpTextPropertyId ||
        id == UIA_AutomationIdPropertyId || id == UIA_ClassNamePropertyId ||
        id == UIA_FrameworkIdPropertyId) {
      std::wstring text = id == UIA_NamePropertyId ? value.name : value.help;
      if (id == UIA_AutomationIdPropertyId)
        text = root() ? L"MausSurface" : L"MausEvent-" + std::to_wstring(index_);
      if (id == UIA_ClassNamePropertyId) text = root() ? L"MausEventView" : L"MausEvent";
      if (id == UIA_FrameworkIdPropertyId) text = L"Win32";
      out->vt = VT_BSTR;
      return string_value(text, &out->bstrVal);
    }
    if (id == UIA_ControlTypePropertyId) {
      out->vt = VT_I4;
      out->lVal = root() ? UIA_ListControlTypeId : UIA_ListItemControlTypeId;
    } else if (id == UIA_IsControlElementPropertyId ||
               id == UIA_IsContentElementPropertyId ||
               id == UIA_IsEnabledPropertyId ||
               id == UIA_IsKeyboardFocusablePropertyId ||
               id == UIA_HasKeyboardFocusPropertyId ||
               id == UIA_IsOffscreenPropertyId) {
      out->vt = VT_BOOL;
      bool yes = true;
      if (id == UIA_IsEnabledPropertyId) yes = value.enabled;
      if (id == UIA_HasKeyboardFocusPropertyId) yes = value.focused;
      if (id == UIA_IsKeyboardFocusablePropertyId)
        yes = true;
      if (id == UIA_IsOffscreenPropertyId)
        yes = !value.visible || value.bounds.right <= value.bounds.left ||
              value.bounds.bottom <= value.bounds.top;
      out->boolVal = yes ? VARIANT_TRUE : VARIANT_FALSE;
    }
    return S_OK;
  } catch (...) {
    return E_OUTOFMEMORY;
  }
  HRESULT STDMETHODCALLTYPE get_HostRawElementProvider(
      IRawElementProviderSimple **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT result = read(value);
    if (FAILED(result) || !root()) return result;
    return UiaHostProviderFromHwnd(value.window, out);
  }
  HRESULT STDMETHODCALLTYPE Navigate(NavigateDirection direction,
                                     IRawElementProviderFragment **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT result = read(value);
    if (FAILED(result)) return result;
    uint64_t next = UINT64_MAX;
    bool found = false;
    if (!root() && direction == NavigateDirection_Parent) found = true;
    if (root() && !value.children.empty() &&
        (direction == NavigateDirection_FirstChild ||
         direction == NavigateDirection_LastChild)) {
      next = direction == NavigateDirection_FirstChild ? value.children.front()
                                                     : value.children.back();
      found = true;
    }
    if (!root() && (direction == NavigateDirection_NextSibling ||
                    direction == NavigateDirection_PreviousSibling)) {
      Snapshot parent;
      result = snapshot(cache_, identity_, UINT64_MAX, parent);
      if (FAILED(result)) return result;
      for (size_t i = 0; i < parent.children.size(); ++i) {
        if (parent.children[i] != index_) continue;
        if (direction == NavigateDirection_NextSibling && i + 1 < parent.children.size()) {
          next = parent.children[i + 1]; found = true;
        } else if (direction == NavigateDirection_PreviousSibling && i) {
          next = parent.children[i - 1]; found = true;
        }
        break;
      }
    }
    if (found) {
      auto *provider = child(next, value.identity);
      if (!provider) return E_OUTOFMEMORY;
      *out = static_cast<IRawElementProviderFragment *>(provider);
    }
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetRuntimeId(SAFEARRAY **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status) || root()) return status;
    *out = SafeArrayCreateVector(VT_I4, 0, 10);
    if (!*out) return E_OUTOFMEMORY;
    int values[] = {UiaAppendRuntimeId, static_cast<int>(cache_->kind),
      static_cast<int>(identity_.document_token), static_cast<int>(identity_.document_token >> 32),
      static_cast<int>(identity_.view_revision), static_cast<int>(identity_.view_revision >> 32),
      static_cast<int>(identity_.edit_revision), static_cast<int>(identity_.edit_revision >> 32),
      static_cast<int>(index_), static_cast<int>(index_ >> 32)};
    for (LONG i = 0; i < 10; ++i) SafeArrayPutElement(*out, &i, &values[i]);
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE get_BoundingRectangle(UiaRect *out) override {
    if (!out) return E_POINTER;
    *out = {};
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    out->left = value.bounds.left; out->top = value.bounds.top;
    out->width = static_cast<double>(value.bounds.right) - value.bounds.left;
    out->height = static_cast<double>(value.bounds.bottom) - value.bounds.top;
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetEmbeddedFragmentRoots(SAFEARRAY **out) override {
    if (!out) return E_POINTER;
    *out = nullptr; return S_OK;
  }
  HRESULT STDMETHODCALLTYPE SetFocus() override {
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    return enqueue(cache_, {value.identity, index_, 0, false, true});
  }
  HRESULT STDMETHODCALLTYPE get_FragmentRoot(IRawElementProviderFragmentRoot **out)
      override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    auto *provider = child(UINT64_MAX, value.identity);
    if (!provider) return E_OUTOFMEMORY;
    *out = static_cast<IRawElementProviderFragmentRoot *>(provider);
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE ElementProviderFromPoint(double x, double y,
      IRawElementProviderFragment **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    for (auto item = value.children.rbegin(); item != value.children.rend(); ++item) {
      Snapshot candidate;
      if (FAILED(snapshot(cache_, value.identity, *item, candidate))) continue;
      const auto &r = candidate.bounds;
      if (x >= r.left && x < r.right && y >= r.top && y < r.bottom) {
        auto *provider = child(*item, value.identity);
        if (!provider) return E_OUTOFMEMORY;
        *out = static_cast<IRawElementProviderFragment *>(provider);
        return S_OK;
      }
    }
    if (x >= value.bounds.left && x < value.bounds.right &&
        y >= value.bounds.top && y < value.bounds.bottom) {
      AddRef(); *out = static_cast<IRawElementProviderFragment *>(this);
    }
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetFocus(IRawElementProviderFragment **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    if (value.focused_index != UINT64_MAX) {
      Snapshot candidate;
      if (SUCCEEDED(snapshot(cache_, value.identity, value.focused_index, candidate)) &&
          candidate.focused) {
        auto *provider = child(value.focused_index, value.identity);
        if (!provider) return E_OUTOFMEMORY;
        *out = static_cast<IRawElementProviderFragment *>(provider);
      }
    } else if (value.focused) {
      AddRef(); *out = static_cast<IRawElementProviderFragment *>(this);
    }
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetSelection(SAFEARRAY **out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    *out = SafeArrayCreateVector(VT_UNKNOWN, 0,
                                static_cast<ULONG>(value.selected_children.size()));
    if (!*out) return E_OUTOFMEMORY;
    LONG i = 0;
    for (auto index : value.selected_children) {
      auto *provider = child(index, value.identity);
      if (!provider) { SafeArrayDestroy(*out); *out = nullptr; return E_OUTOFMEMORY; }
      auto *unknown = static_cast<IRawElementProviderSimple *>(provider);
      SafeArrayPutElement(*out, &i, unknown); provider->Release(); ++i;
    }
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE get_CanSelectMultiple(BOOL *out) override {
    if (!out) return E_POINTER;
    *out = TRUE; return S_OK;
  }
  HRESULT STDMETHODCALLTYPE get_IsSelectionRequired(BOOL *out) override {
    if (!out) return E_POINTER;
    *out = FALSE; return S_OK;
  }
  HRESULT STDMETHODCALLTYPE Select() override {
    return enqueue(cache_, {identity_, index_, MAUS_SELECT_REPLACE});
  }
  HRESULT STDMETHODCALLTYPE AddToSelection() override {
    return enqueue(cache_, {identity_, index_, MAUS_SELECT_ADD});
  }
  HRESULT STDMETHODCALLTYPE RemoveFromSelection() override {
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status) || !value.selected) return status;
    return enqueue(cache_, {identity_, index_, MAUS_SELECT_REMOVE});
  }
  HRESULT STDMETHODCALLTYPE get_IsSelected(BOOL *out) override {
    if (!out) return E_POINTER;
    *out = FALSE;
    Snapshot value;
    HRESULT status = read(value);
    if (SUCCEEDED(status)) *out = value.selected;
    return status;
  }
  HRESULT STDMETHODCALLTYPE get_SelectionContainer(IRawElementProviderSimple **out)
      override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    auto *provider = child(UINT64_MAX, value.identity);
    if (!provider) return E_OUTOFMEMORY;
    *out = static_cast<IRawElementProviderSimple *>(provider);
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE Invoke() override {
    return enqueue(cache_, {identity_, index_, MAUS_SELECT_REPLACE, true});
  }
  HRESULT STDMETHODCALLTYPE SetValue(LPCWSTR) override { return UIA_E_NOTSUPPORTED; }
  HRESULT STDMETHODCALLTYPE get_Value(BSTR *out) override {
    if (!out) return E_POINTER;
    *out = nullptr;
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    if (!root()) return string_value(value.name, out);
    try {
      return string_value(value.name + L"; source events " + std::to_wstring(value.source_count) +
          L"; selected " + std::to_wstring(value.selection_count) + L"; position " +
          std::to_wstring(value.position) + L" milliseconds", out);
    } catch (...) { return E_OUTOFMEMORY; }
  }
  HRESULT STDMETHODCALLTYPE get_IsReadOnly(BOOL *out) override {
    if (!out) return E_POINTER;
    *out = TRUE; return S_OK;
  }
};

class Surface final : public AccessibilitySurface {
  std::shared_ptr<Cache> cache_;
  void owner() const {
    if (GetCurrentThreadId() != cache_->thread)
      throw std::logic_error("Accessibility surface owner thread required");
  }
  void notify(bool structure, bool selection, bool focus_changed) noexcept {
    if (!UiaClientsAreListening()) return;
    try {
      ViewIdentity identity; uint64_t index;
      { std::lock_guard<std::mutex> guard(cache_->mutex);
        if (!cache_->alive || !cache_->committed) return;
        identity = cache_->identity;
        index = cache_->focused_index;
        focus_changed = focus_changed && cache_->focused;
      }
      const auto release = [](Provider *provider) { provider->Release(); };
      std::unique_ptr<Provider, decltype(release)> root(
          new Provider(cache_, identity, UINT64_MAX), release);
      if (structure)
        UiaRaiseStructureChangedEvent(root.get(), StructureChangeType_ChildrenInvalidated, nullptr, 0);
      if (selection) UiaRaiseAutomationEvent(root.get(), UIA_Selection_InvalidatedEventId);
      if (focus_changed) {
        if (index == UINT64_MAX)
          UiaRaiseAutomationEvent(root.get(), UIA_AutomationFocusChangedEventId);
        else {
          std::unique_ptr<Provider, decltype(release)> node(
              new Provider(cache_, identity, index), release);
          UiaRaiseAutomationEvent(node.get(), UIA_AutomationFocusChangedEventId);
        }
      }
    } catch (...) { /* A disconnected UIA client cannot fail the editor. */ }
  }
public:
  Surface(HWND parent, HWND window, uint32_t kind, CommandSink sink,
          FailureSink failure, std::function<void(uint64_t)> focus)
      : cache_(std::make_shared<Cache>()) {
    cache_->owner = parent; cache_->window = window; cache_->kind = kind;
    cache_->sink = std::move(sink); cache_->failure = std::move(failure);
    cache_->focus = std::move(focus);
    std::lock_guard<std::mutex> guard(surfaces_mutex);
    auto old=surfaces.find(window);
    if(old!=surfaces.end()&&!old->second.expired())
      throw std::invalid_argument("Accessibility HWND already has a provider");
    surfaces[window]=cache_;
  }
  ~Surface() override { close(); }
  void update(ViewIdentity identity, const MausStateV1 &state,
              const std::wstring &name, const std::wstring &help,
              const std::vector<AccessibilityItem> &items, bool committed,
              uint64_t focused_index) override {
    owner();
    if (items.size() > MAX_ITEMS) throw std::length_error("Accessibility viewport item bound");
    std::unordered_set<uint64_t> indices;
    for (const auto &item : items) {
      if (item.event.event_index >= state.event_count)
        throw std::invalid_argument("Accessibility source index outside model");
      if (!indices.insert(item.event.event_index).second)
        throw std::invalid_argument("Duplicate accessibility source index");
    }
    // Prepare every allocating copy before changing the committed cache. A
    // failed copy must not bind old node data to a new document identity.
    std::wstring next_name(name), next_help(help);
    std::vector<AccessibilityItem> next_items(items);
    RECT rect{};
    GetWindowRect(cache_->window, &rect);
    std::unique_lock<std::mutex> guard(cache_->mutex);
    if (!cache_->alive) return;
    bool structure = cache_->identity != identity ||
                     cache_->items.size() != items.size() ||
                     cache_->committed != committed;
    bool selection = structure;
    if (!structure) {
      for (size_t i = 0; i < items.size(); ++i) {
        structure = structure || cache_->items[i].event.event_index != items[i].event.event_index;
        selection = selection || cache_->items[i].event.flags != items[i].event.flags;
      }
    }
    const bool focus_changed = cache_->focused_index != focused_index;
    cache_->identity = identity; cache_->state = state;
    cache_->bounds = rect;
    cache_->name.swap(next_name); cache_->help.swap(next_help);
    cache_->items.swap(next_items); cache_->committed = committed;
    cache_->enabled = committed && (state.transport == MAUS_IDLE ||
                                    state.transport == MAUS_ERROR) &&
                      !(state.flags & MAUS_PREVIEW_ONLY);
    cache_->focused = GetFocus() == cache_->window;
    cache_->visible = IsWindowVisible(cache_->window) != FALSE;
    cache_->focused_index = focused_index;
    guard.unlock();
    notify(structure, selection, focus_changed);
  }
  bool handle_message(HWND window, UINT message, WPARAM w, LPARAM l,
                      LRESULT &result) override {
    owner();
    if (message == WM_GETOBJECT && window == cache_->window &&
        static_cast<LONG>(l) == UiaRootObjectId) {
      ViewIdentity identity;
      { std::lock_guard<std::mutex> guard(cache_->mutex);
        if (!cache_->alive) return false;
        identity = cache_->identity;
      }
      auto *root = new Provider(cache_, identity, UINT64_MAX);
      result = UiaReturnRawElementProvider(window, w, l, root);
      root->Release();
      return true;
    }
    if ((message == WM_SETFOCUS || message == WM_KILLFOCUS) && window == cache_->window) {
      { std::lock_guard<std::mutex> guard(cache_->mutex);
        cache_->focused = message == WM_SETFOCUS;
      }
      if (message == WM_SETFOCUS) notify(false, false, true);
    }
    if (message != DRAIN || window != cache_->owner ||
        w != reinterpret_cast<WPARAM>(cache_.get())) return false;
    result = 0;
    for (;;) {
      Request request;
      { std::lock_guard<std::mutex> guard(cache_->mutex);
        if (cache_->queue.empty() || !cache_->alive) break;
        request = cache_->queue.front(); cache_->queue.pop_front();
        if (request.identity != cache_->identity || !cache_->committed ||
            !cache_->enabled) continue;
      }
      try {
        if (request.focus) {
          SetFocus(cache_->window);
          { std::lock_guard<std::mutex> guard(cache_->mutex);
            cache_->focused_index = request.index;
            cache_->focused = GetFocus() == cache_->window;
          }
          if (cache_->focus) cache_->focus(request.index);
          notify(false, false, true);
          continue;
        }
        MausSelectionV1 selection{};
        selection.context = {request.identity.edit_revision, 0,
                             MAUS_SOURCE_ACCESSIBILITY, 0};
        selection.mode = request.mode; selection.event_index = request.index;
        MausResult status = cache_->sink(request.identity, MAUS_COMMAND_SELECT,
                                        &selection, sizeof(selection));
        if (status == MAUS_OK && request.invoke)
          status = cache_->sink(request.identity, MAUS_COMMAND_PROPERTIES,
                                &selection.context, sizeof(selection.context));
        if (status < 0 && cache_->failure)
          cache_->failure(status, L"Accessibility command was rejected");
      } catch (...) {
        if (cache_->failure) cache_->failure(MAUS_E_CALLBACK,
                                             L"Accessibility command callback failed");
      }
    }
    return true;
  }
  IRawElementProviderSimple *provider() override {
    owner();
    std::lock_guard<std::mutex> guard(cache_->mutex);
    if (!cache_->alive) return nullptr;
    return new Provider(cache_, cache_->identity, UINT64_MAX);
  }
  uint64_t owned_bytes() const noexcept override {
    std::lock_guard<std::mutex> guard(cache_->mutex);
    if(!cache_->alive)return 0;
    uint64_t bytes=sizeof(Cache)+cache_->items.capacity()*sizeof(AccessibilityItem)+
        (cache_->name.capacity()+cache_->help.capacity())*sizeof(wchar_t)+
        cache_->queue.size()*sizeof(Request);
    for(const auto& item:cache_->items)
      bytes+=(item.name.capacity()+item.help.capacity())*sizeof(wchar_t);
    return bytes;
  }
  void close() noexcept override {
    std::lock_guard<std::mutex> guard(cache_->mutex);
    {std::lock_guard<std::mutex> registry(surfaces_mutex);
      auto found=surfaces.find(cache_->window);
      if(found!=surfaces.end()&&found->second.lock()==cache_)surfaces.erase(found);
    }
    cache_->alive = false; cache_->committed = false;
    std::deque<Request>().swap(cache_->queue);
    std::vector<AccessibilityItem>().swap(cache_->items);
    std::wstring().swap(cache_->name);std::wstring().swap(cache_->help);
    cache_->sink = {}; cache_->failure = {}; cache_->focus = {};
  }
};
} // namespace
std::unique_ptr<AccessibilitySurface> create_accessibility(
    HWND owner, HWND surface, uint32_t kind, CommandSink sink, FailureSink failure,
    std::function<void(uint64_t)> focus) {
  if (!owner || !surface || !sink) throw std::invalid_argument("Accessibility surface requires owned HWNDs and sink");
  DWORD owner_pid=0,surface_pid=0;
  const auto thread=GetCurrentThreadId();
  if(GetWindowThreadProcessId(owner,&owner_pid)!=thread ||
      GetWindowThreadProcessId(surface,&surface_pid)!=thread ||
      owner_pid!=GetCurrentProcessId() || surface_pid!=GetCurrentProcessId())
    throw std::invalid_argument("Accessibility HWNDs must belong to the creating thread/process");
  return std::make_unique<Surface>(owner, surface, kind, std::move(sink),
                                   std::move(failure), std::move(focus));
}
HRESULT annotate_control(HWND control, const std::wstring &name,
                         const std::wstring &help) noexcept {
  if(name.find(L'\0')!=std::wstring::npos || help.find(L'\0')!=std::wstring::npos)
    return E_INVALIDARG;
  IAccPropServices *services = nullptr;
  HRESULT result = CoCreateInstance(CLSID_AccPropServices, nullptr,
      CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&services));
  if (FAILED(result)) return result;
  result = services->SetHwndPropStr(control, static_cast<DWORD>(OBJID_CLIENT), CHILDID_SELF,
                                   PROPID_ACC_NAME, name.c_str());
  if (SUCCEEDED(result))
    result = services->SetHwndPropStr(control, static_cast<DWORD>(OBJID_CLIENT), CHILDID_SELF,
                                     PROPID_ACC_DESCRIPTION, help.c_str());
  services->Release();
  return result;
}
HRESULT describe_accessibility(HWND surface,uint64_t index,
                               const std::wstring& description,
                               const std::wstring& help) noexcept {
  try {
    std::shared_ptr<Cache> cache;
    {std::lock_guard<std::mutex> guard(surfaces_mutex);
      auto found=surfaces.find(surface);
      if(found==surfaces.end())return S_FALSE;
      cache=found->second.lock();
    }
    if(!cache)return UIA_E_ELEMENTNOTAVAILABLE;
    if(GetCurrentThreadId()!=cache->thread)return RPC_E_WRONG_THREAD;
    std::wstring previous_name,previous_help;
    ViewIdentity identity;
    std::wstring next_name(description),next_help(help);
    {std::lock_guard<std::mutex> guard(cache->mutex);
      if(!cache->alive||!cache->committed)return UIA_E_ELEMENTNOTAVAILABLE;
      identity=cache->identity;
      if(index==UINT64_MAX) {
        previous_name=cache->name;previous_help=cache->help;
        cache->name.swap(next_name);cache->help.swap(next_help);
      } else {
        auto found=std::find_if(cache->items.begin(),cache->items.end(),
            [&](const auto& item){return item.event.event_index==index;});
        if(found==cache->items.end())return S_FALSE;
        previous_name=found->name;previous_help=found->help;
        found->name.swap(next_name);found->help.swap(next_help);
      }
    }
    if(UiaClientsAreListening()) {
      auto* provider=new Provider(cache,identity,index);
      auto changed=[&](PROPERTYID property,const std::wstring& previous,
                       const std::wstring& current){
        if(previous==current)return;
        VARIANT before{},after{};before.vt=after.vt=VT_BSTR;
        if(SUCCEEDED(string_value(previous,&before.bstrVal))&&
            SUCCEEDED(string_value(current,&after.bstrVal)))
          UiaRaiseAutomationPropertyChangedEvent(provider,property,before,after);
        VariantClear(&before);VariantClear(&after);
      };
      changed(UIA_NamePropertyId,previous_name,description);
      changed(UIA_HelpTextPropertyId,previous_help,help);
      provider->Release();
    }
    return S_OK;
  }catch(...){return E_OUTOFMEMORY;}
}
HWND node_focus_surface(HWND timeline,HWND overlay,HWND current) noexcept {
  return overlay&&current==overlay?overlay:timeline;
}
} // namespace maus::nativewin
