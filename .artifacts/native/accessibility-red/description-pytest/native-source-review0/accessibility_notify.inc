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
      const auto release = [](Provider *provider) { provider->Release(); };
      std::unique_ptr<Provider, decltype(release)> root(
          new Provider(cache_, identity, UINT64_MAX), release);
      if (structure)
        UiaRaiseStructureChangedEvent(root.get(), StructureChangeType_ChildrenInvalidated, nullptr, 0);
      if (selection) UiaRaiseAutomationEvent(root.get(), UIA_Selection_InvalidatedEventId);
      if (focus_changed) {
        if (index == UINT64_MAX)
          UiaRaiseAutomationEvent(root.get(), UIA_AutomationFocusChangedEventId);
        else {
          std::unique_ptr<Provider, decltype(release)> node(
              new Provider(cache_, identity, index), release);
          UiaRaiseAutomationEvent(node.get(), UIA_AutomationFocusChangedEventId);
        }
      }
    } catch (...) { /* A disconnected UIA client cannot fail the editor. */ }
  }