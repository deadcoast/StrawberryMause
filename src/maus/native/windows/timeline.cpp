#include "host_internal.h"
#include <windowsx.h>

namespace maus::nativewin {
namespace {
class NativeTimeline final : public Timeline {
  HWND hwnd_ = nullptr, parent_ = nullptr;
  std::wstring class_;
  ATOM atom_ = 0;
  CommandSink sink_;
  FailureSink failure_;
  GdiSession gd_;
  ViewIdentity id_{};
  MausStateV1 state_{};
  MausViewportV1 view_{0, 10000, 10, 1, 0};
  MausSurfaceReceiptV1 receipt_{};
  uint64_t geometry_ = 1, sequence_ = 0, consumed_ = 0, total_ = 0,
           source_count_ = 0, duration_ = 0;
  uint64_t last_index_ = 0, last_time_ = 0;
  uint32_t targets_ = 0;
  bool active_ = false, failed_ = false, append_ = false, has_last_ = false;
  bool committed_ = false;
  bool capture_ = false;
  uint64_t capture_watermark_ = 0;
  int width_ = 1, height_ = 204;
  UINT dpi_ = 96;
  int dip(int value) const { return MulDiv(value, static_cast<int>(dpi_), 96); }
  double scale(double value) const { return value * dpi_ / 96.0; }
  std::vector<uint8_t> raster_, selected_;
  std::unique_ptr<Gdiplus::Bitmap> bitmap_, selection_bitmap_;
  bool down_ = false, pending_ = false, drag_ = false, moved_ = false,
       marquee_ = false;
  uint64_t gesture_ = 0, next_gesture_ = 1;
  double down_x_ = 0, down_y_ = 0, current_x_ = 0, current_y_ = 0;
  uint32_t select_mode_ = MAUS_SELECT_REPLACE;
  MausVisibleEventV1 picked_{};
  uint64_t focused_ = UINT64_MAX;
  bool accessibility_focus_ = false;
  std::optional<MausVisibleEventV1> focus_event_;
  std::unique_ptr<AccessibilitySurface> accessibility_;
  std::vector<AccessibilityItem> accessible_items_;
  std::unordered_map<uint64_t, size_t> accessible_slots_;
  POINT accessible_origin_{};
  uint64_t accessibility_tick_ = 0;
  void publish_accessibility(bool force = false) {
    if (!accessibility_)
      return;
    const uint64_t now = GetTickCount64();
    if (!force && capture_ && now - accessibility_tick_ < 100)
      return;
    accessibility_->update(
        id_, state_, L"Three-track event timeline",
        L"Left, right and middle button tracks. Represented viewport nodes; "
        L"arrows traverse the complete source. Ctrl toggles; Shift selects a "
        L"time band; Enter opens exact properties.",
        accessible_items_, committed_ && !failed_, focused_);
    accessibility_tick_ = now;
  }
  void accessible_event(const MausVisibleEventV1 &event,
                        const std::wstring &name = L"") {
    if (event.event_index == focused_ || (event.flags & MAUS_EVENT_FOCUSED))
      focus_event_ = event;
    if (!accessibility_)
      return;
    const bool significant =
        event.event_index == focused_ ||
        (event.flags & (MAUS_EVENT_SELECTED | MAUS_EVENT_FOCUSED));
    if (accessible_items_.size() >= 4096 && !significant && name.empty())
      return;
    AccessibilityItem item;
    item.event = event;
    const wchar_t *buttons[] = {L"Left", L"Right", L"Middle"};
    const wchar_t *actions[] = {L"click", L"drag", L"release", L"move"};
    item.name = name.empty()
                    ? std::wstring(buttons[event.button - 1]) + L" " +
                          actions[event.action - 1] + L", event " +
                          std::to_wstring(event.event_index) + L", " +
                          std::to_wstring(event.time_ms) + L" milliseconds"
                    : name;
    item.help = L"Invoke to open exact properties. Selection is separate from "
                L"keyboard focus.";
    double px = x(event.time_ms);
    if (px >= 0 && px < width_) {
      POINT origin{0, 0};
      ClientToScreen(hwnd_, &origin);
      int cx = static_cast<int>(px),
          cy = dip(54 + static_cast<int>(event.button - 1) * 60);
      int r = static_cast<int>(std::ceil(scale(state_.node_size_dip / 2 + 4)));
      item.bounds = {origin.x + cx - r, origin.y + cy - r,
                     origin.x + cx + r + 1, origin.y + cy + r + 1};
    }
    auto found = accessible_slots_.find(event.event_index);
    if (found != accessible_slots_.end())
      accessible_items_[found->second] = std::move(item);
    else if (accessible_items_.size() < 4096) {
      const size_t slot = accessible_items_.size();
      accessible_items_.push_back(std::move(item));
      accessible_slots_.emplace(event.event_index, slot);
    } else if (significant) {
      const size_t slot =
          accessibility_replacement_slot(accessible_items_, event, focused_);
      if (slot != SIZE_MAX) {
        accessible_slots_.erase(accessible_items_[slot].event.event_index);
        accessible_items_[slot] = std::move(item);
        accessible_slots_.emplace(event.event_index, slot);
      }
    }
  }
  void refresh_accessibility_bounds() {
    if (!accessibility_ || !hwnd_)
      return;
    POINT origin{};
    native_check(ClientToScreen(hwnd_, &origin), L"Timeline screen origin");
    if (origin.x == accessible_origin_.x && origin.y == accessible_origin_.y)
      return;
    for (auto &item : accessible_items_) {
      if (IsRectEmpty(&item.bounds))
        continue;
      OffsetRect(&item.bounds, origin.x - accessible_origin_.x,
                 origin.y - accessible_origin_.y);
    }
    accessible_origin_ = origin;
    publish_accessibility(true);
  }

