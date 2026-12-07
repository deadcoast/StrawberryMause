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
