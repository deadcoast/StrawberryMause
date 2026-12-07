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
