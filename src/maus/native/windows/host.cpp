#include "host_internal.h"
#include <commctrl.h>
#include <unordered_set>

using namespace maus::nativewin;
struct MausUiOpaque {
  std::unique_ptr<Host> host;
};
namespace {
constexpr UINT WAKE_MESSAGE = WM_APP + 71;
std::mutex registry_mutex;
std::unordered_set<MausUiHandle> handles;
std::unordered_set<Host *> hosts;
thread_local std::wstring ui_error;
Host &host(MausUiHandle handle) {
  std::lock_guard<std::mutex> lock(registry_mutex);
  require(handle && handles.count(handle), L"Invalid UI handle", MAUS_E_CLOSED);
  handle->host->check_thread();
  return *handle->host;
}
template <class Function>
MausResult guarded(MausUiHandle handle, Function work) noexcept {
  try {
    work();
    return MAUS_OK;
  } catch (const Error &error) {
    ui_error = error.message;
    std::lock_guard<std::mutex> lock(registry_mutex);
    if (handle && handles.count(handle) &&
        handle->host->owner == GetCurrentThreadId())
      handle->host->error = error.message;
    return error.result;
  } catch (const std::bad_alloc &) {
    ui_error = L"Native UI allocation failed";
    return MAUS_E_CAPACITY;
  } catch (...) {
    ui_error = L"Unexpected native UI failure";
    return MAUS_E_INTERNAL;
  }
}
void validate_blob(Blob &blob) {
  require(blob.bytes.size() == blob.info.total_bytes, L"Incomplete blob");
  if (blob.info.kind == MAUS_BLOB_UTF16) {
    require(blob.bytes.size() % 2 == 0, L"Odd UTF16 byte count");
    return;
  }
  require(blob.info.kind == MAUS_BLOB_UTF16_LIST, L"Unknown blob encoding");
  size_t offset = 0;
  auto integer = [&]() {
    require(offset <= blob.bytes.size() && blob.bytes.size() - offset >= 8,
            L"Truncated text list");
    uint64_t value;
    memcpy(&value, blob.bytes.data() + offset, 8);
    offset += 8;
    return value;
  };
  const uint64_t count = integer();
  require(count <= (blob.bytes.size() - 8) / 8, L"Invalid text-list count");
  for (uint64_t i = 0; i < count; ++i) {
    uint64_t units = integer();
    require(units <= (blob.bytes.size() - offset) / 2,
            L"Truncated text-list item");
    offset += static_cast<size_t>(units) * 2;
  }
  require(offset == blob.bytes.size(), L"Trailing text-list bytes");
}
} // namespace
namespace maus::nativewin {
Host::Host(MausCreateV1 options, const std::wstring &title) : create(options) {
  try {
    HRESULT initialized = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    require(SUCCEEDED(initialized) || initialized == RPC_E_CHANGED_MODE,
            L"Initialize native accessibility COM", MAUS_E_NATIVE);
    com_initialized = SUCCEEDED(initialized);
    class_name = L"StrawberryMausNative_" +
                 std::to_wstring(reinterpret_cast<uintptr_t>(this));
    background = CreateSolidBrush(RGB(26, 26, 46));
    native_check(background != nullptr, L"Host brush");
    WNDCLASSEXW cls{sizeof(cls)};
    cls.hInstance = module;
    cls.lpfnWndProc = procedure;
    cls.lpszClassName = class_name.c_str();
    cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    cls.hbrBackground = background;
    atom = RegisterClassExW(&cls);
    native_check(atom != 0, L"Register host class");
    window = CreateWindowExW(
        WS_EX_APPWINDOW | WS_EX_CONTROLPARENT, class_name.c_str(),
        title.c_str(), WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, CW_USEDEFAULT,
        CW_USEDEFAULT, 1020, 560, nullptr, nullptr, module, this);
    native_check(window != nullptr, L"Create host window");
    CommandSink sink = [this](ViewIdentity view, uint32_t kind,
                              const void *payload, uint32_t bytes) {
      return enqueue(view, kind, payload, bytes);
    };
    FailureSink failure = [this](MausResult code, const wchar_t *text) {
      fail(code, text);
    };
    timeline = create_timeline(window, sink, failure);
    overlay = create_overlay(window, sink, true, failure);
    dialogs = create_dialogs(*this);
    update_dpi(*this, GetDpiForWindow(window));
    create_controls(*this);
    auto minimum = minimum_host_size(*this);
    SetWindowPos(window, nullptr, 0, 0, minimum.cx, minimum.cy,
                 SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
    layout_controls(*this);
    {
      std::lock_guard<std::mutex> lock(registry_mutex);
      hosts.insert(this);
    }
    keyboard_hook =
        SetWindowsHookExW(WH_GETMESSAGE, keyboard_proc, nullptr, owner);
    native_check(keyboard_hook != nullptr, L"Install owner keyboard routing");
    ready = true;
  } catch (...) {
    close();
    throw;
  }
}
Host::~Host() { close(); }
void Host::check_thread() const {
  require(GetCurrentThreadId() == owner, L"Wrong UI owner thread",
          MAUS_E_THREAD);
  require(!closing, L"UI is closing", MAUS_E_CLOSED);
}
MausCommandContextV1 Host::context(uint32_t source) const {
  return {identity.edit_revision, 0, source, 0};
}
void Host::notify() {
  if (ready && !closing)
    native_check(PostMessageW(window, WAKE_MESSAGE, 0, 0), L"Post owner wake");
}
MausResult Host::enqueue(ViewIdentity view, uint32_t kind, const void *data,
                         uint32_t bytes) {
  try {
    check_thread();
    require(data && bytes <= MAUS_MAX_COMMAND_BYTES - sizeof(MausPacketV1),
            L"Invalid command payload");
    require(!mutation_failed || kind == MAUS_COMMAND_STOP ||
                kind == MAUS_COMMAND_CLOSE,
            L"Native mutation disabled after failure", MAUS_E_CALLBACK);
    MausPacketV1 packet{MAUS_ABI_V1,
                        sizeof(MausPacketV1),
                        next_request++,
                        view.document_token,
                        view.view_revision,
                        kind,
                        bytes};
    std::vector<uint8_t> item(sizeof(packet) + bytes);
    memcpy(item.data(), &packet, sizeof(packet));
    memcpy(item.data() + sizeof(packet), data, bytes);
    bool wake_now = false;
    {
      std::lock_guard<std::mutex> lock(queue_mutex);
      const size_t reserved =
          sizeof(MausPacketV1) + sizeof(MausCommandContextV1);
      if (kind == MAUS_COMMAND_STOP)
        stop = std::move(item);
      else {
        require(queue.size() < create.queue_commands - 1 &&
                    queue_bytes + item.size() <= create.queue_bytes - reserved,
                L"Native command queue is full", MAUS_E_CAPACITY);
        queue_bytes += item.size();
        queue.push_back(std::move(item));
      }
      if (!wake_armed) {
        wake_armed = true;
        wake_now = true;
      }
    }
    if (wake_now)
      notify();
    return MAUS_OK;
  } catch (const Error &failure) {
    fail(failure.result, failure.message.c_str());
    return failure.result;
  } catch (...) {
    fail(MAUS_E_INTERNAL, L"Native command allocation failure");
    return MAUS_E_INTERNAL;
  }
}
void Host::action(uint32_t kind, uint32_t source) {
  const auto value = context(source);
  command(kind, value);
}
void Host::value_command(uint32_t kind, MausValueV1 value) {
  command(kind, MausValueCommandV1{context(), value});
}
void Host::text_command(uint32_t kind, const std::wstring &text) {
  Builder payload(sizeof(MausValueCommandV1));
  MausValueCommandV1 value{context(), {}};
  value.value.kind = MAUS_VALUE_TEXT;
  value.value.data.text = payload.text(text);
  payload.set(value);
  enqueue(identity, kind, payload.bytes.data(),
          static_cast<uint32_t>(payload.bytes.size()));
}
void Host::fail(MausResult code, const wchar_t *message) noexcept {
  try {
    error = message;
    sticky_failure = code;
    mutation_failed = true;
    if (timeline)
      timeline->cancel();
    if (overlay)
      overlay->cancel();
    const auto value = context(MAUS_SOURCE_SYSTEM);
    MausPacketV1 header{MAUS_ABI_V1,
                        sizeof(MausPacketV1),
                        next_request++,
                        identity.document_token,
                        identity.view_revision,
                        MAUS_COMMAND_STOP,
                        sizeof(value)};
    std::vector<uint8_t> item(sizeof(header) + sizeof(value));
    memcpy(item.data(), &header, sizeof(header));
    memcpy(item.data() + sizeof(header), &value, sizeof(value));
    {
      std::lock_guard<std::mutex> lock(queue_mutex);
      stop = std::move(item);
      wake_armed = true;
    }
    auto found = controls.find(MAUS_CONTROL_STATUS);
    if (found != controls.end())
      SetWindowTextW(found->second, message);
    if (ready && !closing)
      PostMessageW(window, WAKE_MESSAGE, 0, 0);
  } catch (...) {
    sticky_failure = MAUS_E_INTERNAL;
    mutation_failed = true;
  }
}
void Host::wake() {
  if (!ready || closing || !create.wake)
    return;
  bool pending;
  {
    std::lock_guard<std::mutex> lock(queue_mutex);
    pending = wake_armed;
  }
  if (!pending)
    return;
  MausResult result = MAUS_E_CALLBACK;
  try {
    result = create.wake(create.context);
  } catch (...) {
  }
  if (result != MAUS_OK) {
    // Do not repeatedly call a failing callback. Python wrapper requests stop;
    // priority STOP remains retrievable by a later explicit owner drain.
    bool old_ready = ready;
    ready = false;
    fail(MAUS_E_CALLBACK, L"Native wake callback failed; stop requested");
    ready = old_ready;
  }
}
MausResult Host::next(void *output, uint32_t capacity, uint32_t *required) {
  check_thread();
  require(required, L"Missing queue length output");
  std::lock_guard<std::mutex> lock(queue_mutex);
  auto *value = stop ? &*stop : queue.empty() ? nullptr : &queue.front();
  if (!value) {
    *required = 0;
    wake_armed = false;
    return MAUS_EMPTY;
  }
  *required = static_cast<uint32_t>(value->size());
  if (capacity < value->size())
    return MAUS_E_BUFFER;
  require(output, L"Missing queue output");
  memcpy(output, value->data(), value->size());
  if (stop)
    stop.reset();
  else {
    queue_bytes -= value->size();
    queue.pop_front();
  }
  if (!stop && queue.empty())
    wake_armed = false;
  return MAUS_OK;
}
Blob &Host::blob(uint64_t token, bool sealed) {
  auto found = blobs.find(token);
  require(found != blobs.end(), L"Stale blob token", MAUS_E_STALE);
  require(!sealed || (found->second.info.flags & MAUS_BLOB_SEALED),
          L"Blob not sealed", MAUS_E_BUSY);
  return found->second;
}
uint64_t Host::make_blob(uint64_t owner_id, uint64_t revision, uint32_t kind,
                         std::vector<uint8_t> bytes) {
  Blob value;
  value.info = {sizeof(MausBlobInfoV1),
                MAUS_ABI_V1,
                next_blob++,
                owner_id,
                revision,
                bytes.size(),
                kind,
                0};
  value.bytes = std::move(bytes);
  validate_blob(value);
  value.info.flags = MAUS_BLOB_SEALED;
  auto token = value.info.token;
  blobs.emplace(token, std::move(value));
  return token;
}
std::wstring Host::value_text(const MausValueV1 &value, const Body &body) {
  require(value.reserved == 0, L"Invalid value reserved field");
  if (value.kind == MAUS_VALUE_TEXT)
    return body.text(value.data.text);
  require(value.kind == MAUS_VALUE_TEXT_TOKEN, L"Expected exact text value");
  const auto &item = blob(value.data.u64);
  require(item.info.kind == MAUS_BLOB_UTF16, L"Wrong blob text kind");
  std::wstring result(item.bytes.size() / 2, L'\0');
  if (!result.empty())
    memcpy(result.data(), item.bytes.data(), item.bytes.size());
  return result;
}
void Host::release_owner(uint64_t id) {
  for (auto it = blobs.begin(); it != blobs.end();)
    if (it->second.info.owner_id == id)
      it = blobs.erase(it);
    else
      ++it;
}
void Host::apply(const MausPacketV1 &packet, const Body &body) {
  check_thread();
  require(!applying, L"Reentrant UI update", MAUS_E_BUSY);
  struct Applying {
    bool &value;
    explicit Applying(bool &v) : value(v) { value = true; }
    ~Applying() { value = false; }
  } guard(applying);
  if (packet.kind != MAUS_UPDATE_STATE)
    require(packet.document_token == identity.document_token &&
                packet.view_revision == identity.view_revision,
            L"Stale presentation update", MAUS_E_STALE);
  switch (packet.kind) {
  case MAUS_UPDATE_STATE: {
    auto next = body.pod<MausStateV1>();
    auto title = body.text(next.title), status = body.text(next.status);
    window_text(title);
    window_text(status);
    require(next.transport <= MAUS_RECORD_RESUME_PENDING &&
                !(next.flags & ~2047u) && std::isfinite(next.speed) &&
                next.speed > 0 && std::isfinite(next.overlay_opacity) &&
                next.overlay_opacity >= 0 && next.overlay_opacity <= 1 &&
                std::isfinite(next.node_size_dip) && next.node_size_dip >= 8 &&
                next.node_size_dip <= 20 &&
                std::isfinite(next.path_width_dip) &&
                next.path_width_dip >= 1 && next.path_width_dip <= 4 &&
                next.position_ms <= next.duration_ms &&
                next.selection_count <= next.event_count &&
                (!(next.flags & MAUS_RANGE_SET) ||
                 (next.range_start_ms <= next.range_end_ms &&
                  next.range_end_ms <= next.duration_ms)),
            L"Invalid native state");
    require(packet.document_token >= identity.document_token &&
                (packet.document_token != identity.document_token ||
                 (packet.view_revision >= identity.view_revision &&
                  next.edit_revision >= identity.edit_revision)),
            L"Stale state revision", MAUS_E_STALE);
    ViewIdentity next_id{packet.document_token, packet.view_revision,
                         next.edit_revision};
    if (next_id != identity) {
      timeline->cancel();
      overlay->cancel();
      dialogs->cancel_all();
    }
    identity = next_id;
    state = next;
    state.title = {};
    state.status = {};
    if (title != title_text) {
      native_check(SetWindowTextW(window, title.c_str()), L"Set title");
      title_text = title;
    }
    if (status != status_text) {
      native_check(
          SetWindowTextW(controls.at(MAUS_CONTROL_STATUS), status.c_str()),
          L"Set status");
      status_text = status;
    }
    timeline->state(identity, state);
    require(overlay->set_state(identity, state) == MAUS_OK,
            L"Overlay state failed", MAUS_E_NATIVE);
    update_state_controls(*this);
    break;
  }
  case MAUS_UPDATE_CONTROLS: {
    auto values = body.array<MausControlV1>(body.pod<MausArrayV1>(), 512);
    for (const auto &value : values) {
      require(!(value.flags & ~15u), L"Unknown control flags");
      window_text(body.text(value.label));
      window_text(body.text(value.accessible_name));
      require(value.value.reserved == 0,
              L"Invalid control value reserved field");
      if (value.control_id >= 0x1000)
        require(GetMenuState(GetMenu(window), value.control_id, MF_BYCOMMAND) !=
                    UINT(-1),
                L"Unknown menu command ID");
      else
        require(value.control_id == MAUS_CONTROL_TITLE ||
                    (value.control_id <= MAUS_CONTROL_DELETE &&
                     controls.count(value.control_id)),
                L"Unknown control ID");
      switch (value.value.kind) {
      case MAUS_VALUE_NONE:
      case MAUS_VALUE_U64:
      case MAUS_VALUE_I64:
        break;
      case MAUS_VALUE_BOOL:
        require(value.value.data.u64 <= 1, L"Invalid control boolean");
        break;
      case MAUS_VALUE_F64:
        require(std::isfinite(value.value.data.f64),
                L"Nonfinite control scalar");
        break;
      case MAUS_VALUE_TEXT:
      case MAUS_VALUE_TEXT_TOKEN:
        window_text(value_text(value.value, body));
        break;
      default:
        throw Error(MAUS_E_ARGUMENT, L"Unsupported control value kind");
      }
    }
    for (const auto &value : values)
      apply_control(*this, value, body);
    break;
  }
  case MAUS_UPDATE_DISPLAYS: {
    auto values = body.array<MausDisplayV1>(body.pod<MausArrayV1>(), 64);
    std::vector<std::pair<std::wstring, std::wstring>> next;
    int selected = -1;
    for (const auto &value : values) {
      require(value.physical_width > 0 && value.physical_height > 0 &&
                  std::isfinite(value.scale) && value.scale > 0 &&
                  value.primary <= 1 && value.selected <= 1,
              L"Invalid display");
      next.emplace_back(body.text(value.identifier),
                        window_text(body.text(value.name)));
      if (value.selected)
        selected = static_cast<int>(next.size() - 1);
    }
    displays = std::move(next);
    auto combo = controls.at(MAUS_CONTROL_DISPLAY);
    SendMessageW(combo, CB_RESETCONTENT, 0, 0);
    for (const auto &value : displays)
      SendMessageW(combo, CB_ADDSTRING, 0,
                   reinterpret_cast<LPARAM>(value.second.c_str()));
    SendMessageW(combo, CB_SETCURSEL, selected >= 0 ? selected : 0, 0);
    break;
  }
  case MAUS_UPDATE_VIEWPORT: {
    const auto requested = body.pod<MausViewportV1>();
    timeline->viewport(requested);
    const auto accepted = timeline->viewport_value();
    // A queued WM_SIZE can expire during a document edit. Reconcile the actual
    // width under the current identity; matching widths never echo a reply.
    if (accepted.physical_width != requested.physical_width) {
      const auto result = command(
          MAUS_COMMAND_VIEWPORT,
          MausViewportCommandV1{context(MAUS_SOURCE_SYSTEM), accepted});
      require(result == MAUS_OK, L"Viewport acknowledgement failed", result);
    }
    break;
  }
  case MAUS_UPDATE_EVENTS:
  case MAUS_UPDATE_CAPTURE: {
    auto batch = body.pod<MausEventBatchV1>();
    auto events =
        body.array<MausVisibleEventV1>(batch.events, MAUS_MAX_EVENT_BATCH);
    require(batch.edit_revision == identity.edit_revision &&
                batch.reserved == 0 && !(batch.flags & ~63u) &&
                (batch.flags & (MAUS_BATCH_TIMELINE | MAUS_BATCH_OVERLAY)),
            L"Invalid event batch");
    require(batch.chunk_offset <= batch.transaction_event_count &&
                events.size() <=
                    batch.transaction_event_count - batch.chunk_offset,
            L"Invalid transaction count");
    uint64_t previous = 0;
    bool first = true;
    for (const auto &event : events) {
      validate_event(event);
      require(event.event_index < batch.source_event_count &&
                  (first || event.event_index > previous),
              L"Invalid event source index");
      previous = event.event_index;
      first = false;
    }
    if (!events.empty())
      require(batch.first_source_index == events.front().event_index,
              L"Wrong first source index");
    bool capture = packet.kind == MAUS_UPDATE_CAPTURE;
    const auto invalidate = [&] {
      if (batch.flags & MAUS_BATCH_TIMELINE)
        timeline->invalidate_transaction(batch.batch_sequence);
      if (batch.flags & MAUS_BATCH_OVERLAY)
        overlay->invalidate_transaction(batch.batch_sequence);
    };
    // Value/sequence checks on every target precede all raster mutations.
    try {
      if (batch.flags & MAUS_BATCH_TIMELINE)
        timeline->validate_batch(identity, batch, events, capture);
      if (batch.flags & MAUS_BATCH_OVERLAY) {
        auto result =
            overlay->validate_batch(identity, batch, events.data(), capture);
        require(result == MAUS_OK, L"Overlay batch preflight failed", result);
      }
    } catch (const Error &error) {
      if (error.result == MAUS_E_ARGUMENT && !(batch.flags & MAUS_BATCH_FIRST))
        invalidate();
      throw;
    }
    try {
      if (batch.flags & MAUS_BATCH_TIMELINE)
        timeline->batch(identity, batch, events, capture);
      if (batch.flags & MAUS_BATCH_OVERLAY) {
        auto result = overlay->batch(identity, batch, events.data(), capture);
        require(result == MAUS_OK, L"Overlay batch failed", result);
      }
    } catch (...) {
      invalidate();
      throw;
    }
    break;
  }
  case MAUS_UPDATE_OVERLAY:
    require(overlay->configure(identity, body.pod<MausOverlayV1>()) == MAUS_OK,
            L"Overlay configuration failed", MAUS_E_NATIVE);
    break;
  case MAUS_UPDATE_PICK_RESULT: {
    auto value = body.pod<MausPickResultV1>();
    if (value.surface == MAUS_SURFACE_TIMELINE)
      timeline->pick(identity, value);
    else if (value.surface == MAUS_SURFACE_OVERLAY) {
      const auto result = overlay->pick_result(identity, value);
      require(result == MAUS_OK, L"Overlay pick failed", result);
    }
    else
      throw Error(MAUS_E_ARGUMENT, L"Unknown pick surface");
    break;
  }
  case MAUS_UPDATE_FOCUS: {
    auto value = body.pod<MausFocusV1>();
    auto description=body.text(value.accessible_description);
    auto help=body.text(value.help);
    const HWND target=node_focus_surface(timeline->window(),overlay->hit_hwnd(),GetFocus());
    if (value.target == MAUS_FOCUS_PROPERTIES)
      SetFocus(controls.at(101));
    else if (value.target == MAUS_FOCUS_HOST)
      SetFocus(window);
    else if (value.target == MAUS_FOCUS_NEXT_CONTROL ||
             value.target == MAUS_FOCUS_PREVIOUS_CONTROL)
      SetFocus(GetNextDlgTabItem(window, timeline->window(),
                                 value.target == MAUS_FOCUS_PREVIOUS_CONTROL));
    else if(value.target==MAUS_FOCUS_NODE&&target==overlay->hit_hwnd())
      overlay->focus(value);
    else
      timeline->focus(value);
    if(value.target!=MAUS_FOCUS_NODE)overlay->focus(value);
    if(value.target==MAUS_FOCUS_NODE||value.target==MAUS_FOCUS_TIMELINE) {
      auto result=describe_accessibility(
          value.target==MAUS_FOCUS_NODE?target:timeline->window(),
          (value.flags&MAUS_FOCUS_HAS_INDEX)?value.event_index:UINT64_MAX,
          description,help);
      require(SUCCEEDED(result),L"Update contextual accessibility focus",MAUS_E_NATIVE);
    }
    break;
  }
  case MAUS_UPDATE_PROPERTY_EVENT: {
    auto next = body.pod<MausPropertyEventV1>();
    require(next.edit_revision == identity.edit_revision,
            L"Stale property event", MAUS_E_STALE);
    validate_event(next.event);
    auto original_id = window_text(body.text(next.original_id));
    property = next;
    update_property_controls(*this);
    timeline->property(next.event, original_id);
    break;
  }
  case MAUS_UPDATE_DIALOG:
    dialogs->show(body.pod<MausDialogV1>(), body);
    break;
  case MAUS_UPDATE_DIALOG_PREVIEW:
    dialogs->preview(body.pod<MausDialogPreviewV1>(), body);
    break;
  case MAUS_UPDATE_DIALOG_CLOSE:
    dialogs->close(body.pod<MausDialogReplyV1>().dialog_id);
    break;
  case MAUS_UPDATE_COMMAND_RESULT: {
    auto result = body.pod<MausCommandResultV1>();
    auto message = body.text(result.message);
    window_text(message);
    if (result.result < 0) {
      timeline->cancel();
      overlay->cancel();
      SetWindowTextW(controls.at(MAUS_CONTROL_STATUS), message.c_str());
    }
    break;
  }
  default:
    throw Error(MAUS_E_UNSUPPORTED, L"Unknown native update kind");
  }
}
bool Host::keyboard(MSG &message) {
  if (!ready || closing ||
      (message.message != WM_KEYDOWN && message.message != WM_SYSKEYDOWN))
    return false;
  if (dialogs->keyboard(message))
    return true;
  if (message.hwnd != window && !IsChild(window, message.hwnd))
    return false;
  wchar_t name[32]{};
  GetClassNameW(message.hwnd, name, 32);
  const bool text =
      wcscmp(name, L"Edit") == 0 || wcscmp(name, L"ComboBox") == 0;
  if (message.hwnd == timeline->window() && message.wParam == VK_ESCAPE)
    return false;
  if (message.wParam == VK_ESCAPE) {
    const int control = GetDlgCtrlID(message.hwnd);
    if ((control >= 101 && control <= 109) ||
        control == MAUS_CONTROL_APPLY_EVENT) {
      timeline->cancel();
      SetFocus(timeline->window());
    }
    action(MAUS_COMMAND_STOP);
    return true;
  }
  const bool global_text_shortcut =
      text && (GetKeyState(VK_CONTROL) & 0x8000) &&
      (message.wParam == 'N' || message.wParam == 'O' ||
       message.wParam == 'S' || message.wParam == 'R');
  if ((!text || global_text_shortcut) && accelerators &&
      TranslateAcceleratorW(window, accelerators, &message))
    return true;
  if (message.hwnd == timeline->window())
    return false; // custom Tab/arrows/Enter semantics
  return IsDialogMessageW(window, &message) != FALSE;
}
LRESULT CALLBACK Host::keyboard_proc(int code, WPARAM w, LPARAM l) noexcept {
  if (code >= 0 && w == PM_REMOVE) {
    try {
      auto &message = *reinterpret_cast<MSG *>(l);
      // Native dialog routing may enter a nested file-picker message pump.
      // Do not hold a registry lock across any window-procedure dispatch.
      std::vector<Host *> snapshot;
      {
        std::lock_guard<std::mutex> lock(registry_mutex);
        // A different owner can delete its Host as soon as this lock releases.
        // Only this thread's hosts are safe to retain for subsequent routing.
        for (auto *item : hosts)
          if (item->owner == GetCurrentThreadId())
            snapshot.push_back(item);
      }
      for (auto *item : snapshot) {
        {
          std::lock_guard<std::mutex> lock(registry_mutex);
          // Nested routing can destroy a later snapshot entry. Its address may
          // then be reused by another owner before this loop reaches it.
          if (!hosts.count(item) || item->owner != GetCurrentThreadId())
            continue;
        }
        if (item->keyboard(message)) {
          message.message = WM_NULL;
          message.wParam = message.lParam = 0;
          break;
        }
      }
    } catch (...) {
    }
  }
  return CallNextHookEx(nullptr, code, w, l);
}
LRESULT CALLBACK Host::procedure(HWND window, UINT message, WPARAM w,
                                 LPARAM l) noexcept {
  auto *item =
      reinterpret_cast<Host *>(GetWindowLongPtrW(window, GWLP_USERDATA));
  if (message == WM_NCCREATE) {
    item = static_cast<Host *>(
        reinterpret_cast<CREATESTRUCTW *>(l)->lpCreateParams);
    SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(item));
  }
  try {
    if (item && item->ready && !item->closing) {
      LRESULT accessible_result = 0;
      if (item->timeline->handle_message(window, message, w, l,
                                         accessible_result))
        return accessible_result;
      if (item->overlay->accessibility_message(window, message, w, l,
                                               accessible_result))
        return accessible_result;
      if (message == WM_GETMINMAXINFO) {
        auto size = minimum_host_size(*item);
        auto *limits = reinterpret_cast<MINMAXINFO *>(l);
        limits->ptMinTrackSize = {size.cx, size.cy};
        return 0;
      }
      if (message == WAKE_MESSAGE) {
        item->wake();
        return 0;
      }
      if (message == WM_CLOSE) {
        item->action(MAUS_COMMAND_CLOSE, MAUS_SOURCE_SYSTEM);
        return 0;
      }
      if (message == WM_SIZE) {
        layout_controls(*item);
        item->command(MAUS_COMMAND_VIEWPORT,
                      MausViewportCommandV1{item->context(),
                                            item->timeline->viewport_value()});
        return 0;
      }
      if (message == WM_COMMAND) {
        if (!item->applying)
          handle_control(*item, LOWORD(w), HIWORD(w),
                         reinterpret_cast<HWND>(l));
        return 0;
      }
      if (message == WM_HSCROLL &&
          reinterpret_cast<HWND>(l) ==
              item->controls.at(MAUS_CONTROL_OPACITY)) {
        if (!item->applying) {
          MausValueV1 value{};
          value.kind = MAUS_VALUE_F64;
          value.data.f64 = static_cast<double>(SendMessageW(
                               reinterpret_cast<HWND>(l), TBM_GETPOS, 0, 0)) /
                           100;
          item->value_command(MAUS_COMMAND_OPACITY, value);
        }
        return 0;
      }
      if (message == WM_CTLCOLORSTATIC) {
        SetTextColor(reinterpret_cast<HDC>(w), RGB(241, 240, 247));
        SetBkColor(reinterpret_cast<HDC>(w), RGB(26, 26, 46));
        return reinterpret_cast<LRESULT>(item->background);
      }
      if (message == WM_DPICHANGED) {
        update_dpi(*item, HIWORD(w));
        auto *rect = reinterpret_cast<RECT *>(l);
        SetWindowPos(window, nullptr, rect->left, rect->top,
                     rect->right - rect->left, rect->bottom - rect->top,
                     SWP_NOZORDER | SWP_NOACTIVATE);
        layout_controls(*item);
        return 0;
      }
    }
  } catch (const Error &failure) {
    if (item) {
      if (message == WM_COMMAND &&
          (failure.result == MAUS_E_ARGUMENT || failure.result == MAUS_E_TEXT ||
           failure.result == MAUS_E_STALE || failure.result == MAUS_E_BUSY)) {
        // Invalid user-entered values remain editable; native infrastructure
        // failures still request the reserved service stop.
        SetWindowTextW(item->controls.at(MAUS_CONTROL_STATUS),
                       failure.message.c_str());
      } else
        item->fail(failure.result, failure.message.c_str());
    }
  } catch (...) {
    if (item)
      item->fail(MAUS_E_INTERNAL, L"Native window procedure failed");
  }
  return DefWindowProcW(window, message, w, l);
}
void Host::close() noexcept {
  if (closing)
    return;
  closing = true;
  ready = false;
  if (keyboard_hook) {
    UnhookWindowsHookEx(keyboard_hook);
    keyboard_hook = nullptr;
  }
  {
    std::lock_guard<std::mutex> lock(registry_mutex);
    hosts.erase(this);
  }
  if (dialogs)
    dialogs->cancel_all();
  dialogs.reset();
  if (overlay)
    overlay->close();
  overlay.reset();
  if (timeline)
    timeline->cancel();
  timeline.reset();
  if (window)
    DestroyWindow(window);
  window = nullptr;
  if (accelerators)
    DestroyAcceleratorTable(accelerators);
  accelerators = nullptr;
  if (font)
    DeleteObject(font);
  font = nullptr;
  if (background)
    DeleteObject(background);
  background = nullptr;
  if (atom)
    UnregisterClassW(class_name.c_str(), module);
  if (com_initialized) {
    CoUninitialize();
    com_initialized = false;
  }
  atom = 0;
  blobs.clear();
  queue.clear();
  stop.reset();
  create.wake = nullptr;
  create.context = nullptr;
}
} // namespace maus::nativewin
extern "C" {
MAUS_API MausResult MAUS_CALL maus_ui_get_abi(MausAbiInfoV1 *info) noexcept {
  return guarded(nullptr, [&] {
    output_header(info);
    *info = {sizeof(*info),
             MAUS_ABI_V1,
             64,
             1,
             MAUS_MAX_PACKET_BYTES,
             MAUS_MAX_COMMAND_BYTES,
             MAUS_MAX_EVENT_BATCH,
             MAUS_MAX_QUEUE_BYTES,
             MAUS_CAP_HOST | MAUS_CAP_TIMELINE | MAUS_CAP_OVERLAY |
                 MAUS_CAP_DIALOGS | MAUS_CAP_FRAMES | MAUS_CAP_ACCESSIBILITY};
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_create(const MausCreateV1 *options,
                                             const void *blob, uint32_t bytes,
                                             MausUiHandle *output) noexcept {
  if (output)
    *output = nullptr;
  return guarded(nullptr, [&] {
    require(output && options, L"Missing UI create input");
    require(options->struct_bytes == sizeof(*options) &&
                options->abi_version == MAUS_ABI_V1,
            L"Invalid UI ABI", MAUS_E_VERSION);
    auto value = *options;
    require(value.wake && value.instance_token, L"Missing wake/instance token");
    if (!value.queue_commands)
      value.queue_commands = MAUS_MAX_QUEUE_COMMANDS;
    if (!value.queue_bytes)
      value.queue_bytes = MAUS_MAX_QUEUE_BYTES;
    require(value.queue_commands >= MAUS_MIN_QUEUE_COMMANDS &&
                value.queue_commands <= MAUS_MAX_QUEUE_COMMANDS &&
                value.queue_bytes >= MAUS_MIN_QUEUE_BYTES &&
                value.queue_bytes <= MAUS_MAX_QUEUE_BYTES,
            L"Invalid native queue limits");
    Body body(blob, bytes);
    auto title = body.text(value.title);
    require(title.find(L'\0') == std::wstring::npos,
            L"Embedded NUL in window title", MAUS_E_TEXT);
    auto result = std::make_unique<MausUiOpaque>();
    result->host = std::make_unique<Host>(value, title);
    {
      std::lock_guard<std::mutex> lock(registry_mutex);
      handles.insert(result.get());
    }
    *output = result.release();
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_apply(MausUiHandle handle,
                                            const MausPacketV1 *packet,
                                            uint32_t bytes) noexcept {
  return guarded(handle, [&] {
    auto &item = host(handle);
    require(packet && bytes >= sizeof(*packet) &&
                bytes <= MAUS_MAX_PACKET_BYTES,
            L"Invalid packet bytes");
    MausPacketV1 header;
    memcpy(&header, packet, sizeof(header));
    require(header.abi_version == MAUS_ABI_V1 &&
                header.struct_bytes == sizeof(header),
            L"Invalid packet ABI", MAUS_E_VERSION);
    require(header.payload_bytes == bytes - sizeof(header),
            L"Packet length mismatch");
    Body body(reinterpret_cast<const uint8_t *>(packet) + sizeof(header),
              header.payload_bytes);
    item.apply(header, body);
  });
}
MAUS_API MausResult MAUS_CALL
maus_ui_next_command(MausUiHandle handle, void *buffer, uint32_t capacity,
                     uint32_t *required) noexcept {
  MausResult result = MAUS_OK;
  auto status = guarded(
      handle, [&] { result = host(handle).next(buffer, capacity, required); });
  return status == MAUS_OK ? result : status;
}
MAUS_API MausResult MAUS_CALL maus_ui_copy_error(MausUiHandle handle,
                                                 uint16_t *buffer,
                                                 uint32_t capacity,
                                                 uint32_t *required) noexcept {
  if (!handle)
    return copy_error(ui_error, buffer, capacity, required);
  MausResult result = MAUS_OK;
  auto status = guarded(handle, [&] {
    result = copy_error(host(handle).error, buffer, capacity, required);
  });
  return status == MAUS_OK ? result : status;
}
MAUS_API MausResult MAUS_CALL maus_ui_get_diagnostics(
    MausUiHandle handle, MausDiagnosticsV1 *output) noexcept {
  return guarded(handle, [&] {
    auto &item = host(handle);
    output_header(output);
    MausDiagnosticsV1 value{};
    value.struct_bytes = sizeof(value);
    value.abi_version = MAUS_ABI_V1;
    value.instance_token = item.create.instance_token;
    value.owner_thread_id = item.owner;
    value.process_id = GetCurrentProcessId();
    value.host_hwnd = reinterpret_cast<uint64_t>(item.window);
    value.overlay_hwnd =
        reinterpret_cast<uint64_t>(item.overlay->visual_hwnd());
    value.hit_hwnd = reinterpret_cast<uint64_t>(item.overlay->hit_hwnd());
    value.document_token = item.identity.document_token;
    value.view_revision = item.identity.view_revision;
    value.timeline_receipt = item.timeline->receipt();
    value.overlay_receipt = item.overlay->receipt();
    value.paint_count =
        value.timeline_receipt.paint_count + value.overlay_receipt.paint_count;
    value.owned_cache_bytes = item.timeline->owned_bytes();
    value.owned_raster_bytes = item.overlay->owned_bytes();
    for (const auto &pair : item.blobs)
      value.owned_blob_bytes += pair.second.bytes.capacity();
    {
      std::lock_guard<std::mutex> lock(item.queue_mutex);
      value.queued_commands =
          static_cast<uint32_t>(item.queue.size() + (item.stop ? 1 : 0));
      value.queued_bytes = static_cast<uint32_t>(
          item.queue_bytes + (item.stop ? item.stop->size() : 0));
      value.wake_armed = item.wake_armed;
    }
    value.capture_owned =
        item.overlay->owns_capture() || GetCapture() == item.timeline->window();
    value.windows_visible = IsWindowVisible(item.window);
    value.sticky_failure = item.sticky_failure;
    LARGE_INTEGER frequency;
    QueryPerformanceFrequency(&frequency);
    value.qpc_frequency = frequency.QuadPart;
    // Independent receipts avoid falsely equating offscreen/empty processing
    // with pixels.
    *output = value;
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_destroy(MausUiHandle *handle) noexcept {
  if (!handle)
    return MAUS_E_ARGUMENT;
  if (!*handle)
    return MAUS_OK;
  return guarded(*handle, [&] {
    host(*handle);
    auto *item = *handle;
    {
      std::lock_guard<std::mutex> lock(registry_mutex);
      handles.erase(item);
    }
    delete item;
    *handle = nullptr;
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_blob_begin(MausUiHandle handle,
                                                 const MausBlobInfoV1 *info,
                                                 uint64_t *token) noexcept {
  if (token)
    *token = 0;
  return guarded(handle, [&] {
    auto &item = host(handle);
    require(info && token, L"Missing blob input");
    require(info->struct_bytes == sizeof(*info) &&
                info->abi_version == MAUS_ABI_V1,
            L"Invalid blob ABI", MAUS_E_VERSION);
    require(!info->token && !info->flags && info->owner_id &&
                (info->kind == MAUS_BLOB_UTF16 ||
                 info->kind == MAUS_BLOB_UTF16_LIST),
            L"Invalid blob metadata");
    Blob value;
    value.info = *info;
    value.info.token = item.next_blob++;
    const auto created = value.info.token;
    item.blobs.emplace(created, std::move(value));
    *token = created;
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_blob_append(MausUiHandle handle,
                                                  uint64_t token,
                                                  uint64_t offset,
                                                  const void *bytes,
                                                  uint32_t count) noexcept {
  return guarded(handle, [&] {
    auto &value = host(handle).blob(token, false);
    require(!(value.info.flags & MAUS_BLOB_SEALED), L"Immutable blob",
            MAUS_E_BUSY);
    require(count <= MAUS_MAX_PACKET_BYTES && offset == value.bytes.size() &&
                offset <= value.info.total_bytes &&
                count <= value.info.total_bytes - offset && (bytes || !count),
            L"Invalid blob chunk");
    auto *data = static_cast<const uint8_t *>(bytes);
    if (count)
      value.bytes.insert(value.bytes.end(), data, data + count);
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_blob_seal(MausUiHandle handle,
                                                uint64_t token) noexcept {
  return guarded(handle, [&] {
    auto &value = host(handle).blob(token, false);
    validate_blob(value);
    value.info.flags = MAUS_BLOB_SEALED;
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_blob_info(MausUiHandle handle,
                                                uint64_t token,
                                                MausBlobInfoV1 *info) noexcept {
  return guarded(handle, [&] {
    auto &value = host(handle).blob(token, false);
    output_header(info);
    *info = value.info;
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_blob_read(MausUiHandle handle,
                                                uint64_t token, uint64_t offset,
                                                void *buffer, uint32_t capacity,
                                                uint32_t *copied) noexcept {
  if (copied)
    *copied = 0;
  return guarded(handle, [&] {
    auto &value = host(handle).blob(token);
    require(copied && offset <= value.bytes.size() &&
                capacity <= MAUS_MAX_PACKET_BYTES,
            L"Invalid blob read");
    size_t count = std::min<size_t>(capacity, value.bytes.size() -
                                                  static_cast<size_t>(offset));
    require(buffer || !count, L"Missing blob output");
    if (count)
      memcpy(buffer, value.bytes.data() + offset, count);
    *copied = static_cast<uint32_t>(count);
  });
}
MAUS_API MausResult MAUS_CALL maus_ui_blob_release(MausUiHandle handle,
                                                   uint64_t *token) noexcept {
  return guarded(handle, [&] {
    auto &item = host(handle);
    require(token, L"Missing blob token");
    if (!*token)
      return;
    auto &value = item.blob(*token, false);
    if (--value.references == 0)
      item.blobs.erase(*token);
    *token = 0;
  });
}
}
