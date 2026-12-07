      for (auto *item : snapshot) {
        {
          std::lock_guard<std::mutex> lock(registry_mutex);
          if (!hosts.count(item))
            continue;
        }
        if (item->owner == GetCurrentThreadId() && item->keyboard(message)) {
          message.message = WM_NULL;
          message.wParam = message.lParam = 0;
          break;
        }
      }
