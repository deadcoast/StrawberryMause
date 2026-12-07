  HRESULT STDMETHODCALLTYPE GetPropertyValue(PROPERTYID id, VARIANT *out)
      override try {
    if (!out) return E_POINTER;
    VariantInit(out);
    Snapshot value;
    HRESULT status = read(value);
    if (FAILED(status)) return status;
    if (id == UIA_NamePropertyId || id == UIA_HelpTextPropertyId ||
        id == UIA_AutomationIdPropertyId || id == UIA_ClassNamePropertyId ||
        id == UIA_FrameworkIdPropertyId) {
      std::wstring text = id == UIA_NamePropertyId ? value.name : value.help;
      if (id == UIA_AutomationIdPropertyId)
        text = root() ? L"MausSurface" : L"MausEvent-" + std::to_wstring(index_);
      if (id == UIA_ClassNamePropertyId) text = root() ? L"MausEventView" : L"MausEvent";
      if (id == UIA_FrameworkIdPropertyId) text = L"Win32";
      out->vt = VT_BSTR;
      return string_value(text, &out->bstrVal);
    }
    if (id == UIA_ControlTypePropertyId) {
      out->vt = VT_I4;
      out->lVal = root() ? UIA_ListControlTypeId : UIA_ListItemControlTypeId;
    } else if (id == UIA_IsControlElementPropertyId ||
               id == UIA_IsContentElementPropertyId ||
               id == UIA_IsEnabledPropertyId ||
               id == UIA_IsKeyboardFocusablePropertyId ||
               id == UIA_HasKeyboardFocusPropertyId ||
               id == UIA_IsOffscreenPropertyId) {
      out->vt = VT_BOOL;
      bool yes = true;
      if (id == UIA_IsEnabledPropertyId) yes = value.enabled;
      if (id == UIA_HasKeyboardFocusPropertyId) yes = value.focused;
      if (id == UIA_IsKeyboardFocusablePropertyId)
        yes = true;
      if (id == UIA_IsOffscreenPropertyId)
        yes = !value.visible || value.bounds.right <= value.bounds.left ||
              value.bounds.bottom <= value.bounds.top;
      out->boolVal = yes ? VARIANT_TRUE : VARIANT_FALSE;
    }
    return S_OK;
  } catch (...) {
    return E_OUTOFMEMORY;
  }
