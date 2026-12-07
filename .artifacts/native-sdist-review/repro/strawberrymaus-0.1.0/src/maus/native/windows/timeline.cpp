#include "host_internal.h"
#include <windowsx.h>

namespace maus::nativewin {
namespace {
class NativeTimeline final : public Timeline {
    HWND hwnd_=nullptr,parent_=nullptr;std::wstring class_;ATOM atom_=0;
    CommandSink sink_;FailureSink failure_;GdiSession gd_;
    ViewIdentity id_{};MausStateV1 state_{};MausViewportV1 view_{0,10000,10,1,0};
    MausSurfaceReceiptV1 receipt_{};uint64_t geometry_=1,sequence_=0,consumed_=0,total_=0,source_count_=0;
    uint64_t last_index_=0,last_time_=0;uint32_t targets_=0;bool active_=false,failed_=false,append_=false,has_last_=false;
    int width_=1,height_=204;std::vector<uint8_t> raster_,selected_;
    std::unique_ptr<Gdiplus::Bitmap> bitmap_,selection_bitmap_;
    bool down_=false,pending_=false,drag_=false,moved_=false,marquee_=false;uint64_t gesture_=0,next_gesture_=1;
    double down_x_=0,down_y_=0,current_x_=0,current_y_=0;uint32_t select_mode_=MAUS_SELECT_REPLACE;
    MausVisibleEventV1 picked_{};uint64_t focused_=UINT64_MAX;
    MausCommandContextV1 context() const{return {id_.edit_revision,gesture_,MAUS_SOURCE_TIMELINE,0};}
    template<class T> void emit(uint32_t kind,const T& value){auto result=sink_(id_,kind,&value,sizeof(value));require(result==MAUS_OK,L"Timeline command rejected",result);}
    MausRectV1 content()const{return {64,24,std::max(65,width_),204};}
    bool editable()const{return !active_&&!failed_&&!(state_.flags&(MAUS_PREVIEW_ONLY|MAUS_VIEW_REBUILDING))&&(state_.transport==MAUS_IDLE||state_.transport==MAUS_ERROR);}
    double x(uint64_t time)const{double delta=time>=view_.start_ms?static_cast<double>(time-view_.start_ms):-static_cast<double>(view_.start_ms-time);return 64+delta/static_cast<double>(view_.span_ms)*std::max(1,width_-64);}
    uint64_t time(double px)const{double fraction=std::clamp((px-64)/std::max(1,width_-64),0.0,1.0);uint64_t delta=static_cast<uint64_t>(fraction*static_cast<double>(view_.span_ms));return std::min(state_.duration_ms,view_.start_ms+std::min(delta,UINT64_MAX-view_.start_ms));}
    int64_t shift()const{double value=(current_x_-down_x_)/std::max(1,width_-64)*static_cast<double>(view_.span_ms);require(std::isfinite(value)&&value>static_cast<double>(INT64_MIN)&&value<static_cast<double>(INT64_MAX),L"Drag time exceeds signed range");int64_t delta=static_cast<int64_t>(std::round(value));if(view_.snap_ms){require(view_.snap_ms<=INT64_MAX,L"Snap too large");auto snap=static_cast<int64_t>(view_.snap_ms);delta=(delta/snap)*snap;}return delta;}
    void repaint(){InvalidateRect(hwnd_,nullptr,FALSE);}
    void allocate(){
        bitmap_.reset();selection_bitmap_.reset();size_t bytes=static_cast<size_t>(width_)*height_*4;
        raster_.assign(bytes,0);selected_.assign(bytes,0);
        bitmap_=std::make_unique<Gdiplus::Bitmap>(width_,height_,width_*4,PixelFormat32bppPARGB,raster_.data());
        selection_bitmap_=std::make_unique<Gdiplus::Bitmap>(width_,height_,width_*4,PixelFormat32bppPARGB,selected_.data());
        gd_check(bitmap_->GetLastStatus(),L"Timeline raster");gd_check(selection_bitmap_->GetLastStatus(),L"Timeline selection raster");clear();
    }
    void clear(){
        Gdiplus::Graphics g(bitmap_.get());g.Clear(Gdiplus::Color(255,26,26,46));Gdiplus::Graphics s(selection_bitmap_.get());s.Clear(Gdiplus::Color(0,0,0,0));
        Gdiplus::Pen line(Gdiplus::Color(255,67,67,90),1);Gdiplus::SolidBrush label(Gdiplus::Color(255,226,226,238));
        Gdiplus::Font font(L"Segoe UI",10,Gdiplus::FontStyleRegular,Gdiplus::UnitPixel);
        const wchar_t* names[]={L"Left",L"Right",L"Middle"};
        for(int i=0;i<3;++i){g.DrawLine(&line,0,24+i*60,width_,24+i*60);g.DrawString(names[i],-1,&font,Gdiplus::PointF(6.0f,static_cast<float>(47+i*60)),&label);}
        for(int i=0;i<=10;++i){int px=64+(width_-64)*i/10;g.DrawLine(&line,px,24,px,204);auto stamp=std::to_wstring(view_.start_ms+std::min(view_.span_ms*static_cast<uint64_t>(i)/10,UINT64_MAX-view_.start_ms));g.DrawString(stamp.c_str(),static_cast<int>(stamp.size()),&font,Gdiplus::PointF(static_cast<float>(px+2),3),&label);}
    }
    void draw(const MausVisibleEventV1& event){
        double px=x(event.time_ms);if(px<54||px>width_+10)return;
        Gdiplus::Graphics g((event.flags&MAUS_EVENT_SELECTED)?selection_bitmap_.get():bitmap_.get());g.SetSmoothingMode(Gdiplus::SmoothingModeAntiAlias);
        const Gdiplus::Color palette[]={Gdiplus::Color(255,0,255,255),Gdiplus::Color(255,255,0,255),Gdiplus::Color(255,255,255,0)};
        Gdiplus::Color color=(state_.flags&MAUS_HIGH_CONTRAST)?Gdiplus::Color(255,255,255,255):palette[event.button-1];
        Gdiplus::SolidBrush brush(color);Gdiplus::Pen pen(color,(event.flags&MAUS_EVENT_SELECTED)?3.0f:1.5f);
        float cx=static_cast<float>(px),cy=static_cast<float>(54+(event.button-1)*60),r=static_cast<float>(state_.node_size_dip?state_.node_size_dip/2:5);
        if(event.action==MAUS_MOVE){Gdiplus::PointF points[]={{cx,cy-r},{cx+r,cy},{cx,cy+r},{cx-r,cy}};g.FillPolygon(&brush,points,4);}
        else if(event.action==MAUS_DRAG)g.FillRectangle(&brush,cx-r,cy-r,2*r,2*r);
        else if(event.action==MAUS_RELEASE)g.DrawEllipse(&pen,cx-r,cy-r,2*r,2*r);
        else g.FillEllipse(&brush,cx-r,cy-r,2*r,2*r);
        if(event.flags&MAUS_EVENT_FOCUSED){Gdiplus::Pen focus(Gdiplus::Color(255,255,255,255),1);focus.SetDashStyle(Gdiplus::DashStyleDot);g.DrawRectangle(&focus,cx-r-4,cy-r-4,2*r+8,2*r+8);}
    }
    void paint(){
        PAINTSTRUCT paint{};HDC dc=BeginPaint(hwnd_,&paint);if(!dc)return;
        try{Gdiplus::Graphics graphics(dc);gd_check(graphics.DrawImage(bitmap_.get(),0,0),L"Paint timeline");
            int dx=drag_?static_cast<int>(std::clamp(current_x_-down_x_,-static_cast<double>(width_),static_cast<double>(width_))):0;
            gd_check(graphics.DrawImage(selection_bitmap_.get(),dx,0),L"Paint timeline selection");
            Gdiplus::Pen play(Gdiplus::Color(255,255,110,153),2);float position=static_cast<float>(x(state_.position_ms));graphics.DrawLine(&play,position,24.0f,position,204.0f);
            if(marquee_){Gdiplus::Pen band(Gdiplus::Color(255,255,255,255),1);graphics.DrawRectangle(&band,static_cast<float>(std::min(down_x_,current_x_)),static_cast<float>(std::min(down_y_,current_y_)),static_cast<float>(std::abs(current_x_-down_x_)),static_cast<float>(std::abs(current_y_-down_y_)));}
            if(!active_&&!failed_&&receipt_.batch_sequence){receipt_.status=receipt_.submitted_source_count?MAUS_RECEIPT_PIXELS_SUBMITTED:MAUS_RECEIPT_EMPTY;receipt_.paint_count++;LARGE_INTEGER qpc{};QueryPerformanceCounter(&qpc);receipt_.submission_qpc=static_cast<uint64_t>(qpc.QuadPart);receipt_.damage={paint.rcPaint.left,paint.rcPaint.top,paint.rcPaint.right,paint.rcPaint.bottom};}
        }catch(...){EndPaint(hwnd_,&paint);throw;}EndPaint(hwnd_,&paint);
    }
    void press(double px,double py){
        if(!editable())return;cancel();SetFocus(hwnd_);gesture_=next_gesture_++;down_=true;down_x_=current_x_=px;down_y_=current_y_=py;SetCapture(hwnd_);
        marquee_=(GetKeyState(VK_SHIFT)&0x8000)!=0;if(marquee_)return;
        select_mode_=(GetKeyState(VK_CONTROL)&0x8000)?MAUS_SELECT_TOGGLE:MAUS_SELECT_REPLACE;
        pending_=true;MausPickRequestV1 request{context(),geometry_,MAUS_SURFACE_TIMELINE,select_mode_,px,py,std::max(7.0,state_.node_size_dip/2+3),view_,content(),MAUS_PICK_NO_HIT_SEEK|MAUS_PICK_BEGIN_GESTURE,0};emit(MAUS_COMMAND_PICK,request);
    }
    void move(double px,double py){if(!down_)return;current_x_=px;current_y_=py;if(std::abs(px-down_x_)+std::abs(py-down_y_)>3)moved_=true;if(drag_||marquee_)repaint();}
    void release(double px,double py){
        if(!down_)return;move(px,py);down_=false;if(GetCapture()==hwnd_)ReleaseCapture();
        if(marquee_){uint32_t mask=0;for(uint32_t i=0;i<3;++i){double y=54+i*60;if(y>=std::min(down_y_,py)&&y<=std::max(down_y_,py))mask|=1u<<i;}emit(MAUS_COMMAND_SELECT,MausSelectionV1{context(),MAUS_SELECT_BAND,mask,0,std::min(time(down_x_),time(px)),std::max(time(down_x_),time(px))});marquee_=false;gesture_=0;repaint();return;}
        if(pending_&&moved_){cancel();return;}
        if(drag_){if(moved_)emit(MAUS_COMMAND_SHIFT,MausShiftV1{context(),shift(),view_.snap_ms});else emit(MAUS_COMMAND_GESTURE_CANCEL,context());drag_=false;gesture_=0;repaint();}
    }
    void key(UINT key){
        if(key==VK_ESCAPE){cancel();return;}if(!editable())return;
        bool ctrl=(GetKeyState(VK_CONTROL)&0x8000)!=0,shift_key=(GetKeyState(VK_SHIFT)&0x8000)!=0;
        if(key==VK_TAB||key==VK_LEFT||key==VK_RIGHT){int direction=(key==VK_LEFT||(key==VK_TAB&&shift_key))?-1:1;
            if(key!=VK_TAB&&(ctrl||shift_key)){gesture_=next_gesture_++;emit(MAUS_COMMAND_GESTURE_BEGIN,context());emit(MAUS_COMMAND_SHIFT,MausShiftV1{context(),direction*(shift_key?100:1),0});gesture_=0;}
            else emit(MAUS_COMMAND_NAVIGATE,MausNavigateV1{context(),direction,static_cast<uint32_t>(key==VK_TAB?MAUS_NAV_LEAVE:MAUS_NAV_CLAMP),0,0});return;}
        if(key==VK_RETURN)emit(MAUS_COMMAND_PROPERTIES,context());else if(key==VK_DELETE)emit(MAUS_COMMAND_DELETE,context());
        else if(key==VK_OEM_PLUS||key==VK_ADD||key==VK_OEM_MINUS||key==VK_SUBTRACT){auto next=view_;bool plus=key==VK_OEM_PLUS||key==VK_ADD;next.span_ms=plus?std::max<uint64_t>(1,next.span_ms/2):std::min<uint64_t>(300000,next.span_ms>150000?300000:next.span_ms*2);emit(MAUS_COMMAND_VIEWPORT,MausViewportCommandV1{context(),next});}
    }
    static LRESULT CALLBACK procedure(HWND window,UINT message,WPARAM w,LPARAM l)noexcept{
        auto* self=reinterpret_cast<NativeTimeline*>(GetWindowLongPtrW(window,GWLP_USERDATA));
        if(message==WM_NCCREATE){self=static_cast<NativeTimeline*>(reinterpret_cast<CREATESTRUCTW*>(l)->lpCreateParams);SetWindowLongPtrW(window,GWLP_USERDATA,reinterpret_cast<LONG_PTR>(self));}
        try{if(self){switch(message){case WM_PAINT:if(self->bitmap_){self->paint();return 0;}break;
            case WM_ERASEBKGND:return 1;case WM_GETDLGCODE:return DLGC_WANTARROWS|DLGC_WANTTAB|DLGC_WANTCHARS;
            case WM_LBUTTONDOWN:self->press(GET_X_LPARAM(l),GET_Y_LPARAM(l));return 0;
            case WM_MOUSEMOVE:self->move(GET_X_LPARAM(l),GET_Y_LPARAM(l));return 0;
            case WM_LBUTTONUP:self->release(GET_X_LPARAM(l),GET_Y_LPARAM(l));return 0;
            case WM_CAPTURECHANGED:if(self->down_&&reinterpret_cast<HWND>(l)!=window)self->cancel();return 0;
            case WM_KEYDOWN:self->key(static_cast<UINT>(w));return 0;
            case WM_MOUSEWHEEL:{auto view=self->view_;uint64_t distance=std::max<uint64_t>(1,view.span_ms/10);if(GET_WHEEL_DELTA_WPARAM(w)>0)view.start_ms-=std::min(view.start_ms,distance);else view.start_ms+=std::min(distance,UINT64_MAX-view.start_ms);self->emit(MAUS_COMMAND_VIEWPORT,MausViewportCommandV1{self->context(),view});return 0;}
        }}}catch(const Error& error){if(self){self->failed_=true;self->cancel();self->failure_(error.result,error.message.c_str());}}
        catch(...){if(self)self->failure_(MAUS_E_INTERNAL,L"Timeline window failure");}return DefWindowProcW(window,message,w,l);
    }
public:
    NativeTimeline(HWND parent,CommandSink sink,FailureSink failure):parent_(parent),sink_(std::move(sink)),failure_(std::move(failure)){
        receipt_.surface=MAUS_SURFACE_TIMELINE;class_=L"MausTimeline_"+std::to_wstring(reinterpret_cast<uintptr_t>(this));
        WNDCLASSEXW cls{sizeof(cls)};cls.lpfnWndProc=procedure;cls.hInstance=GetModuleHandleW(nullptr);cls.lpszClassName=class_.c_str();cls.hCursor=LoadCursorW(nullptr,IDC_ARROW);
        atom_=RegisterClassExW(&cls);native_check(atom_!=0,L"Register timeline");
        hwnd_=CreateWindowExW(0,class_.c_str(),L"Three-track event timeline",WS_CHILD|WS_VISIBLE|WS_TABSTOP,0,0,1,204,parent_,nullptr,cls.hInstance,this);
        native_check(hwnd_!=nullptr,L"Create timeline");allocate();
    }
    ~NativeTimeline()override{cancel();if(hwnd_)DestroyWindow(hwnd_);if(atom_)UnregisterClassW(class_.c_str(),GetModuleHandleW(nullptr));}
    HWND window()const noexcept override{return hwnd_;}
    void resize(int px,int py,int width,int height)override{require(width>0&&width<=16384&&height>=204,L"Invalid timeline size");if(width_!=width||height_!=height){cancel();width_=width;height_=height;view_.physical_width=static_cast<uint32_t>(std::max(1,width-64));++geometry_;allocate();receipt_.status=MAUS_RECEIPT_REBUILDING;}MoveWindow(hwnd_,px,py,width,height,TRUE);}
    void state(ViewIdentity id,const MausStateV1& state)override{if(id!=id_){cancel();id_=id;sequence_=0;active_=failed_=false;has_last_=false;receipt_={};receipt_.surface=MAUS_SURFACE_TIMELINE;receipt_.document_token=id.document_token;receipt_.view_revision=id.view_revision;}state_=state;repaint();}
    void viewport(const MausViewportV1& next)override{require(next.span_ms>0&&next.flags==0&&next.start_ms<=UINT64_MAX-next.span_ms,L"Invalid timeline viewport");cancel();view_=next;view_.physical_width=static_cast<uint32_t>(std::max(1,width_-64));++geometry_;clear();receipt_.status=MAUS_RECEIPT_REBUILDING;repaint();}
    void batch(ViewIdentity id,const MausEventBatchV1& batch,const std::vector<MausVisibleEventV1>& events,bool capture)override{
        require(id==id_,L"Stale timeline batch",MAUS_E_STALE);
        if(batch.flags&MAUS_BATCH_ABORT){require((active_||failed_)&&batch.batch_sequence==sequence_&&events.empty(),L"Invalid timeline abort");active_=failed_=false;receipt_.status=MAUS_RECEIPT_REBUILDING;cancel();return;}
        bool first=(batch.flags&MAUS_BATCH_FIRST)!=0,last=(batch.flags&MAUS_BATCH_LAST)!=0,append=(batch.flags&MAUS_BATCH_APPEND)!=0;
        if(first&&active_)throw Error(MAUS_E_BUSY,L"Timeline transaction active");
        try{
            require(!failed_,L"Timeline needs abort",MAUS_E_BUSY);
            require(first?batch.batch_sequence==sequence_+1&&batch.chunk_offset==0:active_&&batch.batch_sequence==sequence_,L"Invalid timeline sequence");
            uint64_t consumed=first?0:consumed_;require(batch.chunk_offset==consumed&&(!last||consumed+events.size()==batch.transaction_event_count),L"Invalid timeline chunk count");
            if(!first)require(batch.transaction_event_count==total_&&batch.source_event_count==source_count_&&append==append_&&(batch.flags&48u)==targets_,L"Changed timeline transaction");
            uint64_t prior=first&&!append?0:last_index_;bool has_prior=first&&!append?false:has_last_;
            for(const auto& event:events){require(!has_prior||event.event_index>prior,L"Unordered timeline indices");if(capture&&has_prior)require(event.event_index==prior+1,L"Capture source gap");prior=event.event_index;has_prior=true;}
            if(first){sequence_=batch.batch_sequence;total_=batch.transaction_event_count;source_count_=batch.source_event_count;consumed_=0;targets_=batch.flags&48u;append_=append;active_=true;receipt_.status=MAUS_RECEIPT_REBUILDING;if(!append){clear();has_last_=false;receipt_.submitted_source_count=0;}}
            for(const auto& event:events){draw(event);last_index_=event.event_index;last_time_=event.time_ms;has_last_=true;}
            consumed_+=events.size();receipt_.submitted_source_count+=events.size();
            if(last){active_=false;receipt_.batch_sequence=sequence_;receipt_.status=IsWindowVisible(hwnd_)?MAUS_RECEIPT_NONE:MAUS_RECEIPT_OFFSCREEN;}
            repaint();
        }catch(...){failed_=true;receipt_.status=MAUS_RECEIPT_FAILED;cancel();throw;}
    }
    void pick(ViewIdentity id,const MausPickResultV1& result)override{
        require(id==id_&&pending_&&result.gesture_id==gesture_&&result.geometry_revision==geometry_,L"Stale timeline pick",MAUS_E_STALE);pending_=false;
        if(result.flags&MAUS_PICK_CANCELLED){cancel();return;}
        if(result.flags&MAUS_PICK_HIT){validate_event(result.event);picked_=result.event;focused_=picked_.event_index;
            emit(MAUS_COMMAND_SELECT,MausSelectionV1{context(),select_mode_,0,picked_.event_index,0,0});
            if(down_&&select_mode_==MAUS_SELECT_REPLACE){drag_=true;emit(MAUS_COMMAND_GESTURE_BEGIN,context());}else gesture_=0;
        }else if(result.flags&MAUS_PICK_SEEK){MausValueV1 value{};value.kind=MAUS_VALUE_U64;value.data.u64=result.seek_time_ms;emit(MAUS_COMMAND_SEEK,MausValueCommandV1{context(),value});gesture_=0;}
    }
    void focus(const MausFocusV1& focus)override{require(focus.target==MAUS_FOCUS_NODE||focus.target==MAUS_FOCUS_TIMELINE,L"Invalid timeline focus");focused_=(focus.flags&MAUS_FOCUS_HAS_INDEX)?focus.event_index:UINT64_MAX;SetFocus(hwnd_);repaint();}
    void cancel()noexcept override{bool emit_cancel=gesture_&&(down_||pending_||drag_);auto ctx=context();down_=pending_=drag_=marquee_=moved_=false;gesture_=0;if(GetCapture()==hwnd_)ReleaseCapture();if(emit_cancel)try{sink_(id_,MAUS_COMMAND_GESTURE_CANCEL,&ctx,sizeof(ctx));}catch(...){}if(hwnd_)InvalidateRect(hwnd_,nullptr,FALSE);}
    MausSurfaceReceiptV1 receipt()const noexcept override{return receipt_;}
    uint64_t owned_bytes()const noexcept override{return raster_.capacity()+selected_.capacity();}
};
}
std::unique_ptr<Timeline> create_timeline(HWND parent,CommandSink sink,FailureSink failure){return std::make_unique<NativeTimeline>(parent,std::move(sink),std::move(failure));}
}


