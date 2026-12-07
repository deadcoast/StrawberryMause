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
