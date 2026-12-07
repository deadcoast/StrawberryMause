#include "host_internal.h"
#include <commctrl.h>
#include <cerrno>
#include <iomanip>
#include <sstream>

namespace maus::nativewin {
namespace {
constexpr uint32_t EXPORT_BASE=500, ZOOM=510, SNAP=511;
constexpr const wchar_t* ACTIONS[]={L"click",L"drag",L"release",L"move"};
constexpr const wchar_t* BUTTONS[]={L"left",L"right",L"middle"};
HWND add(Host& host,uint32_t id,const wchar_t* cls,const wchar_t* text,DWORD style) {
    HWND child=CreateWindowExW(wcscmp(cls,L"Edit")==0?WS_EX_CLIENTEDGE:0,cls,text,
        WS_CHILD|WS_VISIBLE|style,0,0,10,10,host.window,
        reinterpret_cast<HMENU>(static_cast<uintptr_t>(id)),host.module,nullptr);
    native_check(child!=nullptr,L"Create native control");
    SendMessageW(child,WM_SETFONT,reinterpret_cast<WPARAM>(host.font),TRUE);
    host.controls.emplace(id,child);return child;
}
void combo(Host& host,uint32_t id,std::initializer_list<const wchar_t*> entries) {
    HWND child=add(host,id,L"ComboBox",L"",WS_TABSTOP|CBS_DROPDOWNLIST|WS_VSCROLL);
    for(auto* entry:entries)SendMessageW(child,CB_ADDSTRING,0,reinterpret_cast<LPARAM>(entry));
    SendMessageW(child,CB_SETCURSEL,0,0);
}
void menu(HMENU bar,const wchar_t* label,std::initializer_list<std::pair<uint32_t,const wchar_t*>> items) {
    HMENU popup=CreatePopupMenu();native_check(popup!=nullptr,L"Create menu");
    for(const auto& item:items)native_check(AppendMenuW(popup,MF_STRING,item.first,item.second),L"Append menu");
    native_check(AppendMenuW(bar,MF_POPUP,reinterpret_cast<UINT_PTR>(popup),label),L"Append menu group");
}
std::wstring number(double value) { std::wostringstream stream;stream.imbue(std::locale::classic());stream<<std::setprecision(17)<<value;return stream.str(); }
uint64_t integer(HWND control) {
    auto text=control_text(control);require(!text.empty(),L"An integer is required");uint64_t result=0;
    for(wchar_t character:text) {require(character>=L'0'&&character<=L'9',L"Expected an unsigned integer");
        auto digit=static_cast<uint64_t>(character-L'0');require(result<=(UINT64_MAX-digit)/10,L"Integer overflow");result=result*10+digit;}
    return result;
}
double real(HWND control) {
    auto text=control_text(control);std::wistringstream stream(text);stream.imbue(std::locale::classic());
    double result=0;stream>>std::noskipws>>result;require(stream.eof()&&!stream.fail()&&std::isfinite(result),L"Expected a finite decimal");return result;
}
void checked(HWND control,bool value){SendMessageW(control,BM_SETCHECK,value?BST_CHECKED:BST_UNCHECKED,0);}
void set(HWND control,const std::wstring& text){window_text(text);native_check(SetWindowTextW(control,text.c_str()),L"Set control text");}
}
std::wstring control_text(HWND control) {
    int size=GetWindowTextLengthW(control);require(size>=0,L"Invalid control text length");
    std::wstring result(static_cast<size_t>(size)+1,L'\0');
    int copied=GetWindowTextW(control,result.data(),size+1);
    require(copied==size,L"Control text changed during read",MAUS_E_NATIVE);result.resize(size);return result;
}
void create_controls(Host& h) {
    INITCOMMONCONTROLSEX init{sizeof(init),ICC_STANDARD_CLASSES|ICC_BAR_CLASSES};native_check(InitCommonControlsEx(&init),L"Initialize controls");
    HMENU bar=CreateMenu();native_check(bar!=nullptr,L"Create menu bar");SetMenu(h.window,bar);
    menu(bar,L"&File",{{MAUS_COMMAND_NEW,L"&New\tCtrl+N"},{MAUS_COMMAND_OPEN,L"&Open...\tCtrl+O"},
        {MAUS_COMMAND_SAVE,L"&Save\tCtrl+S"},{MAUS_COMMAND_SAVE_AS,L"Save &as...\tCtrl+Shift+S"},
        {MAUS_COMMAND_RECOVER,L"Recover recording..."},{MAUS_COMMAND_REPAIR,L"Inspect damaged file..."},
        {MAUS_COMMAND_MIGRATE,L"Migrate legacy file..."},{MAUS_COMMAND_SAVE_VERSION,L"Save version..."},
        {EXPORT_BASE,L"Export native pixels..."},{EXPORT_BASE+1,L"Export normalized JSON..."},
        {EXPORT_BASE+2,L"Export AppleScript..."},{EXPORT_BASE+3,L"Export MP4 reference canvas..."},
        {MAUS_COMMAND_CLOSE,L"Close"}});
    menu(bar,L"&Edit",{{MAUS_COMMAND_UNDO,L"&Undo\tCtrl+Z"},{MAUS_COMMAND_REDO,L"&Redo\tCtrl+Y"},
        {MAUS_COMMAND_INSERT,L"Insert event..."},{MAUS_COMMAND_DELETE,L"Delete selection\tDelete"},
        {MAUS_COMMAND_MERGE,L"Merge session..."},{MAUS_COMMAND_SCALE,L"Scale selection..."},
        {MAUS_COMMAND_SPACE,L"Space selection..."},{MAUS_COMMAND_METADATA,L"Session details..."}});
    menu(bar,L"&Playback",{{MAUS_COMMAND_RECORD_TOGGLE,L"Record / stop\tCtrl+R"},
        {MAUS_COMMAND_RECORD_PAUSE,L"Pause / resume recording"},{MAUS_COMMAND_PLAY_PAUSE,L"Play / pause\tSpace"},
        {MAUS_COMMAND_STOP,L"Stop\tEsc"},{MAUS_COMMAND_SET_RANGE,L"Set playback range..."},{MAUS_COMMAND_CLEAR_RANGE,L"Clear playback range"}});
    menu(bar,L"E&xtensions",{{MAUS_COMMAND_LOAD_PLUGIN,L"Load transform manifest..."},{MAUS_COMMAND_MANAGE_PLUGIN,L"Manage plugins..."},
        {MAUS_COMMAND_ANALYZE_PATTERNS,L"Analyze patterns..."},{MAUS_COMMAND_PLUGIN_EXPORT,L"Plugin export..."}});
    menu(bar,L"&Help",{{MAUS_COMMAND_HELP,L"StrawberryMaus help"}});
    const ACCEL keys[]={{FVIRTKEY|FCONTROL,'N',MAUS_COMMAND_NEW},{FVIRTKEY|FCONTROL,'O',MAUS_COMMAND_OPEN},
        {FVIRTKEY|FCONTROL|FSHIFT,'S',MAUS_COMMAND_SAVE_AS},{FVIRTKEY|FCONTROL,'S',MAUS_COMMAND_SAVE},
        {FVIRTKEY|FCONTROL,'Z',MAUS_COMMAND_UNDO},{FVIRTKEY|FCONTROL,'Y',MAUS_COMMAND_REDO},
        {FVIRTKEY|FCONTROL,'R',MAUS_COMMAND_RECORD_TOGGLE},{FVIRTKEY,VK_SPACE,MAUS_COMMAND_PLAY_PAUSE},
        {FVIRTKEY,VK_ESCAPE,MAUS_COMMAND_STOP},{FVIRTKEY,VK_DELETE,MAUS_COMMAND_DELETE}};
    h.accelerators=CreateAcceleratorTableW(const_cast<ACCEL*>(keys),static_cast<int>(std::size(keys)));
    native_check(h.accelerators!=nullptr,L"Create accelerators");
    for(const auto& item:std::initializer_list<std::pair<uint32_t,const wchar_t*>>{
        {MAUS_CONTROL_RECORD,L"Record"},{MAUS_CONTROL_RECORD_PAUSE,L"Pause recording"},
        {MAUS_CONTROL_PLAY,L"Play"},{MAUS_CONTROL_STOP,L"Stop"},{MAUS_CONTROL_OPEN,L"Open"},{MAUS_CONTROL_SAVE,L"Save"},
        {MAUS_CONTROL_APPLY_EVENT,L"Apply event"},{MAUS_CONTROL_DELETE,L"Delete"}})
        add(h,item.first,L"Button",item.second,WS_TABSTOP|BS_PUSHBUTTON);
    combo(h,MAUS_CONTROL_DISPLAY,{});combo(h,MAUS_CONTROL_SPEED,{L"0.25",L"0.5",L"1",L"1.5",L"2",L"4"});
    combo(h,MAUS_CONTROL_OPACITY,{L"0.25",L"0.5",L"0.75",L"1"});
    combo(h,MAUS_CONTROL_NODE_SIZE,{L"8",L"10",L"12",L"14",L"16",L"18",L"20"});
    combo(h,MAUS_CONTROL_PATH_WIDTH,{L"1",L"2",L"3",L"4"});
    combo(h,ZOOM,{L"1 s",L"5 s",L"10 s",L"30 s",L"1 min",L"5 min"});
    combo(h,SNAP,{L"Off",L"1 ms",L"10 ms",L"50 ms",L"100 ms"});SendMessageW(h.controls.at(SNAP),CB_SETCURSEL,2,0);
    for(const auto& item:std::initializer_list<std::pair<uint32_t,const wchar_t*>>{
        {MAUS_CONTROL_LOOP,L"Loop"},{MAUS_CONTROL_OVERLAY_VISIBLE,L"Overlay"},{MAUS_CONTROL_OVERLAY_EDITING,L"Edit overlay"},
        {MAUS_CONTROL_GRID,L"Grid"},{MAUS_CONTROL_CONTRAST,L"High contrast"}})
        add(h,item.first,L"Button",item.second,WS_TABSTOP|BS_AUTOCHECKBOX);
    for(uint32_t id: {MAUS_CONTROL_STATUS,MAUS_CONTROL_POSITION,MAUS_CONTROL_DURATION,MAUS_CONTROL_EVENT_COUNT})add(h,id,L"Static",L"",SS_LEFT);
    add(h,MAUS_CONTROL_PROPERTIES,L"Static",L"Event properties",SS_LEFT);
    for(uint32_t id=101;id<=103;++id)add(h,id,L"Edit",L"0",WS_TABSTOP|ES_AUTOHSCROLL);
    combo(h,104,{ACTIONS[0],ACTIONS[1],ACTIONS[2],ACTIONS[3]});combo(h,105,{BUTTONS[0],BUTTONS[1],BUTTONS[2]});
    for(uint32_t i=0;i<4;++i)add(h,106+i,L"Button",std::initializer_list<const wchar_t*>{L"Shift",L"Ctrl",L"Alt",L"Cmd"}.begin()[i],WS_TABSTOP|BS_AUTOCHECKBOX);
    add(h,201,L"Static",L"Time ms",SS_LEFT);add(h,202,L"Static",L"X",SS_LEFT);add(h,203,L"Static",L"Y",SS_LEFT);
    add(h,204,L"Static",L"Speed",SS_LEFT);add(h,205,L"Static",L"Opacity",SS_LEFT);
    add(h,206,L"Static",L"Node size",SS_LEFT);add(h,207,L"Static",L"Path width",SS_LEFT);
    add(h,208,L"Static",L"View",SS_LEFT);add(h,209,L"Static",L"Snap",SS_LEFT);
    update_state_controls(h);
}
void layout_controls(Host& h) {
    RECT rect{};GetClientRect(h.window,&rect);int width=std::max(640L,rect.right),height=std::max(430L,rect.bottom);
    auto at=[&](uint32_t id,int x,int y,int w,int tall=26){auto found=h.controls.find(id);if(found!=h.controls.end())MoveWindow(found->second,x,y,w,tall,TRUE);};
    int x=12;for(uint32_t id:{MAUS_CONTROL_RECORD,MAUS_CONTROL_RECORD_PAUSE,MAUS_CONTROL_PLAY,MAUS_CONTROL_STOP,MAUS_CONTROL_OPEN,MAUS_CONTROL_SAVE}){int w=id==MAUS_CONTROL_RECORD_PAUSE?130:72;at(id,x,10,w);x+=w+6;}
    at(MAUS_CONTROL_DISPLAY,x,10,std::max(100,width-x-12),250);
    at(204,12,46,44);at(MAUS_CONTROL_SPEED,58,42,62,220);at(MAUS_CONTROL_LOOP,128,44,64);
    at(MAUS_CONTROL_OVERLAY_VISIBLE,200,44,82);at(MAUS_CONTROL_OVERLAY_EDITING,288,44,104);at(MAUS_CONTROL_GRID,398,44,54);
    at(205,462,46,52);at(MAUS_CONTROL_OPACITY,516,42,64,180);at(MAUS_CONTROL_CONTRAST,592,44,130);
    at(206,12,78,66);at(MAUS_CONTROL_NODE_SIZE,80,74,56,240);at(207,146,78,70);at(MAUS_CONTROL_PATH_WIDTH,218,74,56,170);
    at(208,290,78,34);at(ZOOM,326,74,88,240);at(209,426,78,36);at(SNAP,464,74,88,210);
    at(MAUS_CONTROL_POSITION,568,78,145);at(MAUS_CONTROL_DURATION,715,78,145);at(MAUS_CONTROL_EVENT_COUNT,862,78,140);
    h.timeline->resize(12,110,width-24,204);
    at(MAUS_CONTROL_PROPERTIES,12,326,width-24);at(201,12,356,60);at(101,76,352,170);at(202,258,356,18);at(102,278,352,180);at(203,470,356,18);at(103,490,352,180);
    at(104,12,386,95,170);at(105,114,386,95,150);for(uint32_t i=0;i<4;++i)at(106+i,222+static_cast<int>(i)*64,386,62);
    at(MAUS_CONTROL_APPLY_EVENT,490,384,110);at(MAUS_CONTROL_DELETE,610,384,90);at(MAUS_CONTROL_STATUS,12,height-28,width-24,24);
}
void apply_control(Host& h,const MausControlV1& control,const Body& body) {
    auto label=window_text(body.text(control.label));
    if(control.control_id>=0x1000){EnableMenuItem(GetMenu(h.window),control.control_id,MF_BYCOMMAND|((control.flags&MAUS_CONTROL_ENABLED)?MF_ENABLED:MF_GRAYED));return;}
    if(control.control_id==MAUS_CONTROL_TITLE){set(h.window,label);ShowWindow(h.window,(control.flags&MAUS_CONTROL_VISIBLE)?SW_SHOWNOACTIVATE:SW_HIDE);return;}
    auto found=h.controls.find(control.control_id);require(found!=h.controls.end(),L"Unknown control ID");HWND child=found->second;
    if(control.value.kind==MAUS_VALUE_TEXT || control.value.kind==MAUS_VALUE_TEXT_TOKEN)label=window_text(h.value_text(control.value,body));
    else if(control.value.kind==MAUS_VALUE_U64)label=std::to_wstring(control.value.data.u64);
    else if(control.value.kind==MAUS_VALUE_F64){require(std::isfinite(control.value.data.f64),L"Nonfinite control value");label=number(control.value.data.f64);}
    if(!label.empty())set(child,label);EnableWindow(child,(control.flags&MAUS_CONTROL_ENABLED)!=0);ShowWindow(child,(control.flags&MAUS_CONTROL_VISIBLE)?SW_SHOWNA:SW_HIDE);
    checked(child,(control.flags&MAUS_CONTROL_CHECKED)!=0);SendMessageW(child,EM_SETREADONLY,(control.flags&MAUS_CONTROL_READONLY)!=0,0);
}
void update_state_controls(Host& h) {
    const bool idle=h.state.transport==MAUS_IDLE || h.state.transport==MAUS_ERROR;
    const bool recording=h.state.transport==MAUS_RECORDING || h.state.transport==MAUS_RECORD_PAUSE_PENDING || h.state.transport==MAUS_RECORD_PAUSED || h.state.transport==MAUS_RECORD_RESUME_PENDING;
    auto enable=[&](uint32_t id,bool value){auto it=h.controls.find(id);if(it!=h.controls.end())EnableWindow(it->second,value&&!h.mutation_failed);};
    for(uint32_t id:{MAUS_CONTROL_OPEN,MAUS_CONTROL_SAVE,MAUS_CONTROL_DISPLAY,MAUS_CONTROL_OVERLAY_EDITING})enable(id,idle);
    enable(MAUS_CONTROL_RECORD,idle||recording);enable(MAUS_CONTROL_RECORD_PAUSE,recording);enable(MAUS_CONTROL_STOP,!idle);
    enable(MAUS_CONTROL_PLAY,(idle&&h.state.event_count)||h.state.transport==MAUS_PLAYING||h.state.transport==MAUS_PLAY_PAUSED);
    for(uint32_t id=101;id<=109;++id)enable(id,idle&&h.state.selection_count==1&&!(h.state.flags&MAUS_PREVIEW_ONLY));
    enable(MAUS_CONTROL_APPLY_EVENT,idle&&h.state.selection_count==1);enable(MAUS_CONTROL_DELETE,idle&&h.state.selection_count>0);
    set(h.controls.at(MAUS_CONTROL_RECORD),recording?L"Stop record":L"Record");set(h.controls.at(MAUS_CONTROL_PLAY),h.state.transport==MAUS_PLAYING?L"Pause":L"Play");
    set(h.controls.at(MAUS_CONTROL_RECORD_PAUSE),h.state.transport==MAUS_RECORD_PAUSED?L"Resume recording":h.state.transport==MAUS_RECORD_PAUSE_PENDING?L"Pausing...":h.state.transport==MAUS_RECORD_RESUME_PENDING?L"Resuming...":L"Pause recording");
    checked(h.controls.at(MAUS_CONTROL_LOOP),(h.state.flags&MAUS_LOOP)!=0);checked(h.controls.at(MAUS_CONTROL_OVERLAY_VISIBLE),(h.state.flags&MAUS_OVERLAY_VISIBLE)!=0);
    checked(h.controls.at(MAUS_CONTROL_OVERLAY_EDITING),(h.state.flags&MAUS_OVERLAY_EDITING)!=0);checked(h.controls.at(MAUS_CONTROL_GRID),(h.state.flags&MAUS_GRID_VISIBLE)!=0);checked(h.controls.at(MAUS_CONTROL_CONTRAST),(h.state.flags&MAUS_HIGH_CONTRAST)!=0);
    set(h.controls.at(MAUS_CONTROL_POSITION),std::to_wstring(h.state.position_ms)+L" ms");set(h.controls.at(MAUS_CONTROL_DURATION),L"/ "+std::to_wstring(h.state.duration_ms)+L" ms");set(h.controls.at(MAUS_CONTROL_EVENT_COUNT),std::to_wstring(h.state.event_count)+L" events");
}
void update_property_controls(Host& h) {
    const auto& e=h.property.event;set(h.controls.at(101),std::to_wstring(e.time_ms));set(h.controls.at(102),number(e.normalized_x));set(h.controls.at(103),number(e.normalized_y));
    SendMessageW(h.controls.at(104),CB_SETCURSEL,e.action-1,0);SendMessageW(h.controls.at(105),CB_SETCURSEL,e.button-1,0);
    for(uint32_t i=0;i<4;++i)checked(h.controls.at(106+i),(e.modifiers&(1u<<i))!=0);
}
void handle_control(Host& h,uint32_t id,uint32_t notification,HWND) {
    if(id>=0x1000){h.action(id);return;}
    if(id>=EXPORT_BASE&&id<EXPORT_BASE+4){h.text_command(MAUS_COMMAND_EXPORT,std::initializer_list<const wchar_t*>{L"native",L"json",L"applescript",L"mp4"}.begin()[id-EXPORT_BASE]);return;}
    const std::map<uint32_t,uint32_t> actions={{MAUS_CONTROL_RECORD,MAUS_COMMAND_RECORD_TOGGLE},{MAUS_CONTROL_RECORD_PAUSE,MAUS_COMMAND_RECORD_PAUSE},{MAUS_CONTROL_PLAY,MAUS_COMMAND_PLAY_PAUSE},{MAUS_CONTROL_STOP,MAUS_COMMAND_STOP},{MAUS_CONTROL_OPEN,MAUS_COMMAND_OPEN},{MAUS_CONTROL_SAVE,MAUS_COMMAND_SAVE},{MAUS_CONTROL_DELETE,MAUS_COMMAND_DELETE}};
    auto action=actions.find(id);if(action!=actions.end()&&notification==BN_CLICKED){h.action(action->second);return;}
    if(id==MAUS_CONTROL_APPLY_EVENT&&notification==BN_CLICKED){
        MausEventEditV1 edit{h.context(),h.property.event.event_index,63,integer(h.controls.at(101)),real(h.controls.at(102)),real(h.controls.at(103)),
            static_cast<uint32_t>(SendMessageW(h.controls.at(104),CB_GETCURSEL,0,0)+1),static_cast<uint32_t>(SendMessageW(h.controls.at(105),CB_GETCURSEL,0,0)+1),0,0};
        require(edit.normalized_x>=0&&edit.normalized_x<=1&&edit.normalized_y>=0&&edit.normalized_y<=1,L"Coordinates must be normalized");
        for(uint32_t i=0;i<4;++i)if(SendMessageW(h.controls.at(106+i),BM_GETCHECK,0,0)==BST_CHECKED)edit.modifiers|=1u<<i;
        h.command(MAUS_COMMAND_EVENT_EDIT,edit);return;
    }
    const std::map<uint32_t,uint32_t> toggles={{MAUS_CONTROL_LOOP,MAUS_COMMAND_LOOP},{MAUS_CONTROL_OVERLAY_VISIBLE,MAUS_COMMAND_OVERLAY_VISIBLE},{MAUS_CONTROL_OVERLAY_EDITING,MAUS_COMMAND_OVERLAY_EDITING},{MAUS_CONTROL_GRID,MAUS_COMMAND_GRID},{MAUS_CONTROL_CONTRAST,MAUS_COMMAND_CONTRAST}};
    auto toggle=toggles.find(id);if(toggle!=toggles.end()&&notification==BN_CLICKED){MausValueV1 value{};value.kind=MAUS_VALUE_BOOL;value.data.u64=SendMessageW(h.controls.at(id),BM_GETCHECK,0,0)==BST_CHECKED;h.value_command(toggle->second,value);return;}
    if(notification!=CBN_SELCHANGE)return;
    if(id==MAUS_CONTROL_DISPLAY){auto selected=SendMessageW(h.controls.at(id),CB_GETCURSEL,0,0);if(selected>=0&&static_cast<size_t>(selected)<h.displays.size())h.text_command(MAUS_COMMAND_DISPLAY,h.displays[selected].first);return;}
    if(id==ZOOM||id==SNAP){MausViewportV1 view{0,10000,10,0,0};const uint64_t spans[]={1000,5000,10000,30000,60000,300000},snaps[]={0,1,10,50,100};auto index=SendMessageW(h.controls.at(ZOOM),CB_GETCURSEL,0,0);view.span_ms=spans[std::clamp<LRESULT>(index,0,5)];index=SendMessageW(h.controls.at(SNAP),CB_GETCURSEL,0,0);view.snap_ms=snaps[std::clamp<LRESULT>(index,0,4)];h.command(MAUS_COMMAND_VIEWPORT,MausViewportCommandV1{h.context(),view});return;}
    const std::map<uint32_t,uint32_t> scalars={{MAUS_CONTROL_SPEED,MAUS_COMMAND_SPEED},{MAUS_CONTROL_OPACITY,MAUS_COMMAND_OPACITY},{MAUS_CONTROL_NODE_SIZE,MAUS_COMMAND_NODE_SIZE},{MAUS_CONTROL_PATH_WIDTH,MAUS_COMMAND_PATH_WIDTH}};
    auto scalar=scalars.find(id);if(scalar!=scalars.end()){MausValueV1 value{};value.kind=MAUS_VALUE_F64;value.data.f64=real(h.controls.at(id));h.value_command(scalar->second,value);}
}
}
