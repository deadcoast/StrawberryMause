#define NOMINMAX
#include "../../src/maus/native/windows/overlay.h"
#include <cmath>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <thread>
#include <vector>
using namespace maus::nativewin;
struct Command { uint32_t kind; ViewIdentity identity; std::vector<unsigned char> bytes; };
int checks=0;
void require(bool value,const char* message) {++checks;if(!value) throw std::runtime_error(message);}
MausVisibleEventV1 event(uint64_t index,uint32_t action,double x,double y,
    uint32_t button=MAUS_LEFT) {return {index,index*10,x,y,action,button,0,0};}
void capture_cache_checks() {
    uint64_t now=1000,sequence=0;
    const ViewIdentity id{9,1,1};
    auto view=create_overlay(nullptr,{},false,{},[&]{return now;});
    MausOverlayV1 style{0,0,400,400,1,.75,12,1,0,MAUS_OVERLAY_VISIBLE,0};
    require(view->configure(id,style)==MAUS_OK,"capture cache configure");
    auto send=[&](const std::vector<MausVisibleEventV1>& events,bool append,uint64_t count) {
        MausEventBatchV1 b{};b.edit_revision=1;b.batch_sequence=++sequence;
        b.source_event_count=count;b.duration_ms=count*10;b.transaction_event_count=events.size();
        b.first_source_index=events.empty()?0:events.front().event_index;
        b.flags=MAUS_BATCH_FIRST|MAUS_BATCH_LAST|MAUS_BATCH_OVERLAY|
            (append?MAUS_BATCH_APPEND:0);
        b.events={0,static_cast<uint32_t>(events.size()),sizeof(MausVisibleEventV1),0};
        require(view->batch(id,b,events.data(),true)==MAUS_OK,"capture cache batch");
    };
    auto pixels=[&] {
        std::vector<uint32_t> result;
        for(uint32_t y=0;y<style.physical_height;++y)
            for(uint32_t x=0;x<style.physical_width;++x) result.push_back(view->pixel(x,y));
        return result;
    };
    auto compare_full=[&] {
        const auto incremental=pixels();
        style.node_size_dip=13;require(view->configure(id,style)==MAUS_OK,"reference style");
        style.node_size_dip=12;require(view->configure(id,style)==MAUS_OK,"reference redraw");
        require(incremental==pixels(),"incremental pixels equal full live redraw");
    };
    send({},false,0);
    std::vector<MausVisibleEventV1> history={event(0,MAUS_CLICK,.1,.2),
        event(1,MAUS_DRAG,.4,.2),event(2,MAUS_RELEASE,.6,.2),
        event(3,MAUS_MOVE,.8,.8,MAUS_RIGHT)};
    send(history,true,4);now=1400;view->tick();
    const auto passes=view->live_raster_passes();
    require(view->configure(id,style)==MAUS_OK,"identical live configuration");
    require(view->live_raster_passes()==passes,"identical configuration must retain raster");
    style.opacity=.5;
    require(view->configure(id,style)==MAUS_OK,"opacity only configuration");
    require(view->live_raster_passes()==passes,"opacity changes do not rerasterize geometry");
    MausStateV1 state{};state.transport=MAUS_RECORDING;state.flags=style.flags;
    require(view->set_state(id,state)==MAUS_OK,"readout state");
    require(view->live_raster_passes()==passes,"readout state must not redraw live raster");
    history.push_back(event(4,MAUS_MOVE,.81,.8,MAUS_RIGHT));send({history.back()},true,5);
    auto damage=view->raster_damage();
    require(damage.left>280 && damage.top>280,"move damage excludes distant completed tail");
    compare_full();
    history.push_back(event(5,MAUS_CLICK,.8,.8,MAUS_RIGHT));send({history.back()},true,6);
    now=1500;view->tick();damage=view->raster_damage();
    require(damage.left>280 && damage.top>280,"ripple damage excludes unrelated tail");
    compare_full();
    const auto animated=pixels();
    send(history,false,6);
    require(animated==pixels(),"same identity reconstruction preserves active ripple age");
    now=1750;view->tick();
    const auto expired=pixels();send(history,false,6);
    require(expired==pixels(),"historical clicks do not restart ripples during reconstruction");
    history.push_back(event(6,MAUS_DRAG,.81,.8,MAUS_RIGHT));send({history.back()},true,7);
    damage=view->raster_damage();
    require(damage.left>280 && damage.top>280,"short drag excludes unrelated tail");
    compare_full();
    // State packets arrive before configuration; they must not hide style changes.
    style.flags|=MAUS_GRID_VISIBLE;state.flags=style.flags;
    require(view->set_state(id,state)==MAUS_OK,"grid state first");
    require(view->configure(id,style)==MAUS_OK,"grid configure after state");
    require(view->pixel(32,32)!=0,"grid appears after state then configure");
    style.physical_width=800;
    require(view->configure(id,style)==MAUS_OK,"live resize");
    require((view->pixel(648,320)>>24)>0,"live last node remaps without event replay");
    style.physical_width=400;require(view->configure(id,style)==MAUS_OK,"restore live size");
    for(uint64_t index=7;index<270;++index) {
        auto e=event(index,MAUS_DRAG,.8+double(index%10)/500,.8,MAUS_RIGHT);
        send({e},true,index+1);
    }
    compare_full();
    send({event(270,MAUS_CLICK,.9,.9,MAUS_RIGHT)},true,271);
    compare_full();
    // A sparse replacement's source watermark is independent of painted count.
    send({event(50,MAUS_CLICK,.1,.1),event(269,MAUS_DRAG,.3,.1)},false,271);
    require(view->pixel(40,13)==0,"replayed old click has no new ripple");
    send({event(271,MAUS_DRAG,.5,.1)},true,272);
    require(view->receipt().submitted_source_count==272,"rebuild retains full source watermark");
    compare_full();
    // Grid dots spanning a fractional dirty boundary must survive clipped redraw.
    style.display_scale=1.25;style.flags|=MAUS_HIGH_CONTRAST;
    require(view->configure(id,style)==MAUS_OK,"scaled high contrast live cache");
    send({event(272,MAUS_MOVE,.09,.09,MAUS_MIDDLE)},true,273);
    compare_full();
    view->close();
}
int main(int argc,char** argv) {
    try {
        const bool hidden_windows=argc==2 && std::strcmp(argv[1],"--hidden-windows")==0;
        unsigned native_windows_created=0;
        uint64_t now=1000;
        std::vector<Command> commands;
        auto overlay=create_overlay(nullptr,[&](ViewIdentity identity,uint32_t kind,
            const void* bytes,uint32_t count) {
            const auto first=static_cast<const unsigned char*>(bytes);
            commands.push_back({kind,identity,{first,first+count}}); return MAUS_OK;
        },false,{},[&]{return now;});
        const ViewIdentity identity{1,1,1};
        MausOverlayV1 config{-2560,-200,400,400,1,.75,12,1,0,
            MAUS_OVERLAY_VISIBLE|MAUS_OVERLAY_EDITING,0};
        require(overlay->configure(identity,config)==MAUS_OK,"configure");
        MausStateV1 state{}; state.transport=MAUS_IDLE; state.flags=config.flags;
        require(overlay->set_state(identity,state)==MAUS_OK,"state");
        MausVisibleEventV1 nodes[]={event(0,MAUS_CLICK,.25,.25),event(1,MAUS_RELEASE,.75,.25)};
        MausEventBatchV1 batch{}; batch.edit_revision=1; batch.batch_sequence=1;
        batch.source_event_count=2; batch.duration_ms=10; batch.transaction_event_count=2;
        batch.flags=MAUS_BATCH_FIRST|MAUS_BATCH_LAST|MAUS_BATCH_OVERLAY;
        batch.events={0,2,sizeof(MausVisibleEventV1),0};
        require(overlay->batch(identity,batch,nodes,false)==MAUS_OK,"snapshot");
        require((overlay->pixel(100,100)>>24)==255,"press must be filled");
        require(overlay->pixel(300,100)==0,"release center must be hollow");
        require(overlay->pixel(20,20)==0,"background must stay transparent");
        require(overlay->node_hit(300,100)&&overlay->node_hit(311,100),"hollow center and halo hit");
        require(!overlay->node_hit(313,100)&&!overlay->node_hit(200,100),"non-node clickthrough");
        require(overlay->receipt().status==MAUS_RECEIPT_OFFSCREEN,"no fake native paint receipt");
        require(!overlay->visual_hwnd()&&!overlay->hit_hwnd(),"offscreen creates no HWND");
        require(overlay->pointer_down(300,100)==MAUS_OK,"pick request");
        MausPickRequestV1 pick{}; std::memcpy(&pick,commands.back().bytes.data(),sizeof(pick));
        require(commands.back().kind==MAUS_COMMAND_PICK && pick.client_x==300,"full-source pick");
        MausPickResultV1 result{}; result.gesture_id=pick.context.gesture_id;
        result.geometry_revision=pick.geometry_revision; result.surface=MAUS_SURFACE_OVERLAY;
        result.flags=MAUS_PICK_HIT; result.event=nodes[1];
        require(overlay->pick_result(identity,result)==MAUS_OK,"pick result");
        overlay->pointer_move(340,140);
        require((overlay->pixel(340,130)>>24)>0,"local draft frame is painted");
        overlay->pointer_up(340,140);
        require(overlay->pixel(340,130)==0,"draft erased after release");
        int edits=0;
        for(const auto& command:commands) if(command.kind==MAUS_COMMAND_EVENT_EDIT) {
            MausEventEditV1 edit{};std::memcpy(&edit,command.bytes.data(),sizeof(edit));
            require(edit.event_index==1 && std::abs(edit.normalized_x-.85)<1e-12 &&
                std::abs(edit.normalized_y-.35)<1e-12,"shared coordinate roundtrip"); ++edits;
        }
        require(edits==1,"one release must produce one edit");
        require(overlay->pointer_down(100,100)==MAUS_OK,"second pick");
        std::memcpy(&pick,commands.back().bytes.data(),sizeof(pick));
        overlay->pointer_move(120,120);overlay->pointer_up(120,120);
        result.gesture_id=pick.context.gesture_id;
        require(overlay->pick_result(identity,result)==MAUS_E_STALE,"late drag cannot commit");
        auto invalid=batch;invalid.batch_sequence=2;nodes[0].normalized_x=2;
        const auto before=overlay->pixel(100,100);
        require(overlay->batch(identity,invalid,nodes,false)==MAUS_E_ARGUMENT,"invalid coordinates");
        require(overlay->pixel(100,100)==before,"invalid packet preserves raster");
        nodes[0].normalized_x=.25;
        auto partial=batch;partial.batch_sequence=2;partial.flags=MAUS_BATCH_FIRST|MAUS_BATCH_OVERLAY;
        partial.events.count=1;
        require(overlay->batch(identity,partial,nodes,false)==MAUS_OK,"first rebuild chunk");
        require(overlay->pointer_down(100,100)==MAUS_E_BUSY,"no editing partial raster");
        partial.flags=MAUS_BATCH_LAST|MAUS_BATCH_OVERLAY;partial.chunk_offset=1;
        partial.first_source_index=1;nodes[1].normalized_y=2;
        require(overlay->batch(identity,partial,nodes+1,false)==MAUS_E_ARGUMENT,"bad continuation");
        require(overlay->receipt().status==MAUS_RECEIPT_FAILED,"failed transaction is explicit");
        partial.flags=MAUS_BATCH_ABORT|MAUS_BATCH_OVERLAY;partial.events.count=0;
        require(overlay->batch(identity,partial,nullptr,false)==MAUS_OK,"abort failed sequence");
        nodes[1].normalized_y=.25;
        batch.batch_sequence=3;
        require(overlay->batch(identity,batch,nodes,false)==MAUS_OK,"new complete sequence");
        overlay->pointer_down(300,100);
        std::memcpy(&pick,commands.back().bytes.data(),sizeof(pick));
        result.gesture_id=pick.context.gesture_id;result.geometry_revision=pick.geometry_revision;
        require(overlay->pick_result(identity,result)==MAUS_OK,"cancel draft pick");
        overlay->pointer_move(350,150);overlay->key_down(VK_ESCAPE,false,false);
        require(overlay->pixel(350,140)==0,"escape restores draft pixels");
        overlay->pointer_up(350,150);
        int after_cancel=0;
        for(const auto& command:commands) if(command.kind==MAUS_COMMAND_EVENT_EDIT) ++after_cancel;
        require(after_cancel==1,"escape does not commit another edit");
        config.flags=MAUS_OVERLAY_VISIBLE;
        require(overlay->configure(identity,config)==MAUS_OK,"live config");
        MausVisibleEventV1 live[]={event(0,MAUS_CLICK,.2,.5),event(1,MAUS_DRAG,.4,.5),
            event(2,MAUS_RELEASE,.6,.5),event(3,MAUS_MOVE,.8,.5,MAUS_RIGHT)};
        batch.batch_sequence=4;batch.source_event_count=4;batch.duration_ms=30;
        batch.transaction_event_count=4;batch.events.count=4;
        require(overlay->batch(identity,batch,live,true)==MAUS_OK,"capture batch");
        require(overlay->pixel(240,200)==0,"live release remains hollow");
        now=1400;overlay->tick();
        require(overlay->pixel(80,194)==0,"expired actual click ripple disappears");
        auto next=event(4,MAUS_DRAG,.205,.5);
        batch.batch_sequence=5;batch.flags|=MAUS_BATCH_APPEND;batch.source_event_count=5;
        batch.duration_ms=40;batch.transaction_event_count=1;batch.first_source_index=4;
        batch.events.count=1;
        require(overlay->batch(identity,batch,&next,true)==MAUS_OK,"append actual drag");
        for(uint64_t i=5;i<350;++i) {
            next=event(i,MAUS_DRAG,.205+double(i%50)/400,.5);
            batch.batch_sequence=i+1;batch.source_event_count=i+1;
            batch.first_source_index=i;batch.duration_ms=i*10;
            require(overlay->batch(identity,batch,&next,true)==MAUS_OK,"bounded tail append");
        }
        require((overlay->pixel(100,200)>>24)>0,"small-step live path is continuous");
        require(overlay->receipt().submitted_source_count==350,"capture count is cumulative");
        require(overlay->receipt().status==MAUS_RECEIPT_OFFSCREEN,"animation cannot fake receipt");
        require(overlay->owned_bytes()<400*400*4+100000,"bounded live presentation");
        overlay->close();overlay->close();
        require(overlay->owned_bytes()==0&&!overlay->owns_capture(),"cleanup");
        require(overlay->configure(identity,config)==MAUS_E_CLOSED,"closed rejects configuration");
        capture_cache_checks();
        // Presenter selection-only rebuilds retain identity and the active
        // gesture. A source revision invalidates it even at the same coordinates.
        commands.clear();
        overlay=create_overlay(nullptr,[&](ViewIdentity origin,uint32_t kind,
            const void* bytes,uint32_t count) {
            const auto first=static_cast<const unsigned char*>(bytes);
            commands.push_back({kind,origin,{first,first+count}});return MAUS_OK;
        },false);
        config.flags=MAUS_OVERLAY_VISIBLE|MAUS_OVERLAY_EDITING;
        require(overlay->configure(identity,config)==MAUS_OK,"gesture config");
        state.flags=config.flags;
        require(overlay->set_state(identity,state)==MAUS_OK,"gesture state");
        batch={};batch.edit_revision=1;batch.batch_sequence=1;batch.source_event_count=2;
        batch.duration_ms=10;batch.transaction_event_count=2;
        batch.flags=MAUS_BATCH_FIRST|MAUS_BATCH_LAST|MAUS_BATCH_OVERLAY;
        batch.events={0,2,sizeof(MausVisibleEventV1),0};
        require(overlay->batch(identity,batch,nodes,false)==MAUS_OK,"gesture source");
        require(overlay->pointer_down(300,100)==MAUS_OK,"gesture press");
        std::memcpy(&pick,commands.back().bytes.data(),sizeof(pick));
        result.gesture_id=pick.context.gesture_id;result.geometry_revision=pick.geometry_revision;
        require(overlay->pick_result(identity,result)==MAUS_OK,"gesture picked");
        overlay->pointer_move(340,140);
        batch.batch_sequence=2;batch.flags=MAUS_BATCH_FIRST|MAUS_BATCH_OVERLAY;
        batch.events.count=1;nodes[1].flags=MAUS_EVENT_SELECTED;
        require(overlay->batch(identity,batch,nodes,false)==MAUS_OK,"selection rebuild first");
        require(overlay->pointer_down(100,100)==MAUS_E_BUSY,"rebuild blocks another pick");
        overlay->pointer_move(350,150);
        batch.flags=MAUS_BATCH_LAST|MAUS_BATCH_OVERLAY;batch.chunk_offset=1;
        batch.first_source_index=1;
        require(overlay->batch(identity,batch,nodes+1,false)==MAUS_OK,"selection rebuild last");
        require((overlay->pixel(350,140)>>24)>0,"draft survives selection repaint");
        overlay->pointer_up(350,150);
        int rebuild_edits=0;
        for(const auto& command:commands) if(command.kind==MAUS_COMMAND_EVENT_EDIT) ++rebuild_edits;
        require(rebuild_edits==1,"selection rebuild preserves atomic commit");
        require(overlay->pointer_down(300,100)==MAUS_OK,"stale-source press");
        std::memcpy(&pick,commands.back().bytes.data(),sizeof(pick));
        result.gesture_id=pick.context.gesture_id;
        require(overlay->set_state({1,2,2},state)==MAUS_OK,"source revision replaces view");
        require(overlay->pick_result(identity,result)==MAUS_E_STALE,"source revision cancels pending pick");
        MausResult wrong_thread=MAUS_OK;
        std::thread worker([&]{wrong_thread=overlay->configure(identity,config);});worker.join();
        require(wrong_thread==MAUS_E_THREAD,"wrong thread cannot mutate raster");
        batch={};batch.edit_revision=2;batch.batch_sequence=1;
        batch.flags=MAUS_BATCH_FIRST|MAUS_BATCH_LAST|MAUS_BATCH_OVERLAY;
        batch.events={0,0,sizeof(MausVisibleEventV1),0};
        require(overlay->batch({1,2,2},batch,nullptr,false)==MAUS_OK,"empty replacement");
        require(overlay->pixel(100,100)==0&&!overlay->node_hit(100,100),"empty clears nodes and pixels");
        require(overlay->receipt().status==MAUS_RECEIPT_EMPTY,"empty receipt explicit");
        commands.clear();
        overlay->key_down(VK_TAB,false,true);
        require(commands.size()==1&&commands[0].kind==MAUS_COMMAND_NAVIGATE,
            "overlay Shift Tab routes complete-source navigation");
        MausNavigateV1 navigation{};
        std::memcpy(&navigation,commands[0].bytes.data(),sizeof(navigation));
        require(navigation.direction==-1&&navigation.boundary==MAUS_NAV_LEAVE,
            "overlay Shift Tab preserves focus escape boundary");
        commands.clear();overlay->key_down(VK_RIGHT,true,false);
        require(commands.size()==2&&commands[0].kind==MAUS_COMMAND_GESTURE_BEGIN&&
            commands[1].kind==MAUS_COMMAND_SHIFT,"overlay keyboard nudge is one frozen gesture");
        MausShiftV1 nudge{};std::memcpy(&nudge,commands[1].bytes.data(),sizeof(nudge));
        require(nudge.delta_ms==1&&nudge.snap_ms==0&&nudge.context.gesture_id!=0,
            "overlay Ctrl Right uses fine one millisecond step");
        commands.clear();overlay->key_down(VK_LEFT,false,true);
        std::memcpy(&nudge,commands[1].bytes.data(),sizeof(nudge));
        require(nudge.delta_ms==-100,"overlay Shift Left uses coarse step");
        overlay->close();
        if(hidden_windows) {
            // Real HWND construction/destruction without show, activation,
            // capture, cursor movement or physical input dispatch.
            const auto foreground=GetForegroundWindow();
            POINT cursor{};require(GetCursorPos(&cursor)!=FALSE,"read initial cursor");
            const auto initial_gdi=GetGuiResources(GetCurrentProcess(),GR_GDIOBJECTS);
            for(int i=0;i<20;++i) {
                auto hidden=create_overlay(nullptr,{},true);
                ++native_windows_created;
                const HWND hwnd=hidden->visual_hwnd();
                DWORD pid=0;GetWindowThreadProcessId(hwnd,&pid);
                require(IsWindow(hwnd)&&pid==GetCurrentProcessId(),"hidden HWND belongs to probe");
                require(!IsWindowVisible(hwnd),"creation never shows visual window");
                const auto styles=GetWindowLongPtrW(hwnd,GWL_EXSTYLE);
                require((styles&(WS_EX_LAYERED|WS_EX_TRANSPARENT|WS_EX_NOACTIVATE))==
                    (WS_EX_LAYERED|WS_EX_TRANSPARENT|WS_EX_NOACTIVATE),"visual input transparency styles");
                config.flags=MAUS_OVERLAY_EDITING;
                require(hidden->configure({1,2,2},config)==MAUS_OK,"hidden configure");
                state.flags=config.flags;
                require(hidden->set_state({1,2,2},state)==MAUS_OK,"hidden state");
                require(hidden->batch({1,2,2},batch,nullptr,false)==MAUS_OK,"hidden empty batch");
                require(!IsWindowVisible(hwnd)&&!hidden->hit_hwnd(),"hidden mode creates no edit surface");
                hidden->close();
                require(!IsWindow(hwnd)&&hidden->owned_bytes()==0,"native HWND and raster released");
            }
            require(GetGuiResources(GetCurrentProcess(),GR_GDIOBJECTS)==initial_gdi,
                "repeated hidden lifecycles leak no GDI handles");
            POINT after{};require(GetCursorPos(&after)!=FALSE,"read final cursor");
            require(after.x==cursor.x&&after.y==cursor.y,"probe leaves cursor unchanged");
            require(GetForegroundWindow()==foreground,"probe does not activate a window");
        }
        std::cout<<"{\"passed\":true,\"checks\":"<<checks<<
            ",\"native_windows_created\":"<<native_windows_created<<
            ",\"visible_windows_created\":0,\"input_injected\":false}\n";
        return 0;
    } catch(const std::exception& error) {std::cerr<<error.what()<<'\n';return 1;}
}
