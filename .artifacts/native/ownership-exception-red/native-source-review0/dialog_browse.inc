  void browse(Dialog &d) {
    if (d.fields.empty())
      return;
    // The common dialog runs a nested message pump. A state update may close
    // this form (or its host) while the chooser still borrows its filter data.
    const auto retained = dialogs_.at(d.spec.dialog_id);
    std::vector<wchar_t> path(32768, L'\0');
    auto current = control_text(d.fields.front().input);
    require(current.size() < path.size(),
            L"Path exceeds native file dialog capacity", MAUS_E_TEXT);
    std::copy(current.begin(), current.end(), path.begin());
    OPENFILENAMEW request{sizeof(request)};
    request.hwndOwner = d.window;
    request.lpstrFilter =
        d.filters.empty()
            ? L"StrawberryMaus sessions\0*.maus.json;*.json\0All files\0*.*\0\0"
            : d.filters.data();
    request.lpstrFile = path.data();
    request.nMaxFile = static_cast<DWORD>(path.size());
    request.Flags =
        OFN_EXPLORER | OFN_NOCHANGEDIR | OFN_PATHMUSTEXIST |
        (d.spec.kind == MAUS_DIALOG_OPEN_FILE ? OFN_FILEMUSTEXIST
                                              : OFN_OVERWRITEPROMPT);
    BOOL accepted = d.spec.kind == MAUS_DIALOG_OPEN_FILE
                        ? GetOpenFileNameW(&request)
                        : GetSaveFileNameW(&request);
    if (retained->closed)
      return;
    if (accepted)
      set_text(d.fields.front().input, path.data());
    else
      require(CommDlgExtendedError() == 0, L"Native file picker failed",
              MAUS_E_NATIVE);
  }
