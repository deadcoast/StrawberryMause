      std::vector<Host *> snapshot;
      {
        std::lock_guard<std::mutex> lock(registry_mutex);
        snapshot.assign(hosts.begin(), hosts.end());
      }
