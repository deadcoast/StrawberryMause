HRESULT describe_accessibility(HWND surface,uint64_t index,
                               const std::wstring& description,
                               const std::wstring& help) noexcept {
  try {
    std::shared_ptr<Cache> cache;
    {std::lock_guard<std::mutex> guard(surfaces_mutex);
      auto found=surfaces.find(surface);
      if(found==surfaces.end())return S_FALSE;
      cache=found->second.lock();
    }
    if(!cache)return UIA_E_ELEMENTNOTAVAILABLE;
    if(GetCurrentThreadId()!=cache->thread)return RPC_E_WRONG_THREAD;
    std::wstring previous_name,previous_help;
    ViewIdentity identity;
    std::wstring next_name(description),next_help(help);
    {std::lock_guard<std::mutex> guard(cache->mutex);
      if(!cache->alive||!cache->committed)return UIA_E_ELEMENTNOTAVAILABLE;
      identity=cache->identity;
      if(index==UINT64_MAX) {
        previous_name=cache->name;previous_help=cache->help;
        cache->name.swap(next_name);cache->help.swap(next_help);
      } else {
        auto found=std::find_if(cache->items.begin(),cache->items.end(),
            [&](const auto& item){return item.event.event_index==index;});
        if(found==cache->items.end())return S_FALSE;
        previous_name=found->name;previous_help=found->help;
        found->name.swap(next_name);found->help.swap(next_help);
      }
    }
    if(UiaClientsAreListening()) {
      auto* provider=new Provider(cache,identity,index);
      auto changed=[&](PROPERTYID property,const std::wstring& previous,
                       const std::wstring& current){
        if(previous==current)return;
        VARIANT before{},after{};before.vt=after.vt=VT_BSTR;
        if(SUCCEEDED(string_value(previous,&before.bstrVal))&&
            SUCCEEDED(string_value(current,&after.bstrVal)))
          UiaRaiseAutomationPropertyChangedEvent(provider,property,before,after);
        VariantClear(&before);VariantClear(&after);
      };
      changed(UIA_NamePropertyId,previous_name,description);
      changed(UIA_HelpTextPropertyId,previous_help,help);
      provider->Release();
    }
    return S_OK;
  }catch(...){return E_OUTOFMEMORY;}
}
