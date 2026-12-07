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
