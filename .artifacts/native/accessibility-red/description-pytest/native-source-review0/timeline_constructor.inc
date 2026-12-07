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
