      for (auto *item : snapshot) {
        {
          std::lock_guard<std::mutex> lock(registry_mutex);
          // Nested routing can destroy a later snapshot entry. Its address may
          // then be reused by another owner before this loop reaches it.
          if (!hosts.count(item) || item->owner != GetCurrentThreadId())
            continue;
        }
        if (item->keyboard(message)) {
          message.message = WM_NULL;
          message.wParam = message.lParam = 0;
          break;
        }
      }
