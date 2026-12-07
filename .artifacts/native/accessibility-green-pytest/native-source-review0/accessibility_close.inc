  void close() noexcept override {
    std::lock_guard<std::mutex> guard(cache_->mutex);
    {std::lock_guard<std::mutex> registry(surfaces_mutex);
      auto found=surfaces.find(cache_->window);
      if(found!=surfaces.end()&&found->second.lock()==cache_)surfaces.erase(found);
    }
    cache_->alive = false; cache_->committed = false;
    std::deque<Request>().swap(cache_->queue);
    std::vector<AccessibilityItem>().swap(cache_->items);
    std::wstring().swap(cache_->name);std::wstring().swap(cache_->help);
    cache_->sink = {}; cache_->failure = {}; cache_->focus = {};
  }