  MausCommandContextV1 context() const {
    return {id_.edit_revision, gesture_, MAUS_SOURCE_TIMELINE, 0};
  }
  template <class T> void emit(uint32_t kind, const T &value) {
    auto result = sink_(id_, kind, &value, sizeof(value));
    require(result == MAUS_OK, L"Timeline command rejected", result);
  }
  MausRectV1 content() const {
    return {dip(64), dip(24), std::max(dip(64) + 1, width_), dip(204)};
  }
  bool editable() const {
    return committed_ && !active_ && !failed_ &&
           !(state_.flags & (MAUS_PREVIEW_ONLY | MAUS_VIEW_REBUILDING)) &&
           (state_.transport == MAUS_IDLE || state_.transport == MAUS_ERROR);
  }
  double x(uint64_t time) const {
    double delta = time >= view_.start_ms
                       ? static_cast<double>(time - view_.start_ms)
                       : -static_cast<double>(view_.start_ms - time);
    return dip(64) + delta / static_cast<double>(view_.span_ms) *
                         std::max(1, width_ - dip(64));
  }
  uint64_t time(double px) const {
    double fraction =
        std::clamp((px - dip(64)) / std::max(1, width_ - dip(64)), 0.0, 1.0);
    uint64_t delta = fraction >= 1
                         ? view_.span_ms
                         : static_cast<uint64_t>(
                               fraction * static_cast<double>(view_.span_ms));
    return std::min(state_.duration_ms,
                    view_.start_ms +
                        std::min(delta, UINT64_MAX - view_.start_ms));
  }
  int64_t shift() const {
    double value = (current_x_ - down_x_) / std::max(1, width_ - dip(64)) *
                   static_cast<double>(view_.span_ms);
    require(std::isfinite(value) && value > static_cast<double>(INT64_MIN) &&
                value < static_cast<double>(INT64_MAX),
            L"Drag time exceeds signed range");
    int64_t delta = static_cast<int64_t>(std::round(value));
    if (view_.snap_ms) {
      require(view_.snap_ms <= INT64_MAX, L"Snap too large");
      auto snap = static_cast<int64_t>(view_.snap_ms);
      // Snap the relative group delta once; preserve relative event spacing.
      const int64_t remainder = delta % snap;
      int64_t quotient = delta / snap;
      if (std::abs(remainder) >= snap / 2 + snap % 2)
        quotient += delta < 0 ? -1 : 1;
      require(quotient <= INT64_MAX / snap && quotient >= INT64_MIN / snap,
              L"Snapped drag exceeds signed range");
      delta = quotient * snap;
    }
    return delta;
  }
  void repaint() {
    if (hwnd_)
      InvalidateRect(hwnd_, nullptr, FALSE);
  }
  void allocate() {
    bitmap_.reset();
    selection_bitmap_.reset();
    size_t bytes = static_cast<size_t>(width_) * height_ * 4;
    raster_.assign(bytes, 0);
    selected_.assign(bytes, 0);
    bitmap_ = std::make_unique<Gdiplus::Bitmap>(
        width_, height_, width_ * 4, PixelFormat32bppPARGB, raster_.data());
    selection_bitmap_ = std::make_unique<Gdiplus::Bitmap>(
        width_, height_, width_ * 4, PixelFormat32bppPARGB, selected_.data());
    gd_check(bitmap_->GetLastStatus(), L"Timeline raster");
    gd_check(selection_bitmap_->GetLastStatus(), L"Timeline selection raster");
    clear();
  }
  void clear() {
    Gdiplus::Graphics g(bitmap_.get());
    g.Clear(Gdiplus::Color(255, 26, 26, 46));
    Gdiplus::Graphics s(selection_bitmap_.get());
    s.Clear(Gdiplus::Color(0, 0, 0, 0));
    Gdiplus::Pen line(Gdiplus::Color(255, 67, 67, 90), 1);
    Gdiplus::SolidBrush label(Gdiplus::Color(255, 226, 226, 238));
    Gdiplus::Font font(L"Segoe UI", static_cast<float>(scale(10)),
                       Gdiplus::FontStyleRegular, Gdiplus::UnitPixel);
    const wchar_t *names[] = {L"Left", L"Right", L"Middle"};
    for (int i = 0; i < 3; ++i) {
      g.DrawLine(&line, 0, dip(24 + i * 60), width_, dip(24 + i * 60));
      g.DrawString(names[i], -1, &font,
                   Gdiplus::PointF(static_cast<float>(scale(6)),
                                   static_cast<float>(dip(47 + i * 60))),
                   &label);
    }
    for (int i = 0; i <= 10; ++i) {
      int px = dip(64) + (width_ - dip(64)) * i / 10;
      g.DrawLine(&line, px, dip(24), px, dip(204));
      auto stamp = std::to_wstring(
          view_.start_ms +
          std::min((view_.span_ms / 10) * static_cast<uint64_t>(i) +
                       (view_.span_ms % 10) * static_cast<uint64_t>(i) / 10,
                   UINT64_MAX - view_.start_ms));
      g.DrawString(stamp.c_str(), static_cast<int>(stamp.size()), &font,
                   Gdiplus::PointF(static_cast<float>(px + dip(2)),
                                   static_cast<float>(scale(3))),
                   &label);
    }
  }
  void draw(const MausVisibleEventV1 &event) {
    double px = x(event.time_ms);
    if (px < dip(54) || px > width_ + dip(10))
      return;
    Gdiplus::Graphics g((event.flags & MAUS_EVENT_SELECTED)
                            ? selection_bitmap_.get()
                            : bitmap_.get());
    g.SetSmoothingMode(Gdiplus::SmoothingModeAntiAlias);
    const Gdiplus::Color palette[] = {Gdiplus::Color(255, 0, 255, 255),
                                      Gdiplus::Color(255, 255, 0, 255),
                                      Gdiplus::Color(255, 255, 255, 0)};
    Gdiplus::Color color = (state_.flags & MAUS_HIGH_CONTRAST)
                               ? Gdiplus::Color(255, 255, 255, 255)
                               : palette[event.button - 1];
    Gdiplus::SolidBrush brush(color);
    Gdiplus::Pen pen(color, (event.flags & MAUS_EVENT_SELECTED) ? 3.0f : 1.5f);
    float cx = static_cast<float>(px),
          cy = static_cast<float>(
              dip(54 + static_cast<int>(event.button - 1) * 60)),
          r = static_cast<float>(
              scale(state_.node_size_dip ? state_.node_size_dip / 2 : 5));
    if (event.action == MAUS_MOVE) {
      Gdiplus::PointF points[] = {
          {cx, cy - r}, {cx + r, cy}, {cx, cy + r}, {cx - r, cy}};
      g.FillPolygon(&brush, points, 4);
    } else if (event.action == MAUS_DRAG)
      g.FillRectangle(&brush, cx - r, cy - r, 2 * r, 2 * r);
    else if (event.action == MAUS_RELEASE)
      g.DrawEllipse(&pen, cx - r, cy - r, 2 * r, 2 * r);
    else
      g.FillEllipse(&brush, cx - r, cy - r, 2 * r, 2 * r);
    if (event.flags & MAUS_EVENT_FOCUSED) {
      Gdiplus::Pen focus(Gdiplus::Color(255, 255, 255, 255), 1);
      focus.SetDashStyle(Gdiplus::DashStyleDot);
      g.DrawRectangle(&focus, cx - r - 4, cy - r - 4, 2 * r + 8, 2 * r + 8);
    }
  }
  void paint() {
    PAINTSTRUCT paint{};
    HDC dc = BeginPaint(hwnd_, &paint);
    if (!dc)
      return;
    try {
      Gdiplus::Graphics graphics(dc);
      gd_check(graphics.DrawImage(bitmap_.get(), 0, 0), L"Paint timeline");
      int dx = drag_ ? static_cast<int>(std::clamp(current_x_ - down_x_,
                                                   -static_cast<double>(width_),
                                                   static_cast<double>(width_)))
                     : 0;
      gd_check(graphics.DrawImage(selection_bitmap_.get(), dx, 0),
               L"Paint timeline selection");
      Gdiplus::Pen play(Gdiplus::Color(255, 255, 110, 153), 2);
      float position = static_cast<float>(x(state_.position_ms));
      graphics.DrawLine(&play, position, static_cast<float>(dip(24)), position,
                        static_cast<float>(dip(204)));
      if (focus_event_ && focus_event_->event_index == focused_) {
        double px = x(focus_event_->time_ms);
        if (px >= 0 && px < width_) {
          float cy = static_cast<float>(
              dip(54 + static_cast<int>(focus_event_->button - 1) * 60));
          float r = static_cast<float>(scale(state_.node_size_dip / 2 + 4));
          Gdiplus::Pen focus(Gdiplus::Color(255, 255, 255, 255), 1);
          focus.SetDashStyle(Gdiplus::DashStyleDot);
          graphics.DrawRectangle(&focus, static_cast<float>(px) - r, cy - r,
                                 r * 2, r * 2);
        }
      }
      if (marquee_) {
        Gdiplus::Pen band(Gdiplus::Color(255, 255, 255, 255), 1);
        graphics.DrawRectangle(
            &band, static_cast<float>(std::min(down_x_, current_x_)),
            static_cast<float>(std::min(down_y_, current_y_)),
            static_cast<float>(std::abs(current_x_ - down_x_)),
            static_cast<float>(std::abs(current_y_ - down_y_)));
      }
      if (!active_ && !failed_ && receipt_.batch_sequence) {
        receipt_.status = receipt_.submitted_source_count
                              ? MAUS_RECEIPT_PIXELS_SUBMITTED
                              : MAUS_RECEIPT_EMPTY;
        receipt_.paint_count++;
        LARGE_INTEGER qpc{};
        QueryPerformanceCounter(&qpc);
        receipt_.submission_qpc = static_cast<uint64_t>(qpc.QuadPart);
        receipt_.damage = {paint.rcPaint.left, paint.rcPaint.top,
                           paint.rcPaint.right, paint.rcPaint.bottom};
      }
    } catch (...) {
      EndPaint(hwnd_, &paint);
      throw;
    }
    EndPaint(hwnd_, &paint);
  }
  void press(double px, double py, bool ctrl, bool shift_key) {
    if (!editable())
      return;
    cancel();
    if (hwnd_)
      SetFocus(hwnd_);
    gesture_ = next_gesture_++;
    down_ = true;
    down_x_ = current_x_ = px;
    down_y_ = current_y_ = py;
    if (hwnd_)
      SetCapture(hwnd_);
    marquee_ = shift_key;
    if (marquee_)
      return;
    select_mode_ = ctrl ? MAUS_SELECT_TOGGLE : MAUS_SELECT_REPLACE;
    pending_ = true;
    MausPickRequestV1 request{
        context(),
        geometry_,
        MAUS_SURFACE_TIMELINE,
        select_mode_,
        px,
        py,
        scale(std::max(7.0, state_.node_size_dip / 2 + 3)),
        view_,
        content(),
        MAUS_PICK_NO_HIT_SEEK | MAUS_PICK_BEGIN_GESTURE,
        0};
    emit(MAUS_COMMAND_PICK, request);
  }
  void move(double px, double py) {
    if (!down_)
      return;
    current_x_ = px;
    current_y_ = py;
    if (std::abs(px - down_x_) + std::abs(py - down_y_) > scale(3))
      moved_ = true;
    if (drag_ || marquee_)
      repaint();
  }
  void release(double px, double py) {
    if (!down_)
      return;
    move(px, py);
    down_ = false;
    if (hwnd_ && GetCapture() == hwnd_)
      ReleaseCapture();
    if (marquee_) {
      uint32_t mask = 0;
      for (uint32_t i = 0; i < 3; ++i) {
        double y = dip(54 + static_cast<int>(i) * 60);
        if (y >= std::min(down_y_, py) && y <= std::max(down_y_, py))
          mask |= 1u << i;
      }
      emit(MAUS_COMMAND_SELECT,
           MausSelectionV1{context(), MAUS_SELECT_BAND, mask, 0,
                           std::min(time(down_x_), time(px)),
                           std::max(time(down_x_), time(px))});
      emit(MAUS_COMMAND_GESTURE_CANCEL, context());
      marquee_ = false;
      gesture_ = 0;
      repaint();
      return;
    }
    if (pending_ && moved_) {
      cancel();
      return;
    }
    if (drag_) {
      if (moved_)
        emit(MAUS_COMMAND_SHIFT,
             MausShiftV1{context(), shift(), view_.snap_ms});
      else
        emit(MAUS_COMMAND_GESTURE_CANCEL, context());
      drag_ = false;
      gesture_ = 0;
      repaint();
    }
  }
  void key(UINT key, bool ctrl, bool shift_key) {
    if (key == VK_ESCAPE) {
      if (gesture_)
        cancel();
      else
        emit(MAUS_COMMAND_STOP, context());
      return;
    }
    if (key == VK_TAB && !editable()) {
      // Busy/rebuilding views cannot navigate document events, but keyboard
      // users must still be able to reach the other host controls.
      if (hwnd_)
        SetFocus(GetNextDlgTabItem(parent_, hwnd_, shift_key));
      return;
    }
    if (!editable())
      return;

    if (key == VK_TAB || key == VK_LEFT || key == VK_RIGHT) {
      if (accessibility_focus_ && focused_ < state_.event_count) {
        emit(
            MAUS_COMMAND_SELECT,
            MausSelectionV1{context(), MAUS_SELECT_REPLACE, 0, focused_, 0, 0});
        accessibility_focus_ = false;
      }
      int direction = (key == VK_LEFT || (key == VK_TAB && shift_key)) ? -1 : 1;
      if (key != VK_TAB && (ctrl || shift_key) && state_.selection_count) {
        gesture_ = next_gesture_++;
        emit(MAUS_COMMAND_GESTURE_BEGIN, context());
        emit(MAUS_COMMAND_SHIFT,
             MausShiftV1{context(), direction * (shift_key ? 100 : 1), 0});
        gesture_ = 0;
      } else
        emit(MAUS_COMMAND_NAVIGATE,
             MausNavigateV1{context(), direction,
                            static_cast<uint32_t>(key == VK_TAB
                                                      ? MAUS_NAV_LEAVE
                                                      : MAUS_NAV_CLAMP),
                            0, 0});
      return;
    }
    const bool focus_selection = key == VK_RETURN && accessibility_focus_ &&
                                 focused_ < state_.event_count;
    if (focus_selection) {
      emit(MAUS_COMMAND_SELECT,
           MausSelectionV1{context(), MAUS_SELECT_REPLACE, 0, focused_, 0, 0});
      accessibility_focus_ = false;
    }
    if (key == VK_RETURN && (state_.selection_count == 1 || focus_selection))
      emit(MAUS_COMMAND_PROPERTIES, context());
    else if (key == VK_DELETE)
      emit(MAUS_COMMAND_DELETE, context());
    else if (key == VK_OEM_PLUS || key == VK_ADD || key == VK_OEM_MINUS ||
             key == VK_SUBTRACT) {
      auto next = view_;
      bool plus = key == VK_OEM_PLUS || key == VK_ADD;
      next.span_ms = plus ? std::max<uint64_t>(1, next.span_ms / 2)
                          : std::min<uint64_t>(300000, next.span_ms > 150000
                                                           ? 300000
                                                           : next.span_ms * 2);
      emit(MAUS_COMMAND_VIEWPORT, MausViewportCommandV1{context(), next});
    }
  }
  static LRESULT CALLBACK procedure(HWND window, UINT message, WPARAM w,
                                    LPARAM l) noexcept {
    auto *self = reinterpret_cast<NativeTimeline *>(
        GetWindowLongPtrW(window, GWLP_USERDATA));
    if (message == WM_NCCREATE) {
      self = static_cast<NativeTimeline *>(
          reinterpret_cast<CREATESTRUCTW *>(l)->lpCreateParams);
      SetWindowLongPtrW(window, GWLP_USERDATA,
                        reinterpret_cast<LONG_PTR>(self));
    }
    try {
      if (self) {
        LRESULT accessible_result = 0;
        if (self->handle_message(window, message, w, l, accessible_result))
          return accessible_result;
        switch (message) {
        case WM_PAINT:
          if (self->bitmap_) {
            self->paint();
            return 0;
          }
          break;
        case WM_ERASEBKGND:
          return 1;
        case WM_GETDLGCODE:
          return DLGC_WANTARROWS | DLGC_WANTTAB | DLGC_WANTCHARS;
        case WM_LBUTTONDOWN:
          self->press(GET_X_LPARAM(l), GET_Y_LPARAM(l),
                      (GetKeyState(VK_CONTROL) & 0x8000) != 0,
                      (GetKeyState(VK_SHIFT) & 0x8000) != 0);
          return 0;
        case WM_MOUSEMOVE:
          self->move(GET_X_LPARAM(l), GET_Y_LPARAM(l));
          return 0;
        case WM_LBUTTONUP:
          self->release(GET_X_LPARAM(l), GET_Y_LPARAM(l));
          return 0;
        case WM_CAPTURECHANGED:
          if (self->down_ && reinterpret_cast<HWND>(l) != window)
            self->cancel();
          return 0;
        case WM_KEYDOWN:
          self->key(static_cast<UINT>(w),
                    (GetKeyState(VK_CONTROL) & 0x8000) != 0,
                    (GetKeyState(VK_SHIFT) & 0x8000) != 0);
          return 0;
        case WM_MOUSEWHEEL: {
          auto view = self->view_;
          uint64_t distance = std::max<uint64_t>(1, view.span_ms / 10);
          if (GET_WHEEL_DELTA_WPARAM(w) > 0)
            view.start_ms -= std::min(view.start_ms, distance);
          else
            view.start_ms += std::min(distance, UINT64_MAX - view.start_ms);
          self->emit(MAUS_COMMAND_VIEWPORT,
                     MausViewportCommandV1{self->context(), view});
          return 0;
        }
        }
      }
    } catch (const Error &error) {
      if (self) {
        self->failed_ = true;
        self->cancel();
        self->failure_(error.result, error.message.c_str());
      }
    } catch (...) {
      if (self)
        self->failure_(MAUS_E_INTERNAL, L"Timeline window failure");
    }
    return DefWindowProcW(window, message, w, l);
  }

public:
  NativeTimeline(HWND parent, CommandSink sink, FailureSink failure,
                 bool create_windows)
      : parent_(parent), sink_(std::move(sink)), failure_(std::move(failure)) {
    receipt_.surface = MAUS_SURFACE_TIMELINE;
    class_ =
        L"MausTimeline_" + std::to_wstring(reinterpret_cast<uintptr_t>(this));
    WNDCLASSEXW cls{sizeof(cls)};
    cls.lpfnWndProc = procedure;
    cls.hInstance = GetModuleHandleW(nullptr);
    cls.lpszClassName = class_.c_str();
    cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    if (!create_windows) {
      allocate();
      return;
    }
    try {
      atom_ = RegisterClassExW(&cls);
      native_check(atom_ != 0, L"Register timeline");
      hwnd_ = CreateWindowExW(0, class_.c_str(), L"Three-track event timeline",
                              WS_CHILD | WS_VISIBLE | WS_TABSTOP, 0, 0, 1, 204,
                              parent_, nullptr, cls.hInstance, this);
      native_check(hwnd_ != nullptr, L"Create timeline");
      accessibility_ =
          create_accessibility(parent_, hwnd_, MAUS_SURFACE_TIMELINE, sink_,
                               failure_, [this](uint64_t index) {
                                 focused_ = index;
                                 accessibility_focus_ = true;
                                 for (const auto &item : accessible_items_)
                                   if (item.event.event_index == index) {
                                     focus_event_ = item.event;
                                     break;
                                   }
                                 if (hwnd_)
                                   SetFocus(hwnd_);
                                 publish_accessibility(true);
                                 repaint();
                               });
      allocate();
    } catch (...) {
      release_resources();
      throw;
    }
  }
  ~NativeTimeline() override { release_resources(); }
  void release_resources() noexcept {
    cancel();
    if (accessibility_)
      try {
        accessibility_->close();
      } catch (...) {
      }
    accessibility_.reset();
    if (hwnd_)
      DestroyWindow(hwnd_);
    hwnd_ = nullptr;
    if (atom_)
      UnregisterClassW(class_.c_str(), GetModuleHandleW(nullptr));
    atom_ = 0;
  }
  HWND window() const noexcept override { return hwnd_; }
  void dpi(UINT value) override {
    require(value >= 48 && value <= 768, L"Invalid timeline DPI");
    if (value == dpi_)
      return;
    cancel();
    dpi_ = value;
    ++geometry_;
    committed_ = false;
    receipt_.status = MAUS_RECEIPT_REBUILDING;
    accessible_items_.clear();
    accessible_slots_.clear();
    focus_event_.reset();
    publish_accessibility(true);
  }
  void resize(int px, int py, int width, int height) override {
    require(width > 0 && width <= 16384 && height >= dip(204),
            L"Invalid timeline size");
    if (width_ != width || height_ != height) {
      cancel();
      width_ = width;
      height_ = height;
      view_.physical_width =
          static_cast<uint32_t>(std::max(1, width - dip(64)));
      ++geometry_;
      allocate();
      committed_ = false;
      receipt_.status = MAUS_RECEIPT_REBUILDING;
    }
    if (hwnd_) {
      MoveWindow(hwnd_, px, py, width, height, TRUE);
      refresh_accessibility_bounds();
    }
    if (!committed_)
      publish_accessibility(true);
  }
  void state(ViewIdentity id, const MausStateV1 &state) override {
    const bool same_view = id == id_;
    const auto prior = state_;
    if (id != id_) {
      cancel();
      accessible_items_.clear();
      accessible_slots_.clear();
      focused_ = UINT64_MAX;
      focus_event_.reset();
      accessibility_focus_ = false;
      if (id.document_token != id_.document_token ||
          id.view_revision != id_.view_revision)
        sequence_ = 0;
      id_ = id;
      active_ = failed_ = false;
      committed_ = false;
      has_last_ = false;
      capture_watermark_ = 0;
      receipt_ = {};
      receipt_.surface = MAUS_SURFACE_TIMELINE;
      receipt_.document_token = id.document_token;
      receipt_.view_revision = id.view_revision;
    }
    state_ = state;
    if (same_view && capture_ &&
        (state.transport == MAUS_RECORDING ||
         state.transport == MAUS_RECORD_PAUSE_PENDING ||
         state.transport == MAUS_RECORD_PAUSED ||
         state.transport == MAUS_RECORD_RESUME_PENDING)) {
      state_.event_count = std::max(prior.event_count, state.event_count);
      state_.duration_ms = std::max(prior.duration_ms, state.duration_ms);
      state_.position_ms = std::max(prior.position_ms, state.position_ms);
    }
    if (!same_view || prior.event_count != state_.event_count ||
        prior.selection_count != state_.selection_count ||
        prior.flags != state_.flags || prior.transport != state_.transport)
      publish_accessibility(true);
    repaint();
  }
  void viewport(const MausViewportV1 &next) override {
    require(next.span_ms > 0 && next.flags == 0 &&
                next.start_ms <= UINT64_MAX - next.span_ms,
            L"Invalid timeline viewport");
    cancel();
    view_ = next;
    view_.physical_width = static_cast<uint32_t>(std::max(1, width_ - dip(64)));
    ++geometry_;
    clear();
    committed_ = false;
    publish_accessibility(true);
    receipt_.status = MAUS_RECEIPT_REBUILDING;
    repaint();
  }
  MausViewportV1 viewport_value() const noexcept override { return view_; }
  void validate_batch(ViewIdentity id, const MausEventBatchV1 &batch,
                      const std::vector<MausVisibleEventV1> &events,
                      bool capture) const override {
    require(id == id_, L"Stale timeline view", MAUS_E_STALE);
    if (batch.flags & MAUS_BATCH_ABORT) {
      require((active_ || failed_) && batch.batch_sequence == sequence_ &&
                  events.empty(),
              L"Invalid timeline abort");
      return;
    }
    bool first = (batch.flags & MAUS_BATCH_FIRST) != 0,
         last = (batch.flags & MAUS_BATCH_LAST) != 0;
    bool append = (batch.flags & MAUS_BATCH_APPEND) != 0;
    require(!(first && active_) && !failed_, L"Timeline transaction busy",
            MAUS_E_BUSY);
    require(first ? batch.batch_sequence == sequence_ + 1 &&
                        batch.chunk_offset == 0
                  : active_ && batch.batch_sequence == sequence_ &&
                        batch.chunk_offset == consumed_ &&
                        batch.transaction_event_count == total_ &&
                        batch.source_event_count == source_count_ &&
                        batch.duration_ms == duration_ &&
                        append == append_ && capture == capture_ &&
                        (batch.flags & 48u) == targets_,
            L"Stale timeline transaction", MAUS_E_STALE);
    require(batch.chunk_offset <= batch.transaction_event_count &&
                events.size() <=
                    batch.transaction_event_count - batch.chunk_offset &&
                (!last || batch.chunk_offset + events.size() ==
                              batch.transaction_event_count),
            L"Invalid timeline count");
    const uint64_t cursor = first ? capture_watermark_ : last_index_ + 1;
    if (capture && append) {
      require(events.empty() || events.front().event_index == cursor,
              L"Capture source watermark gap");
      if (last)
        require(cursor <= batch.source_event_count &&
                    events.size() == batch.source_event_count - cursor,
                L"Capture source count mismatch");
    }
    bool previous = !first && has_last_;
    uint64_t index = last_index_, time = last_time_;
    for (const auto &event : events) {
      validate_event(event);
      require(event.event_index < batch.source_event_count &&
                  event.time_ms <= batch.duration_ms &&
                  (!previous ||
                   (event.event_index > index && event.time_ms >= time &&
                    (!(capture && append) || event.event_index == index + 1))),
              L"Invalid timeline event order");
      index = event.event_index;
      time = event.time_ms;
      previous = true;
    }
  }
  void invalidate_transaction(uint64_t sequence) noexcept override {
    if (sequence != sequence_ && sequence != sequence_ + 1)
      return;
    sequence_ = sequence;
    active_ = false;
    failed_ = true;
    committed_ = false;
    receipt_.status = MAUS_RECEIPT_FAILED;
    receipt_.submission_qpc = 0;
    cancel();
    try {
      publish_accessibility(true);
    } catch (...) {
      if (accessibility_)
        accessibility_->close();
    }
  }
  void batch(ViewIdentity id, const MausEventBatchV1 &batch,
             const std::vector<MausVisibleEventV1> &events,
             bool capture) override {
    validate_batch(id, batch, events, capture);
    require(id == id_, L"Stale timeline batch", MAUS_E_STALE);
    if (batch.flags & MAUS_BATCH_ABORT) {
      require((active_ || failed_) && batch.batch_sequence == sequence_ &&
                  events.empty(),
              L"Invalid timeline abort");
      active_ = failed_ = false;
      committed_ = false;
      receipt_.status = MAUS_RECEIPT_REBUILDING;
      cancel();
      return;
    }
    bool first = (batch.flags & MAUS_BATCH_FIRST) != 0,
         last = (batch.flags & MAUS_BATCH_LAST) != 0,
         append = (batch.flags & MAUS_BATCH_APPEND) != 0;
    if (first && active_)
      throw Error(MAUS_E_BUSY, L"Timeline transaction active");
    try {
      require(!failed_, L"Timeline needs abort", MAUS_E_BUSY);
      require(first ? batch.batch_sequence == sequence_ + 1 &&
                          batch.chunk_offset == 0
                    : active_ && batch.batch_sequence == sequence_,
              L"Invalid timeline sequence");
      uint64_t consumed = first ? 0 : consumed_;
      require(batch.chunk_offset == consumed &&
                  (!last ||
                   consumed + events.size() == batch.transaction_event_count),
              L"Invalid timeline chunk count");
      if (!first)
        require(batch.transaction_event_count == total_ &&
                    batch.source_event_count == source_count_ &&
                    append == append_ && (batch.flags & 48u) == targets_,
                L"Changed timeline transaction");
      uint64_t prior = last_index_;
      bool has_prior = !first && has_last_;
      for (const auto &event : events) {
        require(!has_prior || event.event_index > prior,
                L"Unordered timeline indices");
        if (capture && has_prior)
          require(event.event_index == prior + 1, L"Capture source gap");
        prior = event.event_index;
        has_prior = true;
      }
      if (first) {
        sequence_ = batch.batch_sequence;
        total_ = batch.transaction_event_count;
        source_count_ = batch.source_event_count;
        duration_ = batch.duration_ms;
        consumed_ = 0;
        targets_ = batch.flags & 48u;
        append_ = append;
        capture_ = capture;
        active_ = true;
        if (!capture || !append) {
          committed_ = false;
          publish_accessibility(true);
        }
        receipt_.status = MAUS_RECEIPT_REBUILDING;
        if (!append) {
          clear();
          accessible_items_.clear();
          accessible_slots_.clear();
          accessible_origin_ = {};
          if (hwnd_)
            ClientToScreen(hwnd_, &accessible_origin_);
          has_last_ = false;
          receipt_.submitted_source_count = 0;
        }
      }
      for (const auto &event : events) {
        draw(event);
        accessible_event(event);
        last_index_ = event.event_index;
        last_time_ = event.time_ms;
        has_last_ = true;
      }
      consumed_ += events.size();
      receipt_.submitted_source_count += events.size();
      if (last) {
        active_ = false;
        committed_ = true;
        capture_watermark_ = batch.source_event_count;
        receipt_.submitted_source_count =
            capture ? batch.source_event_count : consumed_;
        state_.duration_ms = batch.duration_ms;
        state_.event_count = batch.source_event_count;
        if (capture) {
          state_.position_ms = batch.duration_ms;
        }
        receipt_.batch_sequence = sequence_;
        receipt_.status =
            IsWindowVisible(hwnd_) ? MAUS_RECEIPT_NONE : MAUS_RECEIPT_OFFSCREEN;
      }
      repaint();
      if (last)
        publish_accessibility(!capture || !append);
    } catch (...) {
      failed_ = true;
      committed_ = false;
      receipt_.status = MAUS_RECEIPT_FAILED;
      cancel();
      throw;
    }
  }
  void pick(ViewIdentity id, const MausPickResultV1 &result) override {
    require(id == id_ && pending_ && result.gesture_id == gesture_ &&
                result.geometry_revision == geometry_,
            L"Stale timeline pick", MAUS_E_STALE);
    pending_ = false;
    require(!(result.flags & ~7u) &&
                !((result.flags & MAUS_PICK_HIT) &&
                  (result.flags & MAUS_PICK_SEEK)) &&
                (!(result.flags & MAUS_PICK_HIT) ||
                 result.event.event_index < state_.event_count) &&
                (!(result.flags & MAUS_PICK_SEEK) ||
                 result.seek_time_ms <= state_.duration_ms),
            L"Invalid timeline pick result");
    if (result.flags & MAUS_PICK_CANCELLED) {
      cancel();
      return;
    }
    if (result.flags & MAUS_PICK_HIT) {
      validate_event(result.event);
      picked_ = result.event;
      focused_ = picked_.event_index;
      uint32_t mode = select_mode_ == MAUS_SELECT_REPLACE &&
                              (picked_.flags & MAUS_EVENT_SELECTED)
                          ? MAUS_SELECT_ADD
                          : select_mode_;
      emit(MAUS_COMMAND_SELECT,
           MausSelectionV1{context(), mode, 0, picked_.event_index, 0, 0});
      if (down_ && select_mode_ == MAUS_SELECT_REPLACE) {
        drag_ = true;
        emit(MAUS_COMMAND_GESTURE_BEGIN, context());
      } else {
        emit(MAUS_COMMAND_GESTURE_CANCEL, context());
        gesture_ = 0;
      }
    } else if (result.flags & MAUS_PICK_SEEK) {
      MausValueV1 value{};
      value.kind = MAUS_VALUE_U64;
      value.data.u64 = result.seek_time_ms;
      emit(MAUS_COMMAND_SEEK, MausValueCommandV1{context(), value});
      emit(MAUS_COMMAND_GESTURE_CANCEL, context());
      gesture_ = 0;
    }
  }
  void focus(const MausFocusV1 &focus) override {
    require(focus.target == MAUS_FOCUS_NODE ||
                focus.target == MAUS_FOCUS_TIMELINE,
            L"Invalid timeline focus");
    focused_ =
        (focus.flags & MAUS_FOCUS_HAS_INDEX) ? focus.event_index : UINT64_MAX;
    if (hwnd_)
      SetFocus(hwnd_);
    accessibility_focus_ = false;
    publish_accessibility(true);
    repaint();
  }
  void cancel() noexcept override {
    bool emit_cancel = gesture_ && (down_ || pending_ || drag_);
    auto ctx = context();
    down_ = pending_ = drag_ = marquee_ = moved_ = false;
    gesture_ = 0;
    if (hwnd_ && GetCapture() == hwnd_)
      ReleaseCapture();
    if (emit_cancel)
      try {
        sink_(id_, MAUS_COMMAND_GESTURE_CANCEL, &ctx, sizeof(ctx));
      } catch (...) {
      }
    if (hwnd_)
      InvalidateRect(hwnd_, nullptr, FALSE);
  }
  void pointer_down(double x, double y, bool ctrl, bool shift_key) override {
    press(x, y, ctrl, shift_key);
  }
  bool handle_message(HWND window, UINT message, WPARAM w, LPARAM l,
                      LRESULT &result) override {
    if (window == parent_ && message == WM_MOVE)
      refresh_accessibility_bounds();
    return accessibility_ &&
           accessibility_->handle_message(window, message, w, l, result);
  }
  void property(const MausVisibleEventV1 &event,
                const std::wstring &original_id) override {
    auto selected = event;
    if (state_.selection_count == 1)
      selected.flags |= MAUS_EVENT_SELECTED;
    accessible_event(selected, original_id + L", " +
                                   std::to_wstring(event.time_ms) +
                                   L" milliseconds");
    publish_accessibility(true);
  }
  void pointer_move(double x, double y) override { move(x, y); }
  void pointer_up(double x, double y) override { release(x, y); }
  void key_down(UINT value, bool ctrl, bool shift_key) override {
    key(value, ctrl, shift_key);
  }
  uint32_t pixel(uint32_t x, uint32_t y) const noexcept override {
    if (x >= static_cast<uint32_t>(width_) ||
        y >= static_cast<uint32_t>(height_))
      return 0;
    uint32_t base = 0, selection = 0;
    memcpy(&base, raster_.data() + (size_t(y) * width_ + x) * 4, 4);
    int shifted =
        static_cast<int>(x) -
        (drag_ ? static_cast<int>(std::clamp(current_x_ - down_x_,
                                             -double(width_), double(width_)))
               : 0);
    if (shifted >= 0 && shifted < width_)
      memcpy(&selection, selected_.data() + (size_t(y) * width_ + shifted) * 4,
             4);
    return (selection >> 24) ? selection : base;
  }
  MausSurfaceReceiptV1 receipt() const noexcept override { return receipt_; }
  uint64_t owned_bytes() const noexcept override {
    uint64_t bytes = raster_.capacity() + selected_.capacity() +
                     accessible_items_.capacity() * sizeof(AccessibilityItem);
    for (const auto &item : accessible_items_)
      bytes += (item.name.capacity() + item.help.capacity()) * sizeof(wchar_t);
    // Map nodes have implementation-dependent allocator overhead; this estimate
    // includes links and bucket storage. Process working-set remains
    // authoritative.
    bytes +=
        accessible_slots_.bucket_count() * sizeof(void *) +
        accessible_slots_.size() *
            (sizeof(std::pair<const uint64_t, size_t>) + sizeof(void *) * 2);
    return bytes + (accessibility_ ? accessibility_->owned_bytes() : 0);
  }
};
} // namespace
std::unique_ptr<Timeline> create_timeline(HWND parent, CommandSink sink,
                                          FailureSink failure,
                                          bool create_windows) {
  return std::make_unique<NativeTimeline>(parent, std::move(sink),
                                          std::move(failure), create_windows);
}
} // namespace maus::nativewin
