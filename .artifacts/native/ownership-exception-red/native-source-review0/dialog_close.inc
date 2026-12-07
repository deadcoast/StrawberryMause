if (message == WM_CLOSE) {
          d->manager->reply(*d, MAUS_COMMAND_DIALOG_RESULT, MAUS_DIALOG_CANCEL);
          // Earlier queued changes still own their reply blobs. The presenter
          // drains them before acknowledging cancellation with DIALOG_CLOSE.
          ShowWindow(window, SW_HIDE);
          return 0;
        }