std::wstring value_number(const MausValueV1 &value) {
  if (value.kind == MAUS_VALUE_U64)
    return std::to_wstring(value.data.u64);
  if (value.kind == MAUS_VALUE_I64)
    return std::to_wstring(value.data.i64);
  require(value.kind == MAUS_VALUE_F64 && std::isfinite(value.data.f64),
          L"Invalid numeric dialog value");
  std::wostringstream stream;
  stream.imbue(std::locale::classic());
  stream << std::setprecision(17) << value.data.f64;
  return stream.str();
}
MausValueV1 parse_number(const std::wstring &text, uint32_t kind) {
  require(!text.empty(), L"A numeric value is required");
  MausValueV1 value{};
  value.kind = kind;
  if (kind == MAUS_VALUE_U64 || kind == MAUS_VALUE_I64) {
    size_t i = 0;
    bool negative = kind == MAUS_VALUE_I64 && text[0] == L'-';
    if (negative)
      ++i;
    require(i < text.size(), L"Integer expected");
    uint64_t number = 0;
    uint64_t limit = kind == MAUS_VALUE_U64 ? UINT64_MAX
                     : negative             ? uint64_t(INT64_MAX) + 1
                                            : uint64_t(INT64_MAX);
    for (; i < text.size(); ++i) {
      require(text[i] >= L'0' && text[i] <= L'9', L"Integer expected");
      uint64_t digit = text[i] - L'0';
      require(number <= (limit - digit) / 10, L"Integer out of range");
      number = number * 10 + digit;
    }
    if (kind == MAUS_VALUE_U64)
      value.data.u64 = number;
    else
      value.data.i64 = negative ? (number == uint64_t(INT64_MAX) + 1
                                       ? INT64_MIN
                                       : -static_cast<int64_t>(number))
                                : static_cast<int64_t>(number);
    return value;
  }
  require(kind == MAUS_VALUE_F64, L"Unsupported numeric type");
  std::wistringstream stream(text);
  stream.imbue(std::locale::classic());
  stream >> std::noskipws >> value.data.f64;
  require(stream.eof() && !stream.fail() && std::isfinite(value.data.f64),
          L"Finite decimal expected");
  return value;
}
