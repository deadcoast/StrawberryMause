#include "../../src/maus/native/windows/host_internal.h"
#include <iostream>

using namespace maus::nativewin;
namespace {
struct Command { ViewIdentity identity;uint32_t kind;std::vector<uint8_t> bytes; };
int checks=0;
void check(bool value,const char* reason){++checks;if(!value)throw std::runtime_error(reason);}
template<class T>T payload(const Command& command){check(command.bytes.size()==sizeof(T),"payload layout");T result;memcpy(&result,command.bytes.data(),sizeof(T));return result;}
}
int main(){
  try{
    std::vector<Command> commands;
    auto timeline=create_timeline(nullptr,[&](ViewIdentity identity,uint32_t kind,const void* bytes,uint32_t count){auto* first=static_cast<const uint8_t*>(bytes);commands.push_back({identity,kind,{first,first+count}});return MAUS_OK;},[](MausResult,const wchar_t*){throw std::runtime_error("renderer failure");},false);
    check(timeline->window()==nullptr,"offscreen creates no HWND");
    timeline->resize(0,0,1064,204);
    const ViewIdentity identity{3,7,11};constexpr uint64_t base=uint64_t(1)<<55;
    MausStateV1 state{};state.edit_revision=11;state.duration_ms=base+1000;state.event_count=100;state.selection_count=2;state.speed=1;state.overlay_opacity=.5;state.node_size_dip=10;state.path_width_dip=2;
    timeline->state(identity,state);timeline->viewport({base,1000,10,1000,0});
    const std::vector<MausVisibleEventV1> events={{10,base+100,.5,.5,MAUS_CLICK,MAUS_LEFT,0,MAUS_EVENT_SELECTED},{20,base+200,.5,.5,MAUS_RELEASE,MAUS_LEFT,0,MAUS_EVENT_SELECTED}};
    MausEventBatchV1 batch{};batch.edit_revision=11;batch.batch_sequence=1;batch.first_source_index=10;batch.source_event_count=100;batch.duration_ms=base+1000;batch.transaction_event_count=events.size();batch.flags=MAUS_BATCH_FIRST|MAUS_BATCH_LAST|MAUS_BATCH_TIMELINE;batch.events={0,2,sizeof(MausVisibleEventV1),0};
    timeline->batch(identity,batch,events,false);
    check(timeline->receipt().status==MAUS_RECEIPT_OFFSCREEN,"no false native paint receipt");
    check(timeline->pixel(164,54)==0xff00ffff,"exact integer-relative time projection");
    check(timeline->pixel(264,54)!=0xff00ffff,"release remains hollow");
    check(timeline->owned_bytes()>=1064u*204*8 && timeline->owned_bytes()<1064u*204*8+1024,"two bounded viewport rasters plus bounded empty-cache bookkeeping");
    auto request=[&](double x,bool ctrl=false){commands.clear();timeline->pointer_down(x,54,ctrl,false);check(commands.size()==1&&commands[0].kind==MAUS_COMMAND_PICK,"point pick request");auto pick=payload<MausPickRequestV1>(commands[0]);check(pick.viewport.start_ms==base,"exact64bit viewport");check(pick.client_content_rect.left==64&&pick.client_content_rect.top==24&&pick.client_content_rect.bottom==204,"three-track physical content rect");return pick;};
    auto reply=[&](const MausPickRequestV1& pick){MausPickResultV1 result{};result.gesture_id=pick.context.gesture_id;result.geometry_revision=pick.geometry_revision;result.surface=MAUS_SURFACE_TIMELINE;result.flags=MAUS_PICK_HIT;result.event=events[0];return result;};
    auto pick=request(164);timeline->pick(identity,reply(pick));
    check(commands[1].kind==MAUS_COMMAND_SELECT,"select after resolved full-source hit");
    check(payload<MausSelectionV1>(commands[1]).mode==MAUS_SELECT_ADD,"press selected node preserves group");
    check(commands[2].kind==MAUS_COMMAND_GESTURE_BEGIN,"freeze group gesture");
    timeline->pointer_move(180,54);check(timeline->pixel(180,54)==0xff00ffff,"transient selected raster preview");check(timeline->pixel(164,54)!=0xff00ffff,"preview removes old selected position");
    timeline->pointer_up(180,54);check(commands.back().kind==MAUS_COMMAND_SHIFT,"single release commit");auto shift=payload<MausShiftV1>(commands.back());check(shift.delta_ms==20&&shift.snap_ms==10,"nearest relative snap");check(shift.context.gesture_id==pick.context.gesture_id,"same frozen gesture ID");check(events[0].time_ms==base+100,"source event immutable");
    pick=request(164,true);timeline->pointer_up(164,54);timeline->pick(identity,reply(pick));
    check(payload<MausSelectionV1>(commands[1]).mode==MAUS_SELECT_TOGGLE,"Ctrl toggles source selection");check(commands.back().kind==MAUS_COMMAND_GESTURE_CANCEL,"completed click releases gesture snapshot");
    pick=request(164);timeline->pointer_move(200,54);timeline->pointer_up(200,54);bool rejected=false;
    try{timeline->pick(identity,reply(pick));}catch(const Error& error){rejected=error.result==MAUS_E_STALE;}
    check(rejected,"late pick cannot create delayed drag");
    commands.clear();timeline->pointer_down(100,40,false,true);timeline->pointer_move(400,130);timeline->pointer_up(400,130);
    check(commands[0].kind==MAUS_COMMAND_SELECT,"marquee resolves full-source band");auto band=payload<MausSelectionV1>(commands[0]);check(band.mode==MAUS_SELECT_BAND&&band.button_mask==3,"marquee left and right tracks");check(band.start_ms==base+36&&band.end_ms==base+336,"marquee exact relative time");
    commands.clear();timeline->key_down(VK_TAB,false,true);auto nav=payload<MausNavigateV1>(commands.back());check(nav.direction==-1&&nav.boundary==MAUS_NAV_LEAVE,"ShiftTab leaves at boundary");timeline->key_down(VK_RIGHT,false,false);nav=payload<MausNavigateV1>(commands.back());check(nav.direction==1&&nav.boundary==MAUS_NAV_CLAMP,"arrow clamps at boundary");
    timeline->key_down(VK_RIGHT,true,false);shift=payload<MausShiftV1>(commands.back());check(shift.delta_ms==1&&shift.snap_ms==0,"Ctrl arrow precise1ms");timeline->key_down(VK_LEFT,false,true);shift=payload<MausShiftV1>(commands.back());check(shift.delta_ms==-100,"Shift arrow100ms");
    timeline->key_down(VK_ADD,false,false);check(payload<MausViewportCommandV1>(commands.back()).viewport.span_ms==500,"zoom request");
    pick=request(164);timeline->state({3,8,12},state);rejected=false;try{timeline->pick(identity,reply(pick));}catch(const Error& error){rejected=error.result==MAUS_E_STALE;}check(rejected,"revision change cancels pending source pick");
    for(UINT dpi:{96u,144u,192u}){
      timeline->dpi(dpi);timeline->resize(0,0,MulDiv(1064,dpi,96),MulDiv(204,dpi,96));
      state.edit_revision=13;const ViewIdentity scaled{3,9+dpi,13};timeline->state(scaled,state);
      timeline->viewport({base,1000,10,1000,0});batch.edit_revision=13;batch.batch_sequence=1;
      timeline->batch(scaled,batch,events,false);
      int cx=MulDiv(164,dpi,96),cy=MulDiv(54,dpi,96);
      check(timeline->pixel(cx,cy)==0xff00ffff,"DPI rendered node matches physical center");
      commands.clear();timeline->pointer_down(cx,cy,false,false);
      auto scaled_pick=payload<MausPickRequestV1>(commands.back());
      check(scaled_pick.client_content_rect.left==MulDiv(64,dpi,96)&&scaled_pick.client_content_rect.top==MulDiv(24,dpi,96)&&scaled_pick.client_content_rect.bottom==MulDiv(204,dpi,96),"DPI physical content matches raster");
      check(scaled_pick.tolerance_px==8.0*dpi/96,"DPI hit tolerance");
      check(scaled_pick.viewport.physical_width==static_cast<uint32_t>(MulDiv(1000,dpi,96)),"DPI time projection width");
      timeline->cancel();
    }
    timeline.reset();std::cout<<"{\"passed\":true,\"checks\":"<<checks<<",\"native_windows_created\":0,\"input_injected\":false}\n";return 0;
  }catch(const std::exception& error){std::cerr<<error.what()<<"\n";return 1;}
}
