if (message == WM_CLOSE) {
          d->manager->reply(*d, MAUS_COMMAND_DIALOG_RESULT, MAUS_DIALOG_CANCEL);
          d->host->release_owner(d->spec.dialog_id);
          ShowWindow(window, SW_HIDE);
          return 0;
        }