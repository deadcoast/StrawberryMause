if (d && d->explanation)
        SetWindowTextW(d->explanation, error.message.c_str());
    } catch (...) {
      if (d)
        d->host->fail(MAUS_E_INTERNAL, L"Native dialog failed");
    }