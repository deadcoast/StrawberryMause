#include "host_internal.h"
#include <cerrno>
#include <commctrl.h>
#include <iomanip>
#include <sstream>

namespace maus::nativewin {
namespace {
constexpr uint32_t EXPORT_BASE = 500, ZOOM = 510, SNAP = 511;
constexpr const wchar_t *ACTIONS[] = {L"click", L"drag", L"release", L"move"};
constexpr const wchar_t *BUTTONS[] = {L"left", L"right", L"middle"};
HWND add(Host &host, uint32_t id, const wchar_t *cls, const wchar_t *text,
         DWORD style) {
  HWND child = CreateWindowExW(
      wcscmp(cls, L"Edit") == 0 ? WS_EX_CLIENTEDGE : 0, cls, text,
      WS_CHILD | WS_VISIBLE | style, 0, 0, 10, 10, host.window,
      reinterpret_cast<HMENU>(static_cast<uintptr_t>(id)), host.module,
      nullptr);
  native_check(child != nullptr, L"Create native control");
  SendMessageW(child, WM_SETFONT, reinterpret_cast<WPARAM>(host.font), TRUE);
  host.controls.emplace(id, child);
  return child;
}
void combo(Host &host, uint32_t id,
           std::initializer_list<const wchar_t *> entries,
           bool editable = false) {
  HWND child =
      add(host, id, L"ComboBox", L"",
          WS_TABSTOP |
              (editable ? CBS_DROPDOWN | CBS_AUTOHSCROLL : CBS_DROPDOWNLIST) |
              WS_VSCROLL);
  for (auto *entry : entries)
    SendMessageW(child, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(entry));
  SendMessageW(child, CB_SETCURSEL, 0, 0);
}
void menu(HMENU bar, const wchar_t *label,
          std::initializer_list<std::pair<uint32_t, const wchar_t *>> items) {
  HMENU popup = CreatePopupMenu();
  native_check(popup != nullptr, L"Create menu");
  for (const auto &item : items)
    native_check(AppendMenuW(popup, MF_STRING, item.first, item.second),
                 L"Append menu");
  native_check(
      AppendMenuW(bar, MF_POPUP, reinterpret_cast<UINT_PTR>(popup), label),
      L"Append menu group");
}
std::wstring number(double value) {
  std::wostringstream stream;
  stream.imbue(std::locale::classic());
  stream << std::setprecision(17) << value;
  return stream.str();
}
uint64_t integer(HWND control) {
  auto text = control_text(control);
  require(!text.empty(), L"An integer is required");
  uint64_t result = 0;
  for (wchar_t character : text) {
    require(character >= L'0' && character <= L'9',
            L"Expected an unsigned integer");
    auto digit = static_cast<uint64_t>(character - L'0');
    require(result <= (UINT64_MAX - digit) / 10, L"Integer overflow");
    result = result * 10 + digit;
  }
  return result;
}
double real(HWND control) {
  auto text = control_text(control);
  std::wistringstream stream(text);
  stream.imbue(std::locale::classic());
  double result = 0;
  stream >> std::noskipws >> result;
  require(stream.eof() && !stream.fail() && std::isfinite(result),
          L"Expected a finite decimal");
  return result;
}
void checked(HWND control, bool value) {
  SendMessageW(control, BM_SETCHECK, value ? BST_CHECKED : BST_UNCHECKED, 0);
}
void set(HWND control, const std::wstring &text) {
  window_text(text);
  native_check(SetWindowTextW(control, text.c_str()), L"Set control text");
}
} // namespace
std::wstring control_text(HWND control) {
  int size = GetWindowTextLengthW(control);
  require(size >= 0, L"Invalid control text length");
  std::wstring result(static_cast<size_t>(size) + 1, L'\0');
  int copied = GetWindowTextW(control, result.data(), size + 1);
  require(copied == size, L"Control text changed during read", MAUS_E_NATIVE);
  result.resize(size);
  return result;
}
void create_controls(Host &h) {
  h.controls.emplace(MAUS_CONTROL_TIMELINE, h.timeline->window());
  SetWindowLongPtrW(h.timeline->window(), GWLP_ID, MAUS_CONTROL_TIMELINE);
  INITCOMMONCONTROLSEX init{sizeof(init), ICC_BAR_CLASSES};
  native_check(InitCommonControlsEx(&init), L"Initialize controls");
  HMENU bar = CreateMenu();
  native_check(bar != nullptr, L"Create menu bar");
  SetMenu(h.window, bar);
  menu(bar, L"&File",
       {{MAUS_COMMAND_NEW, L"&New\tCtrl+N"},
        {MAUS_COMMAND_OPEN, L"&Open...\tCtrl+O"},
        {MAUS_COMMAND_SAVE, L"&Save\tCtrl+S"},
        {MAUS_COMMAND_SAVE_AS, L"Save &as...\tCtrl+Shift+S"},
        {MAUS_COMMAND_RECOVER, L"Recover recording..."},
        {MAUS_COMMAND_REPAIR, L"Inspect damaged file..."},
        {MAUS_COMMAND_MIGRATE, L"Migrate legacy file..."},
        {MAUS_COMMAND_SAVE_VERSION, L"Save version..."},
        {EXPORT_BASE, L"Export portable Maus session..."},
        {EXPORT_BASE + 1, L"Export coordinate JSON..."},
        {EXPORT_BASE + 2, L"Export AppleScript..."},
        {EXPORT_BASE + 3, L"Export MP4 reference canvas..."},
        {MAUS_COMMAND_CLOSE, L"Close"}});
  menu(bar, L"&Edit",
       {{MAUS_COMMAND_UNDO, L"&Undo\tCtrl+Z"},
        {MAUS_COMMAND_REDO, L"&Redo\tCtrl+Y"},
        {MAUS_COMMAND_INSERT, L"Insert event..."},
        {MAUS_COMMAND_DELETE, L"Delete selection\tDelete"},
        {MAUS_COMMAND_MERGE, L"Merge session..."},
        {MAUS_COMMAND_SCALE, L"Scale selection..."},
        {MAUS_COMMAND_SPACE, L"Space selection..."},
        {MAUS_COMMAND_METADATA, L"Session details..."}});
  menu(bar, L"&Playback",
       {{MAUS_COMMAND_RECORD_TOGGLE, L"Record / stop\tCtrl+R"},
        {MAUS_COMMAND_RECORD_PAUSE, L"Pause / resume recording"},
        {MAUS_COMMAND_PLAY_PAUSE, L"Play / pause\tSpace"},
        {MAUS_COMMAND_STOP, L"Stop\tEsc"},
        {MAUS_COMMAND_SET_RANGE, L"Set playback range..."},
        {MAUS_COMMAND_CLEAR_RANGE, L"Clear playback range"}});
  menu(bar, L"E&xtensions",
       {{MAUS_COMMAND_LOAD_PLUGIN, L"Load transform manifest..."},
        {MAUS_COMMAND_MANAGE_PLUGIN, L"Manage plugins..."},
        {MAUS_COMMAND_ANALYZE_PATTERNS, L"Analyze patterns..."},
        {MAUS_COMMAND_PLUGIN_EXPORT, L"Plugin export..."}});
  menu(bar, L"&View",
       {{MAUS_COMMAND_CONTRAST, L"High contrast"},
        {MAUS_COMMAND_OVERLAY_VISIBLE, L"Show overlay"},
        {MAUS_COMMAND_OVERLAY_EDITING, L"Edit overlay"},
        {MAUS_COMMAND_GRID, L"Show grid"},
        {MAUS_COMMAND_NODE_SIZE, L"Node size..."},
        {MAUS_COMMAND_PATH_WIDTH, L"Path width..."}});
  menu(bar, L"&Help", {{MAUS_COMMAND_HELP, L"StrawberryMaus help"}});
  const ACCEL keys[] = {
      {FVIRTKEY | FCONTROL, 'N', MAUS_COMMAND_NEW},
      {FVIRTKEY | FCONTROL, 'O', MAUS_COMMAND_OPEN},
      {FVIRTKEY | FCONTROL | FSHIFT, 'S', MAUS_COMMAND_SAVE_AS},
      {FVIRTKEY | FCONTROL, 'S', MAUS_COMMAND_SAVE},
      {FVIRTKEY | FCONTROL, 'Z', MAUS_COMMAND_UNDO},
      {FVIRTKEY | FCONTROL, 'Y', MAUS_COMMAND_REDO},
      {FVIRTKEY | FCONTROL, 'R', MAUS_COMMAND_RECORD_TOGGLE},
      {FVIRTKEY, VK_SPACE, MAUS_COMMAND_PLAY_PAUSE},
      {FVIRTKEY, VK_ESCAPE, MAUS_COMMAND_STOP},
      {FVIRTKEY, VK_DELETE, MAUS_COMMAND_DELETE}};
  h.accelerators = CreateAcceleratorTableW(const_cast<ACCEL *>(keys),
                                           static_cast<int>(std::size(keys)));
  native_check(h.accelerators != nullptr, L"Create accelerators");
  for (const auto &item :
       std::initializer_list<std::pair<uint32_t, const wchar_t *>>{
           {MAUS_CONTROL_RECORD, L"Record"},
           {MAUS_CONTROL_RECORD_PAUSE, L"Pause recording"},
           {MAUS_CONTROL_PLAY, L"Play"},
           {MAUS_CONTROL_STOP, L"Stop"},
           {MAUS_CONTROL_OPEN, L"Open"},
           {MAUS_CONTROL_SAVE, L"Save"},
           {MAUS_CONTROL_APPLY_EVENT, L"Apply event"},
           {MAUS_CONTROL_DELETE, L"Delete"}})
    add(h, item.first, L"Button", item.second, WS_TABSTOP | BS_PUSHBUTTON);
  combo(h, MAUS_CONTROL_DISPLAY, {});
  combo(h, MAUS_CONTROL_SPEED, {L"0.25", L"0.5", L"1", L"1.5", L"2", L"4"});
  auto opacity = add(h, MAUS_CONTROL_OPACITY, TRACKBAR_CLASSW,
                     L"Overlay opacity", WS_TABSTOP | TBS_HORZ | TBS_NOTICKS);
  SendMessageW(opacity, TBM_SETRANGE, FALSE, MAKELPARAM(10, 100));
  SendMessageW(opacity, TBM_SETPOS, TRUE, 75);
  combo(h, MAUS_CONTROL_NODE_SIZE,
        {L"8", L"10", L"12", L"14", L"16", L"18", L"20"}, true);
  combo(h, MAUS_CONTROL_PATH_WIDTH, {L"1", L"2", L"3", L"4"}, true);
  combo(h, ZOOM, {L"1 s", L"5 s", L"10 s", L"30 s", L"1 min", L"5 min"});
  combo(h, SNAP, {L"Off", L"1 ms", L"10 ms", L"50 ms", L"100 ms"});
  SendMessageW(h.controls.at(SNAP), CB_SETCURSEL, 2, 0);
  for (const auto &item :
       std::initializer_list<std::pair<uint32_t, const wchar_t *>>{
           {MAUS_CONTROL_LOOP, L"Loop"},
           {MAUS_CONTROL_OVERLAY_VISIBLE, L"Overlay"},
           {MAUS_CONTROL_OVERLAY_EDITING, L"Edit overlay"},
           {MAUS_CONTROL_GRID, L"Grid"},
           {MAUS_CONTROL_CONTRAST, L"High contrast"}})
    add(h, item.first, L"Button", item.second, WS_TABSTOP | BS_AUTOCHECKBOX);
  for (uint32_t id : {MAUS_CONTROL_STATUS, MAUS_CONTROL_POSITION,
                      MAUS_CONTROL_DURATION, MAUS_CONTROL_EVENT_COUNT})
    add(h, id, L"Static", L"", SS_LEFT);
  add(h, MAUS_CONTROL_PROPERTIES, L"Static", L"Event properties", SS_LEFT);
  for (uint32_t id = 101; id <= 103; ++id)
    add(h, id, L"Edit", L"0", WS_TABSTOP | ES_AUTOHSCROLL);
  combo(h, 104, {ACTIONS[0], ACTIONS[1], ACTIONS[2], ACTIONS[3]});
  combo(h, 105, {BUTTONS[0], BUTTONS[1], BUTTONS[2]});
  for (uint32_t i = 0; i < 4; ++i)
    add(h, 106 + i, L"Button",
        std::initializer_list<const wchar_t *>{L"Shift", L"Ctrl", L"Alt",
                                               L"Cmd"}
            .begin()[i],
        WS_TABSTOP | BS_AUTOCHECKBOX);
  add(h, 201, L"Static", L"Time ms", SS_LEFT);
  add(h, 202, L"Static", L"X", SS_LEFT);
  add(h, 203, L"Static", L"Y", SS_LEFT);
  add(h, 204, L"Static", L"Speed", SS_LEFT);
  add(h, 205, L"Static", L"Opacity", SS_LEFT);
  add(h, 206, L"Static", L"Node size", SS_LEFT);
  add(h, 207, L"Static", L"Path width", SS_LEFT);
  add(h, 208, L"Static", L"View", SS_LEFT);
  add(h, 209, L"Static", L"Snap", SS_LEFT);
  const std::map<uint32_t, std::wstring> names = {
      {MAUS_CONTROL_STATUS, L"Status"},
      {MAUS_CONTROL_RECORD, L"Record or stop recording"},
      {MAUS_CONTROL_RECORD_PAUSE, L"Pause or resume recording"},
      {MAUS_CONTROL_PLAY, L"Play or pause"},
      {MAUS_CONTROL_DISPLAY, L"Recording display"},
      {MAUS_CONTROL_POSITION, L"Playback position milliseconds"},
      {MAUS_CONTROL_DURATION, L"Session duration milliseconds"},
      {MAUS_CONTROL_EVENT_COUNT, L"Accepted event count"},
      {MAUS_CONTROL_SPEED, L"Playback speed"},
      {MAUS_CONTROL_OPACITY, L"Overlay opacity percent"},
      {MAUS_CONTROL_NODE_SIZE, L"Node diameter in logical pixels"},
      {MAUS_CONTROL_PATH_WIDTH, L"Path width in logical pixels"},
      {101, L"Event time milliseconds"},
      {102, L"Normalized X coordinate"},
      {103, L"Normalized Y coordinate"},
      {104, L"Mouse action"},
      {105, L"Mouse button"},
      {ZOOM, L"Timeline visible span"},
      {SNAP, L"Timeline snap interval"}};
  for (const auto &control : h.controls) {
    if (control.first == MAUS_CONTROL_TIMELINE)
      continue;
    auto name = names.find(control.first);
    std::wstring label =
        name == names.end() ? control_text(control.second) : name->second;
    if (!label.empty())
      require(SUCCEEDED(annotate_control(control.second, label, L"")),
              L"Annotate native accessible control", MAUS_E_NATIVE);
  }
  update_state_controls(h);
}
void update_dpi(Host &h, UINT dpi) {
  require(dpi >= 48 && dpi <= 768, L"Invalid host DPI");
  HFONT next = CreateFontW(-MulDiv(14, static_cast<int>(dpi), 96), 0, 0, 0,
                           FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                           OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                           CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
  native_check(next != nullptr, L"Create scaled host font");
  HFONT old = h.font;
  h.font = next;
  h.dpi = dpi;
  for (const auto &item : h.controls)
    SendMessageW(item.second, WM_SETFONT, reinterpret_cast<WPARAM>(next), TRUE);
  if (old)
    DeleteObject(old);
  if (h.timeline)
    h.timeline->dpi(dpi);
}
SIZE minimum_host_size(const Host &h) {
  RECT frame{0, 0, MulDiv(740, static_cast<int>(h.dpi), 96),
             MulDiv(500, static_cast<int>(h.dpi), 96)};
  native_check(AdjustWindowRectExForDpi(
                   &frame, WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, TRUE,
                   WS_EX_APPWINDOW | WS_EX_CONTROLPARENT, h.dpi),
               L"Calculate host minimum size");
  return {frame.right - frame.left, frame.bottom - frame.top};
}
void layout_controls(Host &h) {
  RECT rect{};
  GetClientRect(h.window, &rect);
  const auto px = [&](int dip) {
    return MulDiv(dip, static_cast<int>(h.dpi), 96);
  };
  int width = MulDiv(rect.right, 96, static_cast<int>(h.dpi));
  int height = MulDiv(rect.bottom, 96, static_cast<int>(h.dpi));
  if (width <= 0 || height <= 0)
    return;
  auto at = [&](uint32_t id, int x, int y, int w, int tall = 26) {
    auto found = h.controls.find(id);
    if (found != h.controls.end())
      MoveWindow(found->second, px(x), px(y), px(w), px(tall), TRUE);
  };
  int x = 12;
  for (uint32_t id :
       {MAUS_CONTROL_RECORD, MAUS_CONTROL_RECORD_PAUSE, MAUS_CONTROL_PLAY,
        MAUS_CONTROL_STOP, MAUS_CONTROL_OPEN, MAUS_CONTROL_SAVE}) {
    int w = id == MAUS_CONTROL_RECORD_PAUSE ? 130 : 72;
    at(id, x, 10, w);
    x += w + 6;
  }
  at(MAUS_CONTROL_DISPLAY, x, 10, std::max(100, width - x - 12), 250);
  at(204, 12, 46, 44);
  at(MAUS_CONTROL_SPEED, 58, 42, 62, 220);
  at(MAUS_CONTROL_LOOP, 128, 44, 64);
  at(MAUS_CONTROL_OVERLAY_VISIBLE, 200, 44, 82);
  at(MAUS_CONTROL_OVERLAY_EDITING, 288, 44, 104);
  at(MAUS_CONTROL_GRID, 398, 44, 54);
  at(205, 462, 46, 52);
  at(MAUS_CONTROL_OPACITY, 516, 42, 75, 26);
  at(MAUS_CONTROL_CONTRAST, 570, 76, 150);
  at(206, 12, 78, 66);
  at(MAUS_CONTROL_NODE_SIZE, 80, 74, 56, 240);
  at(207, 146, 78, 70);
  at(MAUS_CONTROL_PATH_WIDTH, 218, 74, 56, 170);
  at(208, 290, 78, 34);
  at(ZOOM, 326, 74, 88, 240);
  at(209, 426, 78, 36);
  at(SNAP, 464, 74, 88, 210);
  int column = (width - 36) / 3;
  at(MAUS_CONTROL_POSITION, 12, 108, column);
  at(MAUS_CONTROL_DURATION, 18 + column, 108, column);
  at(MAUS_CONTROL_EVENT_COUNT, 24 + column * 2, 108, column);
  h.timeline->resize(px(12), px(140), px(width - 24), px(204));
  at(MAUS_CONTROL_PROPERTIES, 12, 356, width - 24);
  at(201, 12, 386, 60);
  at(101, 76, 382, 170);
  at(202, 258, 386, 18);
  at(102, 278, 382, 180);
  at(203, 470, 386, 18);
  at(103, 490, 382, 180);
  at(104, 12, 416, 95, 170);
  at(105, 114, 416, 95, 150);
  for (uint32_t i = 0; i < 4; ++i)
    at(106 + i, 222 + static_cast<int>(i) * 64, 416, 62);
  at(MAUS_CONTROL_APPLY_EVENT, 490, 414, 110);
  at(MAUS_CONTROL_DELETE, 610, 414, 90);
  at(MAUS_CONTROL_STATUS, 12, height - 28, width - 24, 24);
}
void apply_control(Host &h, const MausControlV1 &control, const Body &body) {
  auto label = window_text(body.text(control.label));
  if (control.control_id >= 0x1000) {
    EnableMenuItem(
        GetMenu(h.window), control.control_id,
        MF_BYCOMMAND |
            ((control.flags & MAUS_CONTROL_ENABLED) ? MF_ENABLED : MF_GRAYED));
    return;
  }
  if (control.control_id == MAUS_CONTROL_TITLE) {
    set(h.window, label);
    ShowWindow(h.window, (control.flags & MAUS_CONTROL_VISIBLE)
                             ? SW_SHOWNOACTIVATE
                             : SW_HIDE);
    return;
  }
  auto found = h.controls.find(control.control_id);
  require(found != h.controls.end(), L"Unknown control ID");
  HWND child = found->second;
  if (control.accessible_name.length_units)
    require(SUCCEEDED(annotate_control(
                child, body.text(control.accessible_name), L"")),
            L"Update accessible control name", MAUS_E_NATIVE);
  if (control.value.kind == MAUS_VALUE_TEXT ||
      control.value.kind == MAUS_VALUE_TEXT_TOKEN)
    label = window_text(h.value_text(control.value, body));
  else if (control.value.kind == MAUS_VALUE_U64)
    label = std::to_wstring(control.value.data.u64);
  else if (control.value.kind == MAUS_VALUE_I64)
    label = std::to_wstring(control.value.data.i64);
  else if (control.value.kind == MAUS_VALUE_F64) {
    require(std::isfinite(control.value.data.f64), L"Nonfinite control value");
    label = number(control.value.data.f64);
  }
  if (control.value.kind == MAUS_VALUE_TEXT_TOKEN) {
    ++h.blob(control.value.data.u64).references;
  }
  auto old = h.control_tokens.find(control.control_id);
  if (old != h.control_tokens.end()) {
    auto token = h.blobs.find(old->second);
    if (token != h.blobs.end() && --token->second.references == 0)
      h.blobs.erase(token);
    h.control_tokens.erase(old);
  }
  if (control.value.kind == MAUS_VALUE_TEXT_TOKEN)
    h.control_tokens[control.control_id] = control.value.data.u64;
  wchar_t class_name[32]{};
  GetClassNameW(child, class_name, 32);
  if (wcscmp(class_name, L"ComboBox") == 0) {
    auto index =
        SendMessageW(child, CB_FINDSTRINGEXACT, static_cast<WPARAM>(-1),
                     reinterpret_cast<LPARAM>(label.c_str()));
    if (index >= 0)
      SendMessageW(child, CB_SETCURSEL, index, 0);
  } else if (control.label.length_units ||
             (control.value.kind != MAUS_VALUE_NONE &&
              control.value.kind != MAUS_VALUE_BOOL))
    set(child, label);
  EnableWindow(child, (control.flags & MAUS_CONTROL_ENABLED) != 0);
  ShowWindow(child,
             (control.flags & MAUS_CONTROL_VISIBLE) ? SW_SHOWNA : SW_HIDE);
  checked(child, control.value.kind == MAUS_VALUE_BOOL
                     ? control.value.data.u64 != 0
                     : (control.flags & MAUS_CONTROL_CHECKED) != 0);
  SendMessageW(child, EM_SETREADONLY,
               (control.flags & MAUS_CONTROL_READONLY) != 0, 0);
}
void update_state_controls(Host &h) {
  const auto &prior = h.control_state;
  const bool changed = !h.has_control_state ||
                       prior.transport != h.state.transport ||
                       prior.flags != h.state.flags ||
                       prior.selection_count != h.state.selection_count ||
                       (prior.event_count != 0) != (h.state.event_count != 0) ||
                       prior.speed != h.state.speed ||
                       prior.overlay_opacity != h.state.overlay_opacity ||
                       prior.node_size_dip != h.state.node_size_dip ||
                       prior.path_width_dip != h.state.path_width_dip;
  const uint64_t now = GetTickCount64();
  if (changed || now - h.readout_tick >= 100) {
    set(h.controls.at(MAUS_CONTROL_POSITION),
        std::to_wstring(h.state.position_ms) + L" ms");
    set(h.controls.at(MAUS_CONTROL_DURATION),
        L"/ " + std::to_wstring(h.state.duration_ms) + L" ms");
    set(h.controls.at(MAUS_CONTROL_EVENT_COUNT),
        std::to_wstring(h.state.event_count) + L" events");
    h.readout_tick = now;
  }
  if (!changed)
    return;
  h.control_state = h.state;
  h.has_control_state = true;
  const bool idle =
      h.state.transport == MAUS_IDLE || h.state.transport == MAUS_ERROR;
  const bool recording = h.state.transport == MAUS_RECORDING ||
                         h.state.transport == MAUS_RECORD_PAUSE_PENDING ||
                         h.state.transport == MAUS_RECORD_PAUSED ||
                         h.state.transport == MAUS_RECORD_RESUME_PENDING;
  auto enable = [&](uint32_t id, bool value) {
    auto it = h.controls.find(id);
    if (it != h.controls.end())
      EnableWindow(it->second, value && !h.mutation_failed);
  };
  for (uint32_t id : {MAUS_CONTROL_OPEN, MAUS_CONTROL_SAVE,
                      MAUS_CONTROL_DISPLAY, MAUS_CONTROL_OVERLAY_EDITING})
    enable(id, idle);
  enable(MAUS_CONTROL_RECORD, idle || recording);
  enable(MAUS_CONTROL_RECORD_PAUSE, recording);
  enable(MAUS_CONTROL_OPACITY, (h.state.flags & MAUS_OVERLAY_EDITING) == 0);
  enable(MAUS_CONTROL_SPEED, h.state.transport != MAUS_PLAYING &&
                                 h.state.transport != MAUS_PLAY_PAUSED &&
                                 h.state.transport != MAUS_STOPPING);
  enable(MAUS_CONTROL_LOOP, h.state.transport != MAUS_PLAYING &&
                                h.state.transport != MAUS_PLAY_PAUSED &&
                                h.state.transport != MAUS_STOPPING);
  enable(MAUS_CONTROL_STOP, !idle);
  enable(MAUS_CONTROL_PLAY, (idle && h.state.event_count) ||
                                h.state.transport == MAUS_PLAYING ||
                                h.state.transport == MAUS_PLAY_PAUSED);
  for (uint32_t id = 101; id <= 109; ++id)
    enable(id, idle && h.state.selection_count == 1 &&
                   !(h.state.flags & MAUS_PREVIEW_ONLY));
  enable(MAUS_CONTROL_APPLY_EVENT, idle && h.state.selection_count == 1);
  enable(MAUS_CONTROL_DELETE, idle && h.state.selection_count > 0);
  set(h.controls.at(MAUS_CONTROL_RECORD),
      recording ? L"Stop record" : L"Record");
  set(h.controls.at(MAUS_CONTROL_PLAY),
      h.state.transport == MAUS_PLAYING ? L"Pause" : L"Play");
  set(h.controls.at(MAUS_CONTROL_RECORD_PAUSE),
      h.state.transport == MAUS_RECORD_PAUSED           ? L"Resume recording"
      : h.state.transport == MAUS_RECORD_PAUSE_PENDING  ? L"Pausing..."
      : h.state.transport == MAUS_RECORD_RESUME_PENDING ? L"Resuming..."
                                                        : L"Pause recording");
  checked(h.controls.at(MAUS_CONTROL_LOOP), (h.state.flags & MAUS_LOOP) != 0);
  checked(h.controls.at(MAUS_CONTROL_OVERLAY_VISIBLE),
          (h.state.flags & MAUS_OVERLAY_VISIBLE) != 0);
  checked(h.controls.at(MAUS_CONTROL_OVERLAY_EDITING),
          (h.state.flags & MAUS_OVERLAY_EDITING) != 0);
  checked(h.controls.at(MAUS_CONTROL_GRID),
          (h.state.flags & MAUS_GRID_VISIBLE) != 0);
  checked(h.controls.at(MAUS_CONTROL_CONTRAST),
          (h.state.flags & MAUS_HIGH_CONTRAST) != 0);
  for (const auto &scalar : std::initializer_list<std::pair<uint32_t, double>>{
           {MAUS_CONTROL_SPEED, h.state.speed},
           {MAUS_CONTROL_NODE_SIZE, h.state.node_size_dip},
           {MAUS_CONTROL_PATH_WIDTH, h.state.path_width_dip}}) {
    auto text = number(scalar.second);
    auto child = h.controls.at(scalar.first);
    if (scalar.first == MAUS_CONTROL_NODE_SIZE ||
        scalar.first == MAUS_CONTROL_PATH_WIDTH) {
      set(child, text);
      continue;
    }
    auto index =
        SendMessageW(child, CB_FINDSTRINGEXACT, static_cast<WPARAM>(-1),
                     reinterpret_cast<LPARAM>(text.c_str()));
    if (index < 0)
      index = SendMessageW(child, CB_ADDSTRING, 0,
                           reinterpret_cast<LPARAM>(text.c_str()));
    SendMessageW(child, CB_SETCURSEL, index, 0);
  }
  SendMessageW(h.controls.at(MAUS_CONTROL_OPACITY), TBM_SETPOS, TRUE,
               static_cast<LPARAM>(std::round(h.state.overlay_opacity * 100)));
  const uint32_t idle_commands[] = {MAUS_COMMAND_NEW,
                                    MAUS_COMMAND_OPEN,
                                    MAUS_COMMAND_SAVE,
                                    MAUS_COMMAND_SAVE_AS,
                                    MAUS_COMMAND_RECOVER,
                                    MAUS_COMMAND_REPAIR,
                                    MAUS_COMMAND_MIGRATE,
                                    MAUS_COMMAND_SAVE_VERSION,
                                    MAUS_COMMAND_INSERT,
                                    MAUS_COMMAND_MERGE,
                                    MAUS_COMMAND_METADATA,
                                    MAUS_COMMAND_LOAD_PLUGIN,
                                    MAUS_COMMAND_MANAGE_PLUGIN,
                                    MAUS_COMMAND_ANALYZE_PATTERNS,
                                    MAUS_COMMAND_PLUGIN_EXPORT,
                                    MAUS_COMMAND_SET_RANGE,
                                    MAUS_COMMAND_CLEAR_RANGE,
                                    EXPORT_BASE,
                                    EXPORT_BASE + 1,
                                    EXPORT_BASE + 2,
                                    EXPORT_BASE + 3};
  for (auto command : idle_commands)
    EnableMenuItem(GetMenu(h.window), command,
                   MF_BYCOMMAND | (idle ? MF_ENABLED : MF_GRAYED));
  EnableMenuItem(
      GetMenu(h.window), MAUS_COMMAND_UNDO,
      MF_BYCOMMAND |
          ((idle && (h.state.flags & MAUS_CAN_UNDO)) ? MF_ENABLED : MF_GRAYED));
  EnableMenuItem(
      GetMenu(h.window), MAUS_COMMAND_REDO,
      MF_BYCOMMAND |
          ((idle && (h.state.flags & MAUS_CAN_REDO)) ? MF_ENABLED : MF_GRAYED));
  for (uint32_t command :
       {MAUS_COMMAND_DELETE, MAUS_COMMAND_SCALE, MAUS_COMMAND_SPACE})
    EnableMenuItem(
        GetMenu(h.window), command,
        MF_BYCOMMAND |
            ((idle && h.state.selection_count) ? MF_ENABLED : MF_GRAYED));
  DrawMenuBar(h.window);
}
void update_property_controls(Host &h) {
  const auto &e = h.property.event;
  set(h.controls.at(101), std::to_wstring(e.time_ms));
  set(h.controls.at(102), number(e.normalized_x));
  set(h.controls.at(103), number(e.normalized_y));
  SendMessageW(h.controls.at(104), CB_SETCURSEL, e.action - 1, 0);
  SendMessageW(h.controls.at(105), CB_SETCURSEL, e.button - 1, 0);
  for (uint32_t i = 0; i < 4; ++i)
    checked(h.controls.at(106 + i), (e.modifiers & (1u << i)) != 0);
}
void handle_control(Host &h, uint32_t id, uint32_t notification, HWND) {
  if (id >= 0x1000) {
    auto menu_state = GetMenuState(GetMenu(h.window), id, MF_BYCOMMAND);
    if (menu_state != UINT(-1) && (menu_state & (MF_DISABLED | MF_GRAYED)))
      return;
    if (id == MAUS_COMMAND_NODE_SIZE || id == MAUS_COMMAND_PATH_WIDTH) {
      HWND child =
          h.controls.at(id == MAUS_COMMAND_NODE_SIZE ? MAUS_CONTROL_NODE_SIZE
                                                     : MAUS_CONTROL_PATH_WIDTH);
      if (IsWindowVisible(h.window)) {
        SetFocus(child);
        SendMessageW(child, CB_SHOWDROPDOWN, TRUE, 0);
      }
      return;
    }
    uint32_t flag = id == MAUS_COMMAND_CONTRAST          ? MAUS_HIGH_CONTRAST
                    : id == MAUS_COMMAND_OVERLAY_VISIBLE ? MAUS_OVERLAY_VISIBLE
                    : id == MAUS_COMMAND_OVERLAY_EDITING ? MAUS_OVERLAY_EDITING
                    : id == MAUS_COMMAND_GRID            ? MAUS_GRID_VISIBLE
                                                         : 0;
    if (flag) {
      MausValueV1 value{};
      value.kind = MAUS_VALUE_BOOL;
      value.data.u64 = (h.state.flags & flag) ? 0 : 1;
      h.value_command(id, value);
    } else
      h.action(id);
    return;
  }
  if (id >= EXPORT_BASE && id < EXPORT_BASE + 4) {
    h.text_command(MAUS_COMMAND_EXPORT,
                   std::initializer_list<const wchar_t *>{
                       L"native", L"json", L"applescript", L"mp4"}
                       .begin()[id - EXPORT_BASE]);
    return;
  }
  const std::map<uint32_t, uint32_t> actions = {
      {MAUS_CONTROL_RECORD, MAUS_COMMAND_RECORD_TOGGLE},
      {MAUS_CONTROL_RECORD_PAUSE, MAUS_COMMAND_RECORD_PAUSE},
      {MAUS_CONTROL_PLAY, MAUS_COMMAND_PLAY_PAUSE},
      {MAUS_CONTROL_STOP, MAUS_COMMAND_STOP},
      {MAUS_CONTROL_OPEN, MAUS_COMMAND_OPEN},
      {MAUS_CONTROL_SAVE, MAUS_COMMAND_SAVE},
      {MAUS_CONTROL_DELETE, MAUS_COMMAND_DELETE}};
  auto action = actions.find(id);
  if (action != actions.end() && notification == BN_CLICKED) {
    h.action(action->second);
    return;
  }
  if (id == MAUS_CONTROL_APPLY_EVENT && notification == BN_CLICKED) {
    MausEventEditV1 edit{
        h.context(),
        h.property.event.event_index,
        63,
        integer(h.controls.at(101)),
        real(h.controls.at(102)),
        real(h.controls.at(103)),
        static_cast<uint32_t>(
            SendMessageW(h.controls.at(104), CB_GETCURSEL, 0, 0) + 1),
        static_cast<uint32_t>(
            SendMessageW(h.controls.at(105), CB_GETCURSEL, 0, 0) + 1),
        0,
        0};
    require(edit.normalized_x >= 0 && edit.normalized_x <= 1 &&
                edit.normalized_y >= 0 && edit.normalized_y <= 1,
            L"Coordinates must be normalized");
    for (uint32_t i = 0; i < 4; ++i)
      if (SendMessageW(h.controls.at(106 + i), BM_GETCHECK, 0, 0) ==
          BST_CHECKED)
        edit.modifiers |= 1u << i;
    h.command(MAUS_COMMAND_EVENT_EDIT, edit);
    return;
  }
  const std::map<uint32_t, uint32_t> toggles = {
      {MAUS_CONTROL_LOOP, MAUS_COMMAND_LOOP},
      {MAUS_CONTROL_OVERLAY_VISIBLE, MAUS_COMMAND_OVERLAY_VISIBLE},
      {MAUS_CONTROL_OVERLAY_EDITING, MAUS_COMMAND_OVERLAY_EDITING},
      {MAUS_CONTROL_GRID, MAUS_COMMAND_GRID},
      {MAUS_CONTROL_CONTRAST, MAUS_COMMAND_CONTRAST}};
  auto toggle = toggles.find(id);
  if (toggle != toggles.end() && notification == BN_CLICKED) {
    MausValueV1 value{};
    value.kind = MAUS_VALUE_BOOL;
    value.data.u64 =
        SendMessageW(h.controls.at(id), BM_GETCHECK, 0, 0) == BST_CHECKED;
    h.value_command(toggle->second, value);
    return;
  }
  if (notification != CBN_SELCHANGE &&
      !(notification == CBN_KILLFOCUS &&
        (id == MAUS_CONTROL_NODE_SIZE || id == MAUS_CONTROL_PATH_WIDTH)))
    return;
  if (id == MAUS_CONTROL_DISPLAY) {
    auto selected = SendMessageW(h.controls.at(id), CB_GETCURSEL, 0, 0);
    if (selected >= 0 && static_cast<size_t>(selected) < h.displays.size())
      h.text_command(MAUS_COMMAND_DISPLAY, h.displays[selected].first);
    return;
  }
  if (id == ZOOM || id == SNAP) {
    MausViewportV1 view = h.timeline->viewport_value();
    const uint64_t spans[] = {1000, 5000, 10000, 30000, 60000, 300000},
                   snaps[] = {0, 1, 10, 50, 100};
    auto index = SendMessageW(h.controls.at(ZOOM), CB_GETCURSEL, 0, 0);
    view.span_ms = spans[std::clamp<LRESULT>(index, 0, 5)];
    index = SendMessageW(h.controls.at(SNAP), CB_GETCURSEL, 0, 0);
    view.snap_ms = snaps[std::clamp<LRESULT>(index, 0, 4)];
    h.command(MAUS_COMMAND_VIEWPORT, MausViewportCommandV1{h.context(), view});
    return;
  }
  const std::map<uint32_t, uint32_t> scalars = {
      {MAUS_CONTROL_SPEED, MAUS_COMMAND_SPEED},
      {MAUS_CONTROL_OPACITY, MAUS_COMMAND_OPACITY},
      {MAUS_CONTROL_NODE_SIZE, MAUS_COMMAND_NODE_SIZE},
      {MAUS_CONTROL_PATH_WIDTH, MAUS_COMMAND_PATH_WIDTH}};
  auto scalar = scalars.find(id);
  if (scalar != scalars.end()) {
    MausValueV1 value{};
    value.kind = MAUS_VALUE_F64;
    value.data.f64 = real(h.controls.at(id));
    require(id != MAUS_CONTROL_NODE_SIZE ||
                (value.data.f64 >= 8 && value.data.f64 <= 20),
            L"Node size must be8..20");
    require(id != MAUS_CONTROL_PATH_WIDTH ||
                (value.data.f64 >= 1 && value.data.f64 <= 4),
            L"Path width must be1..4");
    h.value_command(scalar->second, value);
  }
}
} // namespace maus::nativewin
