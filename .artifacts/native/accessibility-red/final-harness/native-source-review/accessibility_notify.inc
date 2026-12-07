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
      auto *root = new Provider(cache_, identity, UINT64_MAX);
      if (structure)
        UiaRaiseStructureChangedEvent(root, StructureChangeType_ChildrenInvalidated, nullptr, 0);
      if (selection) UiaRaiseAutomationEvent(root, UIA_Selection_InvalidatedEventId);
      if (focus_changed) {
        if (index == UINT64_MAX)
          UiaRaiseAutomationEvent(root, UIA_AutomationFocusChangedEventId);
        else {
          auto *node = new Provider(cache_, identity, index);
          UiaRaiseAutomationEvent(node, UIA_AutomationFocusChangedEventId);
          node->Release();
        }
      }
      root->Release();
    } catch (...) { /* A disconnected UIA client cannot fail the editor. */ }
  }