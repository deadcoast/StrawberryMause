    std::shared_ptr<Dialog> dispatch_lifetime;
    if (d && !d->constructing && !d->closed) {
      const auto found = d->manager->dialogs_.find(d->spec.dialog_id);
      if (found != d->manager->dialogs_.end() && found->second.get() == d)
        dispatch_lifetime = found->second;
    }
