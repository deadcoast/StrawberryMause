constexpr UINT DRAIN = WM_APP + 93;
constexpr size_t MAX_ITEMS = 4096, MAX_COMMANDS = 64;
struct Request {
  ViewIdentity identity;
  uint64_t index;
  uint32_t mode;
  bool invoke = false, focus = false;
};
struct Cache {
  std::mutex mutex;
  HWND owner = nullptr, window = nullptr;
  DWORD thread = GetCurrentThreadId();
  uint32_t kind = 0;
  bool alive = true, committed = false, enabled = false, focused = false;
  bool visible = false;
  ViewIdentity identity;
  uint64_t focused_index = UINT64_MAX;
  MausStateV1 state{};
  RECT bounds{};
  std::wstring name, help;
  std::vector<AccessibilityItem> items;
  std::deque<Request> queue;
  CommandSink sink;
  FailureSink failure;
  std::function<void(uint64_t)> focus;
};
std::mutex surfaces_mutex;
std::unordered_map<HWND,std::weak_ptr<Cache>> surfaces;
struct Snapshot {
  HWND window{};
  ViewIdentity identity;
  RECT bounds{};
  MausVisibleEventV1 event{};
  std::wstring name, help;
  bool enabled = false, focused = false, selected = false, visible = false;
  uint64_t focused_index = UINT64_MAX;
  uint64_t source_count = 0, selection_count = 0, position = 0;
  std::vector<uint64_t> children, selected_children;
};
