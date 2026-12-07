  void close(uint64_t id) override {
    auto found = dialogs_.find(id);
    if (found == dialogs_.end())
      return;
    DestroyWindow(found->second->window);
    host_.release_owner(id);
    dialogs_.erase(found);
  }
