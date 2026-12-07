#include "../../src/maus/native/windows/accessibility.h"
#include <UIAutomation.h>
#include <oleacc.h>
#include <atomic>
#include <chrono>
#include <cstring>
#include <iostream>
#include <thread>
#include <vector>

using namespace maus::nativewin;
namespace {
unsigned assertions = 0;
void check(bool value, const char *message) {
  ++assertions;
  if (!value) throw std::runtime_error(message);
}
AccessibilitySurface *active = nullptr;
unsigned getobject_count = 0;
LRESULT CALLBACK window_proc(HWND window, UINT message, WPARAM w, LPARAM l) {
  if (message == WM_GETOBJECT) ++getobject_count;
  LRESULT result = 0;
  if (active && active->handle_message(window, message, w, l, result))
    return result;
  return DefWindowProcW(window, message, w, l);
}
void pump() {
  MSG message;
  while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
    TranslateMessage(&message); DispatchMessageW(&message);
  }
}
template<class T> T *query(IUnknown *object) {
  T *out = nullptr;
  check(SUCCEEDED(object->QueryInterface(__uuidof(T),
      reinterpret_cast<void **>(&out))) && out, "COM interface query");
  return out;
}
std::wstring name(IRawElementProviderSimple *provider) {
  VARIANT value;
  check(provider->GetPropertyValue(UIA_NamePropertyId, &value) == S_OK,
        "Provider name HRESULT");
  check(value.vt == VT_BSTR, "Provider name type");
  std::wstring result(value.bstrVal, SysStringLen(value.bstrVal));
  VariantClear(&value); return result;
}
struct Command { DWORD thread; ViewIdentity identity; uint32_t kind;
                 MausSelectionV1 selection{}; };
