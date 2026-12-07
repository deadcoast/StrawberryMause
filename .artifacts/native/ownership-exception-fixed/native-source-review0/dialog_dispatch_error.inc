      if (d && !d->closed && d->explanation)
        SetWindowTextW(d->explanation, error.message.c_str());
