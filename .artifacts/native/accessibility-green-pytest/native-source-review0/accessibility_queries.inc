bool same(const ViewIdentity &a, const ViewIdentity &b) { return a == b; }
HRESULT snapshot(const std::shared_ptr<Cache> &cache, ViewIdentity identity,
                 uint64_t index, Snapshot &out) try {
  std::lock_guard<std::mutex> guard(cache->mutex);
  if (!cache->alive || !cache->committed ||
      (index != UINT64_MAX && !same(identity, cache->identity)))
    return UIA_E_ELEMENTNOTAVAILABLE;
  out.window = cache->window;
  out.identity = cache->identity;
  out.enabled = cache->enabled;
  out.visible = cache->visible;
  out.focused_index = cache->focused_index;
  out.source_count = cache->state.event_count;
  out.selection_count = cache->state.selection_count;
  out.position = cache->state.position_ms;
  if (index == UINT64_MAX) {
    out.bounds = cache->bounds;
    out.name = cache->name;
    out.help = cache->help;
    out.focused = cache->focused && cache->focused_index == UINT64_MAX;
    for (const auto &item : cache->items) {
      out.children.push_back(item.event.event_index);
      if (item.event.flags & MAUS_EVENT_SELECTED)
        out.selected_children.push_back(item.event.event_index);
    }
    return S_OK;
  }
  for (const auto &item : cache->items) {
    if (item.event.event_index != index) continue;
    out.bounds = item.bounds;
    out.name = item.name;
    out.help = item.help;
    out.event = item.event;
    out.selected = (item.event.flags & MAUS_EVENT_SELECTED) != 0;
    out.focused = cache->focused && cache->focused_index == index;
    return S_OK;
  }
  return UIA_E_ELEMENTNOTAVAILABLE;
} catch (...) {
  return E_OUTOFMEMORY;
}
HRESULT enqueue(const std::shared_ptr<Cache> &cache, Request request) try {
  std::lock_guard<std::mutex> guard(cache->mutex);
  if (!cache->alive || !cache->committed || cache->identity != request.identity)
    return UIA_E_ELEMENTNOTAVAILABLE;
  if (!cache->enabled) return UIA_E_ELEMENTNOTENABLED;
  if (request.index != UINT64_MAX) {
    bool exists = false;
    for (const auto &item : cache->items)
      exists = exists || item.event.event_index == request.index;
    if (!exists) return UIA_E_ELEMENTNOTAVAILABLE;
  }
  if (cache->queue.size() >= MAX_COMMANDS) return HRESULT_FROM_WIN32(ERROR_BUSY);
  cache->queue.push_back(request);
  if (!PostMessageW(cache->owner, DRAIN,
                    reinterpret_cast<WPARAM>(cache.get()), 0)) {
    cache->queue.pop_back();
    return HRESULT_FROM_WIN32(GetLastError());
  }
  return S_OK;
} catch (...) {
  return E_OUTOFMEMORY;
}
