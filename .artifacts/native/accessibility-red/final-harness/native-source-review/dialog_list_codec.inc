std::wstring encode_list(const std::vector<std::wstring> &list) {
  std::wstring text;
  for (size_t i = 0; i < list.size(); ++i) {
    if (i)
      text += L"\r\n";
    text += L'"';
    for (wchar_t c : list[i]) {
      if (c == L'\\')
        text += L"\\\\";
      else if (c == L'\r')
        text += L"\\r";
      else if (c == L'\n')
        text += L"\\n";
      else if (c == L'"')
        text += L"\\\"";
      else
        text += c;
    }
    text += L'"';
  }
  return text;
}
std::vector<std::wstring> decode_list(const std::wstring &text) {
  std::vector<std::wstring> items;
  size_t offset = 0;
  while (offset < text.size()) {
    require(text[offset++] == L'"', L"List items must be quoted, one per line");
    std::wstring item;
    bool closed = false;
    while (offset < text.size()) {
      wchar_t c = text[offset++];
      if (c == L'"') {
        closed = true;
        break;
      }
      if (c == L'\\') {
        require(offset < text.size(), L"Incomplete list escape");
        c = text[offset++];
        if (c == L'n')
          c = L'\n';
        else if (c == L'r')
          c = L'\r';
        else
          require(c == L'\\' || c == L'"', L"Unknown list escape");
      }
      item += c;
    }
    require(closed, L"Unclosed list item");
    items.push_back(std::move(item));
    if (offset < text.size()) {
      require(text[offset++] == L'\r' && offset < text.size() &&
                  text[offset++] == L'\n',
              L"One list item per line");
    }
  }
  return items;
}
std::vector<uint8_t> utf16(const std::wstring &text) {
  std::vector<uint8_t> bytes(text.size() * 2);
  if (!bytes.empty())
    memcpy(bytes.data(), text.data(), bytes.size());
  return bytes;
}
std::vector<uint8_t> list_bytes(const std::vector<std::wstring> &list) {
  std::vector<uint8_t> bytes;
  auto integer = [&](uint64_t value) {
    auto offset = bytes.size();
    bytes.resize(offset + 8);
    memcpy(bytes.data() + offset, &value, 8);
  };
  integer(list.size());
  for (const auto &item : list) {
    integer(item.size());
    auto raw = utf16(item);
    bytes.insert(bytes.end(), raw.begin(), raw.end());
  }
  return bytes;
}
