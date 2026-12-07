#include "host_internal.h"
#include <commdlg.h>
#include <iomanip>
#include <sstream>

namespace maus::nativewin {
namespace {
constexpr UINT FIELD_BASE = 1000, ACCEPT = 1, CANCEL = 2, SAVE = 3, DISCARD = 4,
               BROWSE = 5;
struct Field {
  MausDialogFieldV1 spec{};
  std::wstring label, help, text;
  std::vector<std::wstring> list;
  std::vector<std::pair<uint64_t, std::wstring>> choices;
  HWND label_window = nullptr, input = nullptr;
  bool changed = false;
};
class NativeDialogs;
struct Dialog {
  NativeDialogs *manager = nullptr;
  Host *host = nullptr;
  HWND window = nullptr, explanation = nullptr;
  MausDialogV1 spec{};
  ViewIdentity identity{};
  bool constructing = true, valid = false, closed = false;
  uint64_t validated = UINT64_MAX;
  int scroll = 0, content_height = 0;
  std::vector<Field> fields;
  std::vector<HWND> buttons;
  std::vector<uint64_t> tokens;
  std::vector<wchar_t> filters;
  int default_button = CANCEL;
  UINT dpi = 96;
  HFONT font = nullptr;
  struct Placement { HWND window; int x, y, width, height; bool stretch; };
  std::vector<Placement> layout;
  ~Dialog() {
    if(window&&IsWindow(window))DestroyWindow(window);
    if(font)DeleteObject(font);
  }
  int pixels(int dip) const { return MulDiv(dip,static_cast<int>(dpi),96); }
};
void set_text(HWND window, const std::wstring &text) {
  window_text(text);
  native_check(SetWindowTextW(window, text.c_str()), L"Dialog text");
}
std::wstring value_number(const MausValueV1 &value) {
  if (value.kind == MAUS_VALUE_U64)
    return std::to_wstring(value.data.u64);
  if (value.kind == MAUS_VALUE_I64)
    return std::to_wstring(value.data.i64);
  require(value.kind == MAUS_VALUE_F64 && std::isfinite(value.data.f64),
          L"Invalid numeric dialog value");
  std::wostringstream stream;
  stream.imbue(std::locale::classic());
  stream << std::setprecision(17) << value.data.f64;
  return stream.str();
}
MausValueV1 parse_number(const std::wstring &text, uint32_t kind) {
  require(!text.empty(), L"A numeric value is required");
  MausValueV1 value{};
  value.kind = kind;
  if (kind == MAUS_VALUE_U64 || kind == MAUS_VALUE_I64) {
    size_t i = 0;
    bool negative = kind == MAUS_VALUE_I64 && text[0] == L'-';
    if (negative)
      ++i;
    require(i < text.size(), L"Integer expected");
    uint64_t number = 0;
    uint64_t limit = kind == MAUS_VALUE_U64 ? UINT64_MAX
                     : negative             ? uint64_t(INT64_MAX) + 1
                                            : uint64_t(INT64_MAX);
    for (; i < text.size(); ++i) {
      require(text[i] >= L'0' && text[i] <= L'9', L"Integer expected");
      uint64_t digit = text[i] - L'0';
      require(number <= (limit - digit) / 10, L"Integer out of range");
      number = number * 10 + digit;
    }
    if (kind == MAUS_VALUE_U64)
      value.data.u64 = number;
    else
      value.data.i64 = negative ? (number == uint64_t(INT64_MAX) + 1
                                       ? INT64_MIN
                                       : -static_cast<int64_t>(number))
                                : static_cast<int64_t>(number);
    return value;
  }
  require(kind == MAUS_VALUE_F64, L"Unsupported numeric type");
  std::wistringstream stream(text);
  stream.imbue(std::locale::classic());
  stream >> std::noskipws >> value.data.f64;
  require(stream.eof() && !stream.fail() && std::isfinite(value.data.f64),
          L"Finite decimal expected");
  return value;
}
// Ordered text lists use one exact length-prefixed line per item. The displayed
// editor is a lossless escaped representation: backslash, CR and LF are
// escaped. This avoids silently changing duplicates, empty items or
// newline-bearing tags.
std::wstring encode_list(const std::vector<std::wstring> &list) {
  std::wstring text;
  for (size_t i = 0; i < list.size(); ++i) {
    if (i)
      text += L"\r\n";
    text += L'"';
    for (wchar_t c : list[i]) {
      if (c == L'\\')
        text += L"\\\\";
      else if (c == L'\r')
        text += L"\\r";
      else if (c == L'\n')
        text += L"\\n";
      else if (c == L'"')
        text += L"\\\"";
      else
        text += c;
    }
    text += L'"';
  }
  return text;
}
std::vector<std::wstring> decode_list(const std::wstring &text) {
  std::vector<std::wstring> items;
  size_t offset = 0;
  while (offset < text.size()) {
    require(text[offset++] == L'"', L"List items must be quoted, one per line");
    std::wstring item;
    bool closed = false;
    while (offset < text.size()) {
      wchar_t c = text[offset++];
      if (c == L'"') {
        closed = true;
        break;
      }
      if (c == L'\\') {
        require(offset < text.size(), L"Incomplete list escape");
        c = text[offset++];
        if (c == L'n')
          c = L'\n';
        else if (c == L'r')
          c = L'\r';
        else
          require(c == L'\\' || c == L'"', L"Unknown list escape");
      }
      item += c;
    }
    require(closed, L"Unclosed list item");
    items.push_back(std::move(item));
    if (offset < text.size()) {
      require(text[offset++] == L'\r' && offset < text.size() &&
                  text[offset++] == L'\n',
              L"One list item per line");
    }
  }
  return items;
}
std::vector<uint8_t> utf16(const std::wstring &text) {
  std::vector<uint8_t> bytes(text.size() * 2);
  if (!bytes.empty())
    memcpy(bytes.data(), text.data(), bytes.size());
  return bytes;
}
std::vector<uint8_t> list_bytes(const std::vector<std::wstring> &list) {
  std::vector<uint8_t> bytes;
  auto integer = [&](uint64_t value) {
    auto offset = bytes.size();
    bytes.resize(offset + 8);
    memcpy(bytes.data() + offset, &value, 8);
  };
  integer(list.size());
  for (const auto &item : list) {
    integer(item.size());
    auto raw = utf16(item);
    bytes.insert(bytes.end(), raw.begin(), raw.end());
  }
  return bytes;
}
std::vector<std::wstring> token_list(const Blob &blob) {
  require(blob.info.kind == MAUS_BLOB_UTF16_LIST,
          L"Wrong text-list token kind");
  size_t offset = 0;
  auto integer = [&]() {
    require(blob.bytes.size() - offset >= 8, L"Truncated list token");
    uint64_t value;
    memcpy(&value, blob.bytes.data() + offset, 8);
    offset += 8;
    return value;
  };
  uint64_t count = integer();
  std::vector<std::wstring> list;
  for (uint64_t i = 0; i < count; ++i) {
    auto units = integer();
    require(units <= (blob.bytes.size() - offset) / 2, L"Truncated list item");
    std::wstring text(static_cast<size_t>(units), L'\0');
    if (units)
      memcpy(text.data(), blob.bytes.data() + offset,
             static_cast<size_t>(units) * 2);
    offset += static_cast<size_t>(units) * 2;
    list.push_back(std::move(text));
  }
  return list;
}
class NativeDialogs final : public DialogManager {
  Host &host_;
  std::wstring class_;
  ATOM atom_ = 0;
  std::map<uint64_t, std::shared_ptr<Dialog>> dialogs_;
  void font(Dialog &d, UINT dpi) {
    require(dpi>=48&&dpi<=768,L"Invalid dialog DPI");
    HFONT next=CreateFontW(-MulDiv(14,static_cast<int>(dpi),96),0,0,0,
        FW_NORMAL,FALSE,FALSE,FALSE,DEFAULT_CHARSET,OUT_DEFAULT_PRECIS,
        CLIP_DEFAULT_PRECIS,CLEARTYPE_QUALITY,DEFAULT_PITCH|FF_DONTCARE,L"Segoe UI");
    native_check(next!=nullptr,L"Create scaled dialog font");
    const auto old=d.font;
    d.scroll=MulDiv(d.scroll,static_cast<int>(dpi),static_cast<int>(d.dpi));
    d.dpi=dpi;d.font=next;
    for(const auto &item:d.layout)
      SendMessageW(item.window,WM_SETFONT,reinterpret_cast<WPARAM>(next),TRUE);
    if(old)DeleteObject(old);
  }
  void layout(Dialog &d) {
    RECT client{};native_check(GetClientRect(d.window,&client),L"Read dialog client size");
    int height=std::max(1,static_cast<int>(client.bottom));
    int width=std::max(1,static_cast<int>(client.right));
    const int content=d.pixels(d.content_height);
    d.scroll=std::clamp(d.scroll,0,std::max(0,content-height));
    SCROLLINFO info{sizeof(info),SIF_RANGE|SIF_PAGE|SIF_POS,0,
        std::max(0,content-1),static_cast<UINT>(height),d.scroll,0};
    SetScrollInfo(d.window,SB_VERT,&info,TRUE);
    // Setting the scrollbar can change the client width.
    native_check(GetClientRect(d.window,&client),L"Read scrolled dialog size");
    width=std::max(1,static_cast<int>(client.right));
    for(const auto &item:d.layout) {
      const int w=item.stretch?std::max(d.pixels(50),width-d.pixels(item.x+12)):
                              d.pixels(item.width);
      native_check(SetWindowPos(item.window,nullptr,d.pixels(item.x),
          d.pixels(item.y)-d.scroll,w,d.pixels(item.height),
          SWP_NOACTIVATE|SWP_NOZORDER),L"Place scaled dialog control");
    }
  }
  void reveal(Dialog &d, HWND control) {
    RECT rect{},client{};
    if(!GetWindowRect(control,&rect)||!GetClientRect(d.window,&client))return;
    POINT top{rect.left,rect.top},bottom{rect.right,rect.bottom};
    ScreenToClient(d.window,&top);ScreenToClient(d.window,&bottom);
    if(top.y<0)d.scroll+=top.y;
    else if(bottom.y>client.bottom)d.scroll+=bottom.y-client.bottom;
    else return;
    layout(d);
  }
  HWND child(Dialog &d, const wchar_t *cls, const std::wstring &text,
             DWORD style, int id, int x, int y, int w, int h) {
    window_text(text);
    HWND result = CreateWindowExW(
        wcscmp(cls, L"Edit") == 0 ? WS_EX_CLIENTEDGE : 0, cls, text.c_str(),
        WS_CHILD | WS_VISIBLE | style | (wcscmp(cls,L"Button")==0?BS_NOTIFY:0),
        d.pixels(x),d.pixels(y),d.pixels(w),d.pixels(h),d.window,
        reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), host_.module,
        nullptr);
    native_check(result != nullptr, L"Create dialog field");
    SendMessageW(result, WM_SETFONT, reinterpret_cast<WPARAM>(d.font),
                 TRUE);
    d.layout.push_back({result,x,y,w,h,w>200});
    return result;
  }
  void enable(Dialog &d) {
    for (HWND button : d.buttons) {
      int id = GetDlgCtrlID(button);
      EnableWindow(button,
                   id == CANCEL || id == DISCARD ||
                       (d.valid && d.validated == d.spec.input_revision));
    }
  }
  void reply(Dialog &d, uint32_t kind, uint32_t result) {
    Builder builder(sizeof(MausDialogReplyV1));
    MausDialogReplyV1 reply{
        {d.identity.edit_revision, 0, MAUS_SOURCE_CONTROL, 0},
        d.spec.dialog_id,
        d.spec.input_revision,
        result,
        0,
        {}};
    std::vector<MausDialogFieldV1> fields;
    std::vector<uint64_t> created;
    // Reserve tracking before creating any blob so allocation failure cannot
    // leave a token outside the rollback list.
    created.reserve(d.fields.size());
    try {
      if (result != MAUS_DIALOG_CANCEL || kind == MAUS_COMMAND_DIALOG_CHANGE) {
        for (auto &field : d.fields) {
          auto value = field.spec;
          value.label = {};
          value.help = {};
          value.choices = {0, 0, sizeof(MausChoiceV1), 0};
          if (field.changed)
            value.flags |= MAUS_FIELD_CHANGED;
          if (field.spec.flags & MAUS_FIELD_CHOICE) {
            auto index = SendMessageW(field.input, CB_GETCURSEL, 0, 0);
            require(index >= 0 &&
                        static_cast<size_t>(index) < field.choices.size(),
                    L"Select a choice");
            value.value.kind = MAUS_VALUE_U64;
            value.value.data.u64 = field.choices[index].first;
          } else if (field.spec.value.kind == MAUS_VALUE_BOOL) {
            value.value.data.u64 =
                SendMessageW(field.input, BM_GETCHECK, 0, 0) == BST_CHECKED;
          } else if (field.spec.value.kind == MAUS_VALUE_TEXT ||
                     field.spec.value.kind == MAUS_VALUE_TEXT_TOKEN) {
            value.value.kind = MAUS_VALUE_TEXT_TOKEN;
            value.value.data.u64 = host_.make_blob(
                d.spec.dialog_id, d.spec.input_revision, MAUS_BLOB_UTF16,
                utf16(control_text(field.input)));
            created.push_back(value.value.data.u64);
          } else if (field.spec.value.kind == MAUS_VALUE_TEXT_LIST ||
                     field.spec.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) {
            value.value.kind = MAUS_VALUE_TEXT_LIST_TOKEN;
            value.value.data.u64 = host_.make_blob(
                d.spec.dialog_id, d.spec.input_revision, MAUS_BLOB_UTF16_LIST,
                list_bytes(decode_list(control_text(field.input))));
            created.push_back(value.value.data.u64);
          } else
            value.value =
                parse_number(control_text(field.input), field.spec.value.kind);
          fields.push_back(value);
        }
      }
      reply.fields = builder.array(fields);
      builder.set(reply);
      auto result_code =
          host_.enqueue(d.identity, kind, builder.bytes.data(),
                        static_cast<uint32_t>(builder.bytes.size()));
      require(result_code == MAUS_OK, L"Dialog reply queue failed",
              result_code);
    } catch (...) {
      for (auto token : created)
        host_.blobs.erase(token);
      throw;
    }
  }
  void change(Dialog &d, UINT id) {
    if (d.constructing)
      return;
    size_t index = id - FIELD_BASE;
    if (index >= d.fields.size())
      return;
    d.fields[index].changed = true;
    require(d.spec.input_revision < UINT64_MAX, L"Dialog revision exhausted");
    ++d.spec.input_revision;
    d.valid = false;
    enable(d);
    try {
      reply(d, MAUS_COMMAND_DIALOG_CHANGE, MAUS_DIALOG_ACCEPT);
      set_text(d.explanation, L"Checking changes...");
    } catch (const Error &error) {
      set_text(d.explanation, error.message);
    }
  }
  void browse(Dialog &d) {
    if (d.fields.empty())
      return;
    // The common dialog runs a nested message pump. A state update may close
    // this form (or its host) while the chooser still borrows its filter data.
    const auto retained = dialogs_.at(d.spec.dialog_id);
    std::vector<wchar_t> path(32768, L'\0');
    auto current = control_text(d.fields.front().input);
    require(current.size() < path.size(),
            L"Path exceeds native file dialog capacity", MAUS_E_TEXT);
    std::copy(current.begin(), current.end(), path.begin());
    OPENFILENAMEW request{sizeof(request)};
    request.hwndOwner = d.window;
    request.lpstrFilter =
        d.filters.empty()
            ? L"StrawberryMaus sessions\0*.maus.json;*.json\0All files\0*.*\0\0"
            : d.filters.data();
    request.lpstrFile = path.data();
    request.nMaxFile = static_cast<DWORD>(path.size());
    request.Flags =
        OFN_EXPLORER | OFN_NOCHANGEDIR | OFN_PATHMUSTEXIST |
        (d.spec.kind == MAUS_DIALOG_OPEN_FILE ? OFN_FILEMUSTEXIST
                                              : OFN_OVERWRITEPROMPT);
    BOOL accepted = d.spec.kind == MAUS_DIALOG_OPEN_FILE
                        ? GetOpenFileNameW(&request)
                        : GetSaveFileNameW(&request);
    if (retained->closed)
      return;
    if (accepted)
      set_text(d.fields.front().input, path.data());
    else
      require(CommDlgExtendedError() == 0, L"Native file picker failed",
              MAUS_E_NATIVE);
  }
  static LRESULT CALLBACK procedure(HWND window, UINT message, WPARAM w,
                                    LPARAM l) noexcept {
    auto *d =
        reinterpret_cast<Dialog *>(GetWindowLongPtrW(window, GWLP_USERDATA));
    if (message == WM_NCCREATE) {
      d = static_cast<Dialog *>(
          reinterpret_cast<CREATESTRUCTW *>(l)->lpCreateParams);
      SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(d));
    }
    std::shared_ptr<Dialog> dispatch_lifetime;
    if (d && !d->constructing && !d->closed) {
      const auto found = d->manager->dialogs_.find(d->spec.dialog_id);
      if (found != d->manager->dialogs_.end() && found->second.get() == d)
        dispatch_lifetime = found->second;
    }
    try {
      if (d && !d->constructing && !d->closed) {
        if(message==WM_SIZE) {d->manager->layout(*d);return 0;}
        if(message==WM_DPICHANGED) {
          require(l!=0,L"Missing dialog DPI rectangle");
          const auto rect=*reinterpret_cast<const RECT*>(l);
          require(rect.right>rect.left&&rect.bottom>rect.top,L"Invalid dialog DPI rectangle");
          d->manager->font(*d,LOWORD(w));
          native_check(SetWindowPos(window,nullptr,rect.left,rect.top,
              rect.right-rect.left,rect.bottom-rect.top,SWP_NOACTIVATE|SWP_NOZORDER),
              L"Resize dialog for DPI");
          d->manager->layout(*d);return 0;
        }
        if(message==WM_GETMINMAXINFO) {
          RECT minimum{0,0,d->pixels(420),d->pixels(200)};
          native_check(AdjustWindowRectExForDpi(&minimum,
              static_cast<DWORD>(GetWindowLongPtrW(window,GWL_STYLE)),FALSE,
              static_cast<DWORD>(GetWindowLongPtrW(window,GWL_EXSTYLE)),d->dpi),
              L"Measure dialog minimum frame");
          auto *limits=reinterpret_cast<MINMAXINFO*>(l);
          limits->ptMinTrackSize={minimum.right-minimum.left,minimum.bottom-minimum.top};
          return 0;
        }
        if (message == DM_GETDEFID)
          return MAKELRESULT(d->default_button, DC_HASDEFID);
        if (message == DM_SETDEFID) {
          d->default_button = static_cast<int>(w);
          return TRUE;
        }
        if (message == WM_CLOSE) {
          d->manager->reply(*d, MAUS_COMMAND_DIALOG_RESULT, MAUS_DIALOG_CANCEL);
          // Earlier queued changes still own their reply blobs. The presenter
          // drains them before acknowledging cancellation with DIALOG_CLOSE.
          ShowWindow(window, SW_HIDE);
          return 0;
        }
        if (message == WM_COMMAND) {
          UINT id = LOWORD(w), notify = HIWORD(w);
          if(notify==EN_SETFOCUS||notify==CBN_SETFOCUS||notify==BN_SETFOCUS)
            d->manager->reveal(*d,reinterpret_cast<HWND>(l));
          if (id >= FIELD_BASE &&
              (notify == EN_CHANGE || notify == CBN_SELCHANGE ||
               notify == BN_CLICKED)) {
            d->manager->change(*d, id);
            return 0;
          }
          if (id == BROWSE) {
            d->manager->browse(*d);
            return 0;
          }
          if (id == CANCEL || id == DISCARD || id == ACCEPT || id == SAVE) {
            if (id != CANCEL && id != DISCARD)
              require(d->valid && d->validated == d->spec.input_revision,
                      L"Review latest valid preview before applying",
                      MAUS_E_BUSY);
            uint32_t result = id == CANCEL    ? MAUS_DIALOG_CANCEL
                              : id == DISCARD ? MAUS_DIALOG_DISCARD
                              : id == SAVE    ? MAUS_DIALOG_SAVE
                                              : MAUS_DIALOG_ACCEPT;
            d->manager->reply(*d, MAUS_COMMAND_DIALOG_RESULT, result);
            if (id == CANCEL) {
              ShowWindow(window, SW_HIDE);
            }
            return 0;
          }
        }
        if (message == WM_VSCROLL) {
          SCROLLINFO info{sizeof(info), SIF_ALL};
          GetScrollInfo(window, SB_VERT, &info);
          int next = d->scroll;
          switch (LOWORD(w)) {
          case SB_LINEUP:
            next -= d->pixels(24);
            break;
          case SB_LINEDOWN:
            next += d->pixels(24);
            break;
          case SB_PAGEUP:
            next -= static_cast<int>(info.nPage);
            break;
          case SB_PAGEDOWN:
            next += static_cast<int>(info.nPage);
            break;
          case SB_THUMBTRACK:
            next = info.nTrackPos;
            break;
          }
          next = std::clamp(
              next, 0, std::max(0, info.nMax+1 - static_cast<int>(info.nPage)));
          d->scroll = next;
          d->manager->layout(*d);
          return 0;
        }
        if(message==WM_MOUSEWHEEL) {
          d->scroll-=MulDiv(GET_WHEEL_DELTA_WPARAM(w),d->pixels(72),WHEEL_DELTA);
          d->manager->layout(*d);
          return 0;
        }
      }
    } catch (const Error &error) {
      if (d && !d->closed && d->explanation)
        SetWindowTextW(d->explanation, error.message.c_str());
    } catch (...) {
      if (d && !d->closed)
        d->host->fail(MAUS_E_INTERNAL, L"Native dialog failed");
    }
    return DefWindowProcW(window, message, w, l);
  }

public:
  explicit NativeDialogs(Host &host) : host_(host) {
    class_ =
        L"MausDialog_" + std::to_wstring(reinterpret_cast<uintptr_t>(this));
    WNDCLASSEXW cls{sizeof(cls)};
    cls.lpfnWndProc = procedure;
    cls.hInstance = host.module;
    cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    cls.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_BTNFACE + 1);
    cls.lpszClassName = class_.c_str();
    atom_ = RegisterClassExW(&cls);
    native_check(atom_ != 0, L"Register dialogs");
  }
  ~NativeDialogs() override {
    cancel_all();
    if (atom_)
      UnregisterClassW(class_.c_str(), host_.module);
  }
  void show(const MausDialogV1 &spec, const Body &body) override {
    require(spec.dialog_id && spec.kind >= MAUS_DIALOG_FORM &&
                spec.kind <= MAUS_DIALOG_MESSAGE && spec.flags == 0 &&
                !(spec.buttons & ~15u),
            L"Invalid dialog request");
    require(!dialogs_.count(spec.dialog_id), L"Dialog already exists",
            MAUS_E_BUSY);
    auto title = window_text(body.text(spec.title)),
         explanation = window_text(body.text(spec.explanation));
    auto specs =
        body.array<MausDialogFieldV1>(spec.fields, MAUS_MAX_DIALOG_FIELDS);
    auto d = std::make_shared<Dialog>();
    d->manager = this;
    d->host = &host_;
    d->spec = spec;
    d->identity = host_.identity;
    d->dpi=host_.dpi;
    for (auto field : specs) {
      require(field.field_id && !(field.flags & ~255u),
              L"Invalid dialog field");
      for (const auto &existing : d->fields)
        require(existing.spec.field_id != field.field_id,
                L"Duplicate dialog field ID");
      Field f;
      f.spec = field;
      f.label = window_text(body.text(field.label));
      f.help = window_text(body.text(field.help));
      if (field.value.kind == MAUS_VALUE_TEXT_TOKEN ||
          field.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) {
        const auto &blob = host_.blob(field.value.data.u64);
        require(blob.info.owner_id == spec.dialog_id &&
                    blob.info.owner_revision == spec.input_revision,
                L"Dialog token belongs to another transaction", MAUS_E_STALE);
      }
      if (field.value.kind == MAUS_VALUE_TEXT ||
          field.value.kind == MAUS_VALUE_TEXT_TOKEN)
        f.text = window_text(host_.value_text(field.value, body));
      else if (field.value.kind == MAUS_VALUE_TEXT_LIST) {
        for (auto span :
             body.array<MausTextV1>(field.value.data.array,
                                    MAUS_MAX_PACKET_BYTES / sizeof(MausTextV1)))
          f.list.push_back(window_text(body.text(span)));
        f.text = encode_list(f.list);
      } else if (field.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) {
        f.list = token_list(host_.blob(field.value.data.u64));
        for (const auto &item : f.list)
          window_text(item);
        f.text = encode_list(f.list);
      } else if (field.value.kind == MAUS_VALUE_BOOL)
        require(field.value.data.u64 <= 1, L"Invalid boolean field");
      else
        f.text = value_number(field.value);
      for (auto choice :
           body.array<MausChoiceV1>(field.choices, MAUS_MAX_DIALOG_ITEMS)) {
        require(choice.reserved == 0 && choice.flags == 0,
                L"Invalid choice flags");
        f.choices.emplace_back(choice.item_id,
                               window_text(body.text(choice.label)));
      }
      if ((spec.kind == MAUS_DIALOG_OPEN_FILE ||
           spec.kind == MAUS_DIALOG_SAVE_FILE) &&
          field.field_id == 2) {
        require((field.value.kind == MAUS_VALUE_TEXT_LIST ||
                 field.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) &&
                    !f.list.empty() && f.list.size() % 2 == 0,
                L"File filters require label/pattern pairs");
        for (const auto &part : f.list) {
          require(!part.empty(), L"Empty file filter");
          d->filters.insert(d->filters.end(), part.begin(), part.end());
          d->filters.push_back(0);
        }
        d->filters.push_back(0);
      } else
        d->fields.push_back(std::move(f));
    }
    if (spec.kind == MAUS_DIALOG_OPEN_FILE ||
        spec.kind == MAUS_DIALOG_SAVE_FILE)
      require(!d->fields.empty() && d->fields.front().spec.field_id == 1,
              L"File dialog field1 must contain its path");
    int width =
            static_cast<int>(std::clamp(spec.preferred_width_dip, 420u, 1400u)),
        height =
            static_cast<int>(std::clamp(spec.preferred_height_dip, 260u, 900u));
    const DWORD style=WS_OVERLAPPED|WS_CAPTION|WS_SYSMENU|WS_THICKFRAME|WS_VSCROLL;
    const DWORD extended=WS_EX_CONTROLPARENT|WS_EX_DLGMODALFRAME;
    RECT initial{0,0,d->pixels(width),d->pixels(height)},parent{};
    native_check(AdjustWindowRectExForDpi(&initial,style,FALSE,extended,d->dpi),
        L"Measure initial dialog frame");
    native_check(GetWindowRect(host_.window,&parent),L"Read dialog owner position");
    d->window = CreateWindowExW(extended,
                                class_.c_str(), title.c_str(),
                                style,parent.left+d->pixels(24),parent.top+d->pixels(24),
                                initial.right-initial.left,initial.bottom-initial.top,
                                host_.window, nullptr, host_.module, d.get());
    native_check(d->window != nullptr, L"Create modeless dialog");
    try {
      font(*d,GetDpiForWindow(d->window));
      d->explanation = child(*d, L"Static", explanation, SS_LEFT, 20, 12, 12,
                             width - 50, 54);
      int y = 76;
      for (size_t index = 0; index < d->fields.size(); ++index) {
        auto &field = d->fields[index];
        bool multi = (field.spec.flags & MAUS_FIELD_MULTILINE) ||
                     field.spec.value.kind == MAUS_VALUE_TEXT_LIST ||
                     field.spec.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN;
        int tall = multi ? 100 : 26;
        field.label_window = child(*d, L"Static", field.label, SS_LEFT, 0, 12,
                                   y, width - 50, 20);
        y += 22;
        if (field.spec.flags & MAUS_FIELD_CHOICE) {
          field.input = child(
              *d, L"ComboBox", L"", WS_TABSTOP | CBS_DROPDOWNLIST | WS_VSCROLL,
              FIELD_BASE + static_cast<int>(index), 12, y, width - 50, 240);
          int selected = -1;
          for (size_t i = 0; i < field.choices.size(); ++i) {
            SendMessageW(
                field.input, CB_ADDSTRING, 0,
                reinterpret_cast<LPARAM>(field.choices[i].second.c_str()));
            if (field.choices[i].first == field.spec.value.data.u64)
              selected = static_cast<int>(i);
          }
          SendMessageW(field.input, CB_SETCURSEL, selected, 0);
        } else if (field.spec.value.kind == MAUS_VALUE_BOOL) {
          field.input = child(
              *d, L"Button", field.label, WS_TABSTOP | BS_AUTOCHECKBOX,
              FIELD_BASE + static_cast<int>(index), 12, y, width - 50, 26);
          SendMessageW(field.input, BM_SETCHECK,
                       field.spec.value.data.u64 ? BST_CHECKED : BST_UNCHECKED,
                       0);
        } else {
          field.input = child(*d, L"Edit", L"",
                              WS_TABSTOP | ES_AUTOHSCROLL |
                                  (multi ? ES_MULTILINE | ES_AUTOVSCROLL |
                                               ES_WANTRETURN | WS_VSCROLL
                                         : 0),
                              FIELD_BASE + static_cast<int>(index), 12, y,
                              width - 50, tall);
          SendMessageW(field.input, EM_SETLIMITTEXT, 0x7ffffffe, 0);
          set_text(field.input, field.text);
          if (field.spec.flags & MAUS_FIELD_READONLY)
            SendMessageW(field.input, EM_SETREADONLY, TRUE, 0);
        }
        if (field.spec.flags & MAUS_FIELD_READONLY)
          EnableWindow(field.input, FALSE);
        require(SUCCEEDED(annotate_control(field.input,field.label,field.help)),
                L"Annotate accessible dialog field",MAUS_E_NATIVE);
        y += tall + 8;
        if (!field.help.empty()) {
          child(*d, L"Static", field.help, SS_LEFT, 0, 12, y, width - 50, 36);
          y += 38;
        }
        if (field.spec.value.kind == MAUS_VALUE_TEXT_TOKEN ||
            field.spec.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) {
          auto token = field.spec.value.data.u64;
          auto &retained = host_.blob(token);
          d->tokens.push_back(token);
          ++retained.references;
        }
      }
      int x = 12;
      for (const auto &button :
           std::initializer_list<std::pair<uint32_t, const wchar_t *>>{
               {MAUS_DIALOG_BUTTON_ACCEPT, L"Apply"},
               {MAUS_DIALOG_BUTTON_SAVE, L"Save"},
               {MAUS_DIALOG_BUTTON_DISCARD, L"Discard"},
               {MAUS_DIALOG_BUTTON_CANCEL, L"Cancel"}}) {
        if (!(spec.buttons & button.first))
          continue;
        int id = button.first == MAUS_DIALOG_BUTTON_ACCEPT    ? ACCEPT
                 : button.first == MAUS_DIALOG_BUTTON_SAVE    ? SAVE
                 : button.first == MAUS_DIALOG_BUTTON_DISCARD ? DISCARD
                                                              : CANCEL;
        d->buttons.push_back(child(*d, L"Button", button.second,
                                   WS_TABSTOP | BS_PUSHBUTTON, id, x, y, 86,
                                   28));
        x += 94;
      }
      if (spec.kind == MAUS_DIALOG_OPEN_FILE ||
          spec.kind == MAUS_DIALOG_SAVE_FILE)
        child(*d, L"Button", L"Browse...", WS_TABSTOP | BS_PUSHBUTTON, BROWSE,
              x, y, 90, 28);
      d->content_height = y + 42;
      layout(*d);
      d->constructing = false;
      enable(*d);
      int default_id = spec.default_result == MAUS_DIALOG_CANCEL    ? CANCEL
                       : spec.default_result == MAUS_DIALOG_DISCARD ? DISCARD
                       : spec.default_result == MAUS_DIALOG_SAVE    ? SAVE
                                                                    : ACCEPT;
      d->default_button = default_id;
      HWND default_button = GetDlgItem(d->window, default_id);
      if (default_button)
        SendMessageW(default_button, BM_SETSTYLE, BS_DEFPUSHBUTTON, TRUE);
      HWND window = d->window;
      dialogs_.emplace(spec.dialog_id, std::move(d));
      if (IsWindowVisible(host_.window)) {
        ShowWindow(window, SW_SHOWNOACTIVATE);
        if (default_button)
          SetFocus(default_button);
      }
    } catch (...) {
      if (d && d->window) {
        DestroyWindow(d->window);
        d->window = nullptr;
      }
      if (d)
        for (auto token : d->tokens) {
          auto found = host_.blobs.find(token);
          if (found != host_.blobs.end() && --found->second.references == 0)
            host_.blobs.erase(found);
        }
      throw;
    }
  }
  void preview(const MausDialogPreviewV1 &preview, const Body &body) override {
    auto found = dialogs_.find(preview.dialog_id);
    require(found != dialogs_.end(), L"Stale dialog preview", MAUS_E_STALE);
    auto &d = *found->second;
    if (preview.input_revision < d.spec.input_revision)
      return;
    require(preview.input_revision == d.spec.input_revision,
            L"Obsolete dialog input revision", MAUS_E_STALE);
    require(preview.valid <= 1 && preview.reserved == 0,
            L"Invalid dialog preview");
    auto text = window_text(host_.value_text(preview.explanation, body));
    set_text(d.explanation, text);
    d.valid = preview.valid != 0;
    d.validated = preview.input_revision;
    enable(d);
  }
  void close(uint64_t id) override {
    auto found = dialogs_.find(id);
    if (found == dialogs_.end())
      return;
    auto dialog = std::move(found->second);
    dialogs_.erase(found);
    dialog->closed = true;
    const HWND window = dialog->window;
    dialog->window = nullptr;
    if (window)
      DestroyWindow(window);
    host_.release_owner(id);
  }
  bool keyboard(MSG &message) override {
    for (const auto &item : dialogs_)
      if (message.hwnd == item.second->window ||
          IsChild(item.second->window, message.hwnd))
        return IsDialogMessageW(item.second->window, &message) != FALSE;
    return false;
  }
  void cancel_all() noexcept override {
    while (!dialogs_.empty())
      try {
        close(dialogs_.begin()->first);
      } catch (...) {
        dialogs_.erase(dialogs_.begin());
      }
  }
};
} // namespace
std::unique_ptr<DialogManager> create_dialogs(Host &host) {
  return std::make_unique<NativeDialogs>(host);
}
} // namespace maus::nativewin