template<class T> T exported(HMODULE library,const char* name) {
  auto address=GetProcAddress(library,name);check(address!=nullptr,"Frozen ABI export exists");
  T result;static_assert(sizeof(result)==sizeof(address));
  std::memcpy(&result,&address,sizeof(result));return result;
}
MausResult MAUS_CALL wake(void* context) {
  auto* thread=static_cast<DWORD*>(context);
  return *thread==GetCurrentThreadId()?MAUS_OK:MAUS_E_THREAD;
}
void full_host(const wchar_t* path) {
  HMODULE library=LoadLibraryW(path);check(library!=nullptr,"Load actual full host DLL");
  auto abi=exported<decltype(&maus_ui_get_abi)>(library,"maus_ui_get_abi");
  MausAbiInfoV1 capabilities{sizeof(MausAbiInfoV1),MAUS_ABI_V1};
  check(abi(&capabilities)==MAUS_OK&&(capabilities.capabilities&MAUS_CAP_ACCESSIBILITY),
        "Actual host advertises verified UIA boundary");
  auto create=exported<decltype(&maus_ui_create)>(library,"maus_ui_create");
  auto apply=exported<decltype(&maus_ui_apply)>(library,"maus_ui_apply");
  auto diagnostic=exported<decltype(&maus_ui_get_diagnostics)>(library,"maus_ui_get_diagnostics");
  auto next=exported<decltype(&maus_ui_next_command)>(library,"maus_ui_next_command");
  auto destroy=exported<decltype(&maus_ui_destroy)>(library,"maus_ui_destroy");
  DWORD thread=GetCurrentThreadId();MausUiHandle handle=nullptr;
  const std::wstring title=L"Maus hidden UIA host nonce-681492";
  MausCreateV1 options{sizeof(MausCreateV1),MAUS_ABI_V1,wake,&thread,681492,64,0,
      {0,static_cast<uint32_t>(title.size())}};
  auto created=create(&options,title.data(),static_cast<uint32_t>(title.size()*2),&handle);
  if(created!=MAUS_OK){
    auto copy=exported<decltype(&maus_ui_copy_error)>(library,"maus_ui_copy_error");
    uint16_t error[1024]{};uint32_t needed=0;copy(handle,error,1024,&needed);
    std::wcerr<<L"Host create status "<<created<<L": "<<reinterpret_cast<wchar_t*>(error)<<L'\n';
  }
  check(created==MAUS_OK,"Create actual hidden host");
  auto publish=[&](uint32_t kind,const void* body,uint32_t count){
    MausPacketV1 header{MAUS_ABI_V1,sizeof(MausPacketV1),0,101,201,kind,count};
    std::vector<uint8_t> packet(sizeof(header)+count);
    std::memcpy(packet.data(),&header,sizeof(header));
    std::memcpy(packet.data()+sizeof(header),body,count);
    check(apply(handle,reinterpret_cast<const MausPacketV1*>(packet.data()),
        static_cast<uint32_t>(packet.size()))==MAUS_OK,"Publish actual host view");
  };
  MausStateV1 state{};state.edit_revision=301;state.duration_ms=100;
  state.event_count=1;state.speed=1;state.overlay_opacity=.75;
  state.node_size_dip=12;state.path_width_dip=1;
  publish(MAUS_UPDATE_STATE,&state,sizeof(state));
  struct Batch {MausEventBatchV1 batch;MausVisibleEventV1 event;} records{};
  records.batch.edit_revision=301;records.batch.batch_sequence=1;
  records.batch.source_event_count=1;records.batch.duration_ms=100;
  records.batch.transaction_event_count=1;
  records.batch.flags=MAUS_BATCH_FIRST|MAUS_BATCH_LAST|MAUS_BATCH_TIMELINE;
  records.batch.events={offsetof(Batch,event),1,sizeof(MausVisibleEventV1),0};
  records.event={0,42,.5,.5,MAUS_CLICK,MAUS_LEFT,0,0};
  publish(MAUS_UPDATE_EVENTS,&records,sizeof(records));
  const std::wstring focus_name=L"Left click, 42 milliseconds, event 1 of 1";
  const std::wstring focus_help=L"Control+arrows nudges by 1 ms; Enter edits properties.";
  MausFocusV1 focus{};focus.event_index=0;focus.target=MAUS_FOCUS_NODE;
  focus.flags=MAUS_FOCUS_HAS_INDEX;
  focus.accessible_description={sizeof(focus),static_cast<uint32_t>(focus_name.size())};
  focus.help={sizeof(focus)+static_cast<uint32_t>(focus_name.size()*2),
              static_cast<uint32_t>(focus_help.size())};
  std::vector<uint8_t> focus_payload(sizeof(focus)+(focus_name.size()+focus_help.size())*2);
  std::memcpy(focus_payload.data(),&focus,sizeof(focus));
  std::memcpy(focus_payload.data()+sizeof(focus),focus_name.data(),focus_name.size()*2);
  std::memcpy(focus_payload.data()+focus.help.offset_bytes,focus_help.data(),focus_help.size()*2);
  publish(MAUS_UPDATE_FOCUS,focus_payload.data(),static_cast<uint32_t>(focus_payload.size()));
  MausDiagnosticsV1 info{sizeof(MausDiagnosticsV1),MAUS_ABI_V1};
  check(diagnostic(handle,&info)==MAUS_OK,"Actual host diagnostics");
  HWND host=reinterpret_cast<HWND>(info.host_hwnd);
  HWND timeline=GetDlgItem(host,MAUS_CONTROL_TIMELINE);
  DWORD pid=0;
  check(GetWindowThreadProcessId(host,&pid)==thread&&pid==GetCurrentProcessId()&&
        !IsWindowVisible(host)&&!IsWindowVisible(timeline),"Exact owned hidden host provenance");
  std::atomic<bool> done=false;HRESULT result=E_FAIL;std::wstring event_name,event_help;
  std::thread client([&]{
    CoInitializeEx(nullptr,COINIT_MULTITHREADED);
    IUIAutomation* automation=nullptr;
    result=CoCreateInstance(__uuidof(CUIAutomation),nullptr,CLSCTX_INPROC_SERVER,
                            IID_PPV_ARGS(&automation));
    if(SUCCEEDED(result)) {
      IUIAutomationElement* element=nullptr;
      result=automation->ElementFromHandle(timeline,&element);
      if(SUCCEEDED(result)&&element) {
        VARIANT kind{};kind.vt=VT_I4;kind.lVal=UIA_ListItemControlTypeId;
        IUIAutomationCondition* condition=nullptr;
        result=automation->CreatePropertyCondition(UIA_ControlTypePropertyId,kind,&condition);
        if(SUCCEEDED(result)) {
          IUIAutomationElement* node=nullptr;
          result=element->FindFirst(TreeScope_Children,condition,&node);
          if(SUCCEEDED(result)&&node) {
            BSTR text=nullptr;result=node->get_CurrentName(&text);
            if(SUCCEEDED(result)&&text)event_name.assign(text,SysStringLen(text));
            SysFreeString(text);
            text=nullptr;result=node->get_CurrentHelpText(&text);
            if(SUCCEEDED(result)&&text)event_help.assign(text,SysStringLen(text));
            SysFreeString(text);
            IUIAutomationSelectionItemPattern* selection=nullptr;
            result=node->GetCurrentPatternAs(UIA_SelectionItemPatternId,
                __uuidof(IUIAutomationSelectionItemPattern),reinterpret_cast<void**>(&selection));
            if(SUCCEEDED(result)&&selection) {result=selection->Select();selection->Release();}
            node->Release();
          } else if(SUCCEEDED(result))result=E_FAIL;
          condition->Release();
        }
        element->Release();
      }
      automation->Release();
    }
    CoUninitialize();done=true;
  });
  auto deadline=std::chrono::steady_clock::now()+std::chrono::seconds(5);
  while(!done&&std::chrono::steady_clock::now()<deadline) {
    pump();MsgWaitForMultipleObjectsEx(0,nullptr,1,QS_ALLINPUT,MWMO_INPUTAVAILABLE);
  }
  if(!done){std::cerr<<"Actual host UIA client timed out\n";ExitProcess(4);}
  client.join();pump();
  check(SUCCEEDED(result)&&event_name==focus_name&&event_help==focus_help,
        "Actual host UIA client discovers named event and selects");
  std::vector<uint8_t> packet(MAUS_MAX_COMMAND_BYTES);uint32_t required=0;bool selected=false;
  for(unsigned i=0;i<64;++i) {
    auto status=next(handle,packet.data(),static_cast<uint32_t>(packet.size()),&required);
    if(status==MAUS_EMPTY)break;
    check(status==MAUS_OK,"Drain actual host native command queue");
    auto* header=reinterpret_cast<const MausPacketV1*>(packet.data());
    if(header->kind!=MAUS_COMMAND_SELECT)continue;
    auto* selection=reinterpret_cast<const MausSelectionV1*>(packet.data()+sizeof(*header));
    check(header->document_token==101&&header->view_revision==201&&
      selection->context.edit_revision==301&&selection->context.source==MAUS_SOURCE_ACCESSIBILITY&&
      selection->event_index==0&&selection->mode==MAUS_SELECT_REPLACE,
      "Actual host owner-drain preserves UIA command identity and payload");
    selected=true;
  }
  check(selected,"Actual UIA request reaches frozen ABI command queue");
  check(destroy(&handle)==MAUS_OK&&!handle&&!IsWindow(host)&&!IsWindow(timeline),
        "Actual host HWND and provider cleanup");
  FreeLibrary(library);
}
} // namespace
int wmain(int argc,wchar_t** argv) {
  try {
    check(SUCCEEDED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED)), "COM init");
    HWND foreground = GetForegroundWindow();
    WNDCLASSW cls{}; cls.lpfnWndProc = window_proc;
    cls.hInstance = GetModuleHandleW(nullptr); cls.lpszClassName = L"MausHiddenUIAProbe";
    check(RegisterClassW(&cls) != 0, "Register hidden probe class");
    HWND owner = CreateWindowW(cls.lpszClassName, L"Owned hidden UIA probe",
        WS_OVERLAPPEDWINDOW, 0, 0, 320, 240, nullptr, nullptr, cls.hInstance, nullptr);
    check(owner != nullptr && !IsWindowVisible(owner), "Hidden owner");
    HWND view = CreateWindowW(cls.lpszClassName, L"Timeline", WS_CHILD,
        0, 0, 300, 100, owner, nullptr, cls.hInstance, nullptr);
    check(view != nullptr && !IsWindowVisible(view), "Hidden custom view");
    DWORD owner_thread = GetCurrentThreadId();
    std::vector<Command> commands;
    std::vector<uint64_t> focused;
    auto surface = create_accessibility(owner, view, 1,
      [&](ViewIdentity identity, uint32_t kind, const void *data, uint32_t bytes) {
        Command command{GetCurrentThreadId(), identity, kind};
        if (kind == MAUS_COMMAND_SELECT) {
          check(bytes == sizeof(MausSelectionV1), "Selection payload size");
          command.selection = *static_cast<const MausSelectionV1 *>(data);
        }
        commands.push_back(command); return MAUS_OK;
      }, {}, [&](uint64_t index) { focused.push_back(index); });
    active = surface.get();
    HWND alternate=CreateWindowW(cls.lpszClassName,L"Owned hidden focus surrogate",
        WS_CHILD,0,100,100,20,owner,nullptr,cls.hInstance,nullptr);
    check(alternate!=nullptr&&!IsWindowVisible(alternate),"Hidden focus-route surrogate");
    SetFocus(view);
    SetFocus(node_focus_surface(view,alternate,GetFocus()));
    check(GetFocus()==view,"Timeline-origin NODE focus remains on timeline");
    SetFocus(alternate);
    SetFocus(node_focus_surface(view,alternate,GetFocus()));
    check(GetFocus()==alternate,"Overlay-origin NODE focus remains on overlay surrogate");
    SetFocus(view);
    check(node_focus_surface(view,nullptr,view)==view,"Missing overlay never captures focus");
    ViewIdentity identity{100, 200, 300};
    MausStateV1 state{}; state.transport = MAUS_IDLE;
    state.event_count = (UINT64_C(1) << 55); state.selection_count = 1;
    AccessibilityItem first{}, last{};
    first.event.event_index = 7; first.event.flags = MAUS_EVENT_SELECTED;
    first.bounds = {-120, 5, -108, 17}; first.name = L"Left click at 17 ms";
    first.help = L"Enter opens Properties";
    last.event.event_index = state.event_count - 1;
    last.bounds = {-20, 5, -8, 17}; last.name = L"Right release at 9007199254740993 ms";
    std::vector<AccessibilityItem> items{first, last};
    surface->update(identity, state, L"Timeline: 36028797018963968 events",
        L"Current viewport events; arrow navigation searches the complete session", items, true);
    HRESULT wrong_thread_text=S_OK;
    std::thread wrong_thread([&]{wrong_thread_text=describe_accessibility(view,7,L"wrong",L"wrong");});
    wrong_thread.join();
    check(wrong_thread_text==RPC_E_WRONG_THREAD,"Provider description is owner-thread only");
    auto *root = surface->provider(); check(root != nullptr, "Root COM provider");
    check(name(root) == L"Timeline: 36028797018963968 events", "Exact large count name");
    std::atomic<bool> client_done{false};
    HRESULT client_status = E_FAIL;
    std::wstring client_name;
    std::thread client([&] {
      HRESULT initialized = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
      IUIAutomation *automation = nullptr;
      client_status = CoCreateInstance(__uuidof(CUIAutomation), nullptr,
          CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&automation));
      if (SUCCEEDED(client_status)) {
        IUIAutomationElement *element = nullptr;
        client_status = automation->ElementFromHandle(view, &element);
        if (SUCCEEDED(client_status) && element) {
          BSTR text = nullptr;
          client_status = element->get_CurrentName(&text);
          if (SUCCEEDED(client_status) && text)
            client_name.assign(text, SysStringLen(text));
          SysFreeString(text); element->Release();
        }
        automation->Release();
      }
      if (SUCCEEDED(initialized)) CoUninitialize();
      client_done = true;
    });
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!client_done && std::chrono::steady_clock::now() < deadline) {
      pump(); MsgWaitForMultipleObjectsEx(0, nullptr, 1, QS_ALLINPUT, MWMO_INPUTAVAILABLE);
    }
    if (!client_done) {
      std::cerr << "Actual UIAutomation client timed out; owned process exits without input\n";
      ExitProcess(3);
    }
    client.join();
    check(SUCCEEDED(client_status) && client_name == L"Timeline: 36028797018963968 events",
          "Actual Windows UIAutomation client reads custom provider");
    check(getobject_count > 0, "Actual UIAutomation WM_GETOBJECT bridge");
    auto *fragment = query<IRawElementProviderFragment>(root);
    IRawElementProviderFragment *node = nullptr;
    check(fragment->Navigate(NavigateDirection_FirstChild, &node) == S_OK && node,
          "First represented node");
    auto *node_simple = query<IRawElementProviderSimple>(node);
    check(name(node_simple) == first.name, "Node event description");
    UiaRect bounds{};
    check(node->get_BoundingRectangle(&bounds) == S_OK && bounds.left == -120 &&
          bounds.width == 12, "Physical negative-origin bounds");
    auto *selection = query<ISelectionItemProvider>(node);
    BOOL selected = FALSE;
    check(selection->get_IsSelected(&selected) == S_OK && selected,
          "Selected non-color semantic state");
    auto *container = query<ISelectionProvider>(root);
    SAFEARRAY *selected_items = nullptr;
    check(container->GetSelection(&selected_items) == S_OK && selected_items,
          "Selected represented items");
    LONG upper = -1; SafeArrayGetUBound(selected_items, 1, &upper);
    check(upper == 0, "Exactly one selected represented event");
    SafeArrayDestroy(selected_items);
    IRawElementProviderFragment *last_node = nullptr;
    check(fragment->Navigate(NavigateDirection_LastChild, &last_node) == S_OK && last_node,
          "Last represented source index");
    auto *last_selection = query<ISelectionItemProvider>(last_node);
    HRESULT remote_result = E_FAIL;
    std::thread caller([&] { remote_result = last_selection->Select(); });
    caller.join();
    check(remote_result == S_OK && commands.empty(), "RPC only posts bounded native request");
    pump();
    check(commands.size() == 1 && commands[0].thread == owner_thread,
          "Command sink only runs owning thread");
    check(commands[0].identity == identity &&
          commands[0].selection.event_index == state.event_count - 1 &&
          commands[0].selection.context.source == MAUS_SOURCE_ACCESSIBILITY,
          "Exact revision/source/index marshalled");
    commands.clear();
    check(last_node->SetFocus() == S_OK && focused.empty(), "Focus is queued");
    pump();
    check(commands.empty() && focused.size() == 1 && focused[0] == last.event.event_index,
          "Native node focus never changes Python selection");
    auto *invoke = query<IInvokeProvider>(last_node);
    check(invoke->Invoke() == S_OK, "Node Properties invoke accepted");
    pump();
    check(commands.size() == 2 && commands[0].kind == MAUS_COMMAND_SELECT &&
          commands[1].kind == MAUS_COMMAND_PROPERTIES,
          "Properties invoke selects exact node before opening editor");
    commands.clear();
    check(selection->RemoveFromSelection() == S_OK &&
          selection->RemoveFromSelection() == S_OK, "Duplicate remove requests accepted");
    pump();
    check(commands.size() == 2 && commands[0].selection.mode == MAUS_SELECT_REMOVE &&
          commands[1].selection.mode == MAUS_SELECT_REMOVE,
          "UIA removal uses idempotent explicit REMOVE, never TOGGLE");
    commands.clear();
    state.transport = MAUS_PLAY_PAUSED;
    surface->update(identity, state, L"Paused timeline", L"Stop to edit", items, true);
    check(last_selection->Select() == UIA_E_ELEMENTNOTENABLED, "Paused playback edits rejected");
    state.transport = MAUS_IDLE;
    surface->update(identity, state, L"Rebuilding", L"", items, false);
    check(last_selection->Select() == UIA_E_ELEMENTNOTAVAILABLE, "Partial transaction cannot edit");
    surface->update(identity, state, L"Ready", L"", items, true);
    check(last_selection->Select() == S_OK, "Queue before identity change");
    ++identity.view_revision;
    surface->update(identity, state, L"New view", L"", items, true);
    pump();
    check(commands.empty(), "Old queued revision discarded before sink");
    VARIANT stale;
    check(node_simple->GetPropertyValue(UIA_NamePropertyId, &stale) == UIA_E_ELEMENTNOTAVAILABLE,
          "Retained stale node provider rejected");
    check(name(root) == L"New view", "HWND root survives revision changes");
    auto *new_root = surface->provider();
    auto *new_fragment = query<IRawElementProviderFragment>(new_root);
    IRawElementProviderFragment *new_node = nullptr;
    new_fragment->Navigate(NavigateDirection_FirstChild, &new_node);
    auto *new_selection = query<ISelectionItemProvider>(new_node);
    for (unsigned i = 0; i < 64; ++i)
      check(new_selection->Select() == S_OK, "Bounded mailbox accepts within capacity");
    check(new_selection->Select() == HRESULT_FROM_WIN32(ERROR_BUSY), "Mailbox saturation is explicit");
    surface->close(); pump();
    check(surface->owned_bytes()==0,"Close releases cached strings/geometry with retained COM providers");
    check(describe_accessibility(view,7,L"closed",L"closed")==S_FALSE,
          "Closed provider leaves no HWND registry entry");
    check(commands.empty(), "Close releases queued requests without callback");
    check(new_selection->Select() == UIA_E_ELEMENTNOTAVAILABLE, "Closed provider rejected");
    active = nullptr;
    new_selection->Release(); new_node->Release(); new_fragment->Release(); new_root->Release();
    invoke->Release(); last_selection->Release(); last_node->Release();
    container->Release(); selection->Release(); node_simple->Release(); node->Release();
    fragment->Release(); root->Release(); surface.reset();
    HWND edit = CreateWindowW(L"Edit", L"1152921504606846979", WS_CHILD,
        0, 100, 200, 24, owner, nullptr, cls.hInstance, nullptr);
    check(edit != nullptr, "Native standard Edit");
    check(SUCCEEDED(annotate_control(edit, L"Event time in milliseconds",
                                    L"Exact nonnegative integer")), "Native accessible annotation");
    IAccessible *accessible = nullptr;
    check(SUCCEEDED(AccessibleObjectFromWindow(edit, static_cast<DWORD>(OBJID_CLIENT),
        __uuidof(IAccessible), reinterpret_cast<void **>(&accessible))),
        "Actual native standard-control accessibility proxy");
    VARIANT self{}; self.vt = VT_I4; self.lVal = CHILDID_SELF;
    BSTR text = nullptr;
    check(accessible->get_accName(self, &text) == S_OK &&
          std::wstring(text) == L"Event time in milliseconds", "Actual native proxy name");
    SysFreeString(text); text = nullptr;
    check(accessible->get_accValue(self, &text) == S_OK &&
          std::wstring(text) == L"1152921504606846979", "Native Value remains exact");
    SysFreeString(text); accessible->Release();
    DestroyWindow(owner); pump();
    check(GetForegroundWindow() == foreground, "No foreground activation");
    check(!IsWindow(owner) && !IsWindow(view) && !IsWindow(edit), "Owned HWND cleanup");
    if(argc==2)full_host(argv[1]);
    check(GetForegroundWindow()==foreground,"Full host probe never activates");
    CoUninitialize();
    std::cout << assertions << " UIA COM/owner-queue assertions passed; hidden owned HWNDs only; no injected input\n";
    return 0;
  } catch (const std::exception &failure) {
    std::cerr << "After " << assertions << " assertions: " << failure.what() << '\n';
    return 1;
  }
}
