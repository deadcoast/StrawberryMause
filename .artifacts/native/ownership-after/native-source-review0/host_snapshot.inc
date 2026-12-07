      std::vector<Host *> snapshot;
      {
        std::lock_guard<std::mutex> lock(registry_mutex);
        // A different owner can delete its Host as soon as this lock releases.
        // Only this thread's hosts are safe to retain for subsequent routing.
        for (auto *item : hosts)
          if (item->owner == GetCurrentThreadId())
            snapshot.push_back(item);
      }
