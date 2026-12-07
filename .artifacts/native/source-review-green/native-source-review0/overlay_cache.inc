    void accessible_event(const MausVisibleEventV1& event) {
        if (!windows_ || !(config_.flags&MAUS_OVERLAY_EDITING)) return;
        if (accessible_items_.size() == 4096 &&
            event.event_index != accessible_focus_ &&
            !(event.flags&(MAUS_EVENT_SELECTED|MAUS_EVENT_FOCUSED))) return;
        const auto p=point(event);
        const auto radius=std::max(12.,config_.node_size_dip/2+6)*scale();
        AccessibilityItem item;item.event=event;
        item.bounds={config_.origin_x+static_cast<LONG>(std::floor(p.x-radius)),
            config_.origin_y+static_cast<LONG>(std::floor(p.y-radius)),
            config_.origin_x+static_cast<LONG>(std::ceil(p.x+radius+1)),
            config_.origin_y+static_cast<LONG>(std::ceil(p.y+radius+1))};
        const wchar_t* buttons[]={L"Left",L"Right",L"Middle"};
        const wchar_t* actions[]={L"click",L"drag",L"release",L"move"};
        item.name=std::wstring(buttons[event.button-1])+L" "+actions[event.action-1]+
            L", event "+std::to_wstring(event.event_index)+L", "+
            std::to_wstring(event.time_ms)+L" milliseconds";
        item.help=L"Spatial event node. Invoke opens exact properties; keyboard focus is separate from selection.";
        if(accessible_items_.size()<4096) accessible_items_.push_back(std::move(item));
        else {
            const size_t slot=accessibility_replacement_slot(
                accessible_items_,event,accessible_focus_);
            if(slot!=SIZE_MAX)accessible_items_[slot]=std::move(item);
        }
    }
