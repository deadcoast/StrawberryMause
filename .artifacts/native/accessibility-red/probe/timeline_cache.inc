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
