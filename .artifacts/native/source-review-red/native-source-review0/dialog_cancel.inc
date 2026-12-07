if (id == CANCEL || id == DISCARD || id == ACCEPT || id == SAVE) {
            if (id != CANCEL && id != DISCARD)
              require(d->valid && d->validated == d->spec.input_revision,
                      L"Review latest valid preview before applying",
                      MAUS_E_BUSY);
            uint32_t result = id == CANCEL    ? MAUS_DIALOG_CANCEL
                              : id == DISCARD ? MAUS_DIALOG_DISCARD
                              : id == SAVE    ? MAUS_DIALOG_SAVE
                                              : MAUS_DIALOG_ACCEPT;
            d->manager->reply(*d, MAUS_COMMAND_DIALOG_RESULT, result);
            if (id == CANCEL) {
              d->host->release_owner(d->spec.dialog_id);
              ShowWindow(window, SW_HIDE);
            }
            return 0;
          }