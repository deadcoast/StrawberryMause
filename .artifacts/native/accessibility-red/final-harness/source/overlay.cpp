#define NOMINMAX
#include "overlay.h"
#include "accessibility.h"
#include <gdiplus.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <utility>
#include <vector>

namespace maus::nativewin {
namespace {
using namespace Gdiplus;
constexpr UINT_PTR ripple_timer = 0x4d01;
constexpr wchar_t visual_class[] = L"MausNativeOverlayVisualV1";
constexpr wchar_t hit_class[] = L"MausNativeOverlayHitV1";
constexpr uint32_t overlay_flags = MAUS_OVERLAY_VISIBLE | MAUS_OVERLAY_EDITING |
    MAUS_GRID_VISIBLE | MAUS_HIGH_CONTRAST | MAUS_PREVIEW_ONLY | MAUS_VIEW_REBUILDING;

double even_round(double value) {
    const double low = std::floor(value), fraction = value - low;
    return low + (fraction > .5 || (fraction == .5 && std::fmod(low, 2.) != 0.));
}
bool valid_event(const MausVisibleEventV1& e) {
    return std::isfinite(e.normalized_x) && std::isfinite(e.normalized_y) &&
        e.normalized_x >= 0 && e.normalized_x <= 1 &&
        e.normalized_y >= 0 && e.normalized_y <= 1 &&
        e.action >= MAUS_CLICK && e.action <= MAUS_MOVE &&
        e.button >= MAUS_LEFT && e.button <= MAUS_MIDDLE &&
        !(e.modifiers & ~uint32_t(15)) && !(e.flags & ~uint32_t(3));
}
struct Point { double x = 0, y = 0; };
struct Ripple { MausVisibleEventV1 event{}; uint64_t started = 0; };
template<class T,size_t N> struct Bounded {
    std::array<T,N> values{};
    size_t count=0;
    void clear() noexcept {count=0;}
    size_t size() const noexcept {return count;}
    bool empty() const noexcept {return count==0;}
    const T* begin() const noexcept {return values.data();}
    const T* end() const noexcept {return values.data()+count;}
    const T& front() const noexcept {return values[0];}
    const T& operator[](size_t i) const noexcept {return values[i];}
    void pop_front() {if(count) {std::move(values.begin()+1,values.begin()+count,values.begin());--count;}}
    void push_back(const T& value) {if(count==N) pop_front();values[count++]=value;}
};
struct Tail {
    Bounded<MausVisibleEventV1,256> points;
    MausVisibleEventV1 last{};
    bool has_last = false, held = false;
};

class NativeOverlay final : public Overlay {
    DWORD thread_ = GetCurrentThreadId();
    HWND owner_ = nullptr, visual_ = nullptr, hit_ = nullptr;
    CommandSink sink_;
    FailureSink failure_;
    std::function<uint64_t()> clock_;
    bool windows_, closed_ = false, live_ = false, transaction_ = false;
    bool configured_ = false, editable_ = false, failed_ = false, ready_ = false;
    ULONG_PTR gdiplus_ = 0;
    HDC dc_ = nullptr;
    HBITMAP dib_ = nullptr;
    HGDIOBJ old_bitmap_ = nullptr;
    uint32_t* pixels_ = nullptr;
    HRGN nodes_ = nullptr;
    std::unique_ptr<Bitmap> bitmap_;
    MausOverlayV1 config_{};
    uint32_t configured_flags_ = 0;
    ViewIdentity identity_{};
    MausSurfaceReceiptV1 receipt_{};
    std::array<Tail, 3> tails_{};
    std::array<MausVisibleEventV1, 3> previous_{};
    std::array<bool, 3> has_previous_{};
    Bounded<Ripple,16> ripples_;
    RECT preview_rect_{};
    std::vector<uint32_t> preview_pixels_;
    bool releasing_capture_=false;
    uint64_t live_raster_passes_ = 0;
    uint64_t geometry_ = 1, sequence_ = 0, consumed_ = 0, total_ = 0;
    uint64_t source_count_ = 0, duration_ = 0, last_index_ = 0, last_time_ = 0;
    uint64_t capture_watermark_ = 0;
    bool has_index_ = false, tx_capture_ = false, tx_append_ = false;
    uint32_t tx_targets_ = 0;
    RECT damage_{};
    RECT last_raster_damage_{};
    uint64_t next_gesture_ = 1, gesture_ = 0;
    ViewIdentity gesture_identity_{};
    Point pressed_{}, current_{};
    bool pending_ = false, dragging_ = false, pressed_button_ = false;
    MausVisibleEventV1 picked_{};
    MausStateV1 state_{};
    std::unique_ptr<AccessibilitySurface> visual_accessibility_, hit_accessibility_;
    std::vector<AccessibilityItem> accessible_items_;
    uint64_t accessible_focus_ = UINT64_MAX;
    uint64_t accessibility_tick_ = 0;
    bool accessibility_focus_pending_ = false;
    void accessible_event(const MausVisibleEventV1& event) {
        if (!windows_ || !(config_.flags&MAUS_OVERLAY_EDITING)) return;
        if (accessible_items_.size() == 4096 &&
            event.event_index != accessible_focus_ &&
            !(event.flags&(MAUS_EVENT_SELECTED|MAUS_EVENT_FOCUSED))) return;
        const auto p=point(event);
        const auto radius=std::max(12.,config_.node_size_dip/2+6)*scale();
        AccessibilityItem item;item.event=event;
        item.bounds={config_.origin_x+static_cast<LONG>(std::floor(p.x-radius)),
            config_.origin_y+static_cast<LONG>(std::floor(p.y-radius)),
            config_.origin_x+static_cast<LONG>(std::ceil(p.x+radius+1)),
            config_.origin_y+static_cast<LONG>(std::ceil(p.y+radius+1))};
        const wchar_t* buttons[]={L"Left",L"Right",L"Middle"};
        const wchar_t* actions[]={L"click",L"drag",L"release",L"move"};
        item.name=std::wstring(buttons[event.button-1])+L" "+actions[event.action-1]+
            L", event "+std::to_wstring(event.event_index)+L", "+
            std::to_wstring(event.time_ms)+L" milliseconds";
        item.help=L"Spatial event node. Invoke opens exact properties; keyboard focus is separate from selection.";
        if(accessible_items_.size()<4096) accessible_items_.push_back(std::move(item));
        else {
            const size_t slot=accessibility_replacement_slot(
                accessible_items_,event,accessible_focus_);
            if(slot!=SIZE_MAX)accessible_items_[slot]=std::move(item);
        }
    }
    void publish_accessibility(bool force=true) {
        if(!windows_)return;
        const uint64_t now=GetTickCount64();
        if(!force&&live_&&now-accessibility_tick_<100)return;
        accessibility_tick_=now;
        auto state=state_;state.event_count=source_count_;
        if(visual_accessibility_) {
            auto readonly=state;readonly.flags|=MAUS_PREVIEW_ONLY;
            visual_accessibility_->update(identity_,readonly,
                L"Mouse event overlay: "+std::to_wstring(source_count_)+L" source events",
                L"Transparent mouse paths and observed click ripples. Enable Edit on overlay to select spatial nodes.",
                {},ready_&&!failed_);
        }
        if(hit_accessibility_)
            hit_accessibility_->update(identity_,state,L"Overlay node editing",
                L"Represented spatial nodes. Tab or arrows traverse the complete source; Enter opens Properties. Escape exits editing.",
                accessible_items_,ready_&&!transaction_&&!failed_,accessible_focus_);
    }
    MausResult check_thread() const noexcept {
        return closed_ ? MAUS_E_CLOSED :
            GetCurrentThreadId() == thread_ ? MAUS_OK : MAUS_E_THREAD;
    }
    bool visible() const { return configured_ && (config_.flags & MAUS_OVERLAY_VISIBLE); }
    bool contrast() const { return (config_.flags & MAUS_HIGH_CONTRAST) != 0; }
    float scale() const { return static_cast<float>(config_.display_scale); }
    Point point(const MausVisibleEventV1& e) const {
        return {std::min(double(config_.physical_width - 1),
                    even_round(e.normalized_x * config_.physical_width)),
                std::min(double(config_.physical_height - 1),
                    even_round(e.normalized_y * config_.physical_height))};
    }
    static PointF gp(Point p) { return PointF(static_cast<REAL>(p.x), static_cast<REAL>(p.y)); }
    RECT full() const { return {0, 0, static_cast<LONG>(config_.physical_width),
        static_cast<LONG>(config_.physical_height)}; }
    void add_damage(RECT& bounds, Point p, double margin) const {
        RECT one{static_cast<LONG>(std::floor(p.x - margin)),
            static_cast<LONG>(std::floor(p.y - margin)),
            static_cast<LONG>(std::ceil(p.x + margin + 1)),
            static_cast<LONG>(std::ceil(p.y + margin + 1))};
        RECT combined{};
        UnionRect(&combined, &bounds, &one);
        bounds = combined;
    }
    void tail_damage(RECT& result, const Tail& tail) const {
        const double margin = (config_.node_size_dip / 2 + 8) * scale();
        for (const auto& e : tail.points) add_damage(result, point(e), margin);
        if (tail.has_last) add_damage(result, point(tail.last), margin);
    }
    RECT ripple_damage() const {
        RECT result{};
        const double margin = (config_.node_size_dip / 2 + 29) * scale();
        for (const auto& ring : ripples_) add_damage(result, point(ring.event), margin);
        return result;
    }
    void error(MausResult result, const wchar_t* text) noexcept {
        failed_ = true;
        receipt_.status = MAUS_RECEIPT_FAILED;
        try { if (failure_) failure_(result, text); } catch (...) {}
    }
    template<class T> MausResult send(uint32_t kind, const T& payload) {
        MausResult result = MAUS_E_CALLBACK;
        try { result = sink_ ? sink_(gesture_ ? gesture_identity_ : identity_, kind,
            &payload, static_cast<uint32_t>(sizeof(payload))) : MAUS_E_CALLBACK; }
        catch (...) { result = MAUS_E_CALLBACK; }
        if (result < 0) error(result, L"Overlay command could not be queued");
        return result;
    }
    MausCommandContextV1 context() const {
        return {(gesture_ ? gesture_identity_ : identity_).edit_revision,
            gesture_, MAUS_SOURCE_OVERLAY, 0};
    }
    void release_raster() noexcept {
        bitmap_.reset();
        if (dc_ && old_bitmap_) SelectObject(dc_, old_bitmap_);
        if (dib_) DeleteObject(dib_);
        if (dc_) DeleteDC(dc_);
        dc_ = nullptr; dib_ = nullptr; old_bitmap_ = nullptr; pixels_ = nullptr;
    }
    void allocate() {
        release_raster();
        BITMAPINFO info{};
        info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        info.bmiHeader.biWidth = static_cast<LONG>(config_.physical_width);
        info.bmiHeader.biHeight = -static_cast<LONG>(config_.physical_height);
        info.bmiHeader.biPlanes = 1; info.bmiHeader.biBitCount = 32;
        info.bmiHeader.biCompression = BI_RGB;
        dc_ = CreateCompatibleDC(nullptr);
        void* bits = nullptr;
        dib_ = CreateDIBSection(dc_, &info, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (!dc_ || !dib_ || !bits) throw std::runtime_error("Overlay DIB allocation failed");
        old_bitmap_ = SelectObject(dc_, dib_);
        if (!old_bitmap_ || old_bitmap_ == HGDI_ERROR)
            throw std::runtime_error("Overlay DIB selection failed");
        pixels_ = static_cast<uint32_t*>(bits);
        bitmap_ = std::make_unique<Bitmap>(static_cast<INT>(config_.physical_width),
            static_cast<INT>(config_.physical_height),
            static_cast<INT>(config_.physical_width * 4), PixelFormat32bppPARGB,
            reinterpret_cast<BYTE*>(pixels_));
        if (bitmap_->GetLastStatus() != Ok) throw std::runtime_error("Overlay bitmap failed");
        std::memset(pixels_, 0, size_t(config_.physical_width) * config_.physical_height * 4);
    }
    void clear_rect(RECT r) {
        RECT clipped{}, whole = full();
        if (!IntersectRect(&clipped, &r, &whole)) return;
        for (LONG y = clipped.top; y < clipped.bottom; ++y)
            std::memset(pixels_ + size_t(y) * config_.physical_width + clipped.left,
                0, size_t(clipped.right - clipped.left) * 4);
    }
    void grid(Graphics& g, RECT dirty) {
        if (!(config_.flags & MAUS_GRID_VISIBLE)) return;
        const double step = 32 * config_.display_scale;
        SolidBrush brush(Color(contrast() ? 150 : 30, 255, 255, 255));
        for (double y = std::max(0.,std::floor((dirty.top-scale()) / step)) * step;
                y < dirty.bottom; y += step)
            for (double x = std::max(0.,std::floor((dirty.left-scale()) / step)) * step;
                    x < dirty.right; x += step)
                g.FillRectangle(&brush, static_cast<REAL>(x), static_cast<REAL>(y),
                    std::max(1.f, scale()), std::max(1.f, scale()));
    }
    void node(Graphics& g, const MausVisibleEventV1& e, Point p) {
        const REAL radius = static_cast<REAL>(config_.node_size_dip / 2) * scale();
        Color ink = contrast() ? Color(255,255,255,255) :
            (e.flags & MAUS_EVENT_SELECTED) || e.action == MAUS_DRAG ? Color(255,78,205,196) :
            e.action == MAUS_MOVE ? Color(255,171,170,193) : Color(255,255,107,107);
        GraphicsPath shape;
        if (e.action == MAUS_DRAG) {
            PointF points[] = {{REAL(p.x),REAL(p.y)-radius}, {REAL(p.x)+radius,REAL(p.y)},
                {REAL(p.x),REAL(p.y)+radius}, {REAL(p.x)-radius,REAL(p.y)}};
            shape.AddPolygon(points, 4);
        } else if (e.action == MAUS_MOVE) {
            shape.AddLine(REAL(p.x)-radius+scale(), REAL(p.y),
                REAL(p.x)+radius-scale(), REAL(p.y));
            shape.StartFigure();
            shape.AddLine(REAL(p.x), REAL(p.y)-radius+scale(),
                REAL(p.x), REAL(p.y)+radius-scale());
        } else shape.AddEllipse(REAL(p.x)-radius, REAL(p.y)-radius, radius*2, radius*2);
        SolidBrush brush(ink);
        if (e.action == MAUS_CLICK || e.action == MAUS_DRAG) g.FillPath(&brush, &shape);
        if (contrast()) { Pen under(Color(255,0,0,0), 5*scale()); g.DrawPath(&under,&shape); }
        Pen pen(ink, 2*scale()); g.DrawPath(&pen,&shape);
        if (e.flags & (MAUS_EVENT_SELECTED | MAUS_EVENT_FOCUSED)) {
            const REAL half = radius + 4*scale();
            if (contrast()) { Pen under(Color(255,0,0,0), 5*scale());
                g.DrawRectangle(&under,REAL(p.x)-half,REAL(p.y)-half,half*2,half*2); }
            Pen selected(Color(255,255,255,255), 2*scale());
            g.DrawRectangle(&selected,REAL(p.x)-half,REAL(p.y)-half,half*2,half*2);
        }
    }
    void segment(Graphics& g, Point a, Point b) {
        const double length = std::hypot(b.x-a.x,b.y-a.y);
        const double inset = (config_.node_size_dip / 2 + 4)*scale();
        if (length <= inset*2) return;
        const Point d{(b.x-a.x)*inset/length,(b.y-a.y)*inset/length};
        a.x+=d.x; a.y+=d.y; b.x-=d.x; b.y-=d.y;
        if (contrast()) { Pen under(Color(255,0,0,0),
            static_cast<REAL>(config_.path_width_dip+3)*scale());
            under.SetDashStyle(DashStyleDash); g.DrawLine(&under,gp(a),gp(b)); }
        Pen pen(contrast() ? Color(255,255,255,255) : Color(255,78,205,196),
            static_cast<REAL>(config_.path_width_dip)*scale());
        pen.SetDashStyle(DashStyleDash); g.DrawLine(&pen,gp(a),gp(b));
    }
    void render_live(RECT requested) {
        RECT r{}, whole = full();
        if (!IntersectRect(&r,&requested,&whole)) return;
        ++live_raster_passes_;
        clear_rect(r);
        Graphics g(bitmap_.get());
        g.SetSmoothingMode(SmoothingModeAntiAlias);
        g.SetClip(Rect(r.left,r.top,r.right-r.left,r.bottom-r.top));
        grid(g,r);
        for (const auto& tail : tails_) {
            if(tail.points.size()>1) {
                const auto saved=g.Save();
                if(tail.has_last && tail.last.action==MAUS_RELEASE) {
                    const auto p=point(tail.last);
                    const REAL radius=REAL(config_.node_size_dip/2+3)*scale();
                    GraphicsPath hole;
                    hole.AddEllipse(REAL(p.x)-radius,REAL(p.y)-radius,radius*2,radius*2);
                    g.SetClip(&hole,CombineModeExclude);
                }
                std::array<PointF,256> path{};
                for(size_t i=0;i<tail.points.size();++i) path[i]=gp(point(tail.points[i]));
                if(contrast()) {Pen under(Color(255,0,0,0),
                    REAL(config_.path_width_dip+3)*scale());under.SetDashStyle(DashStyleDash);
                    g.DrawLines(&under,path.data(),static_cast<INT>(tail.points.size()));}
                Pen pen(contrast()?Color(255,255,255,255):Color(255,78,205,196),
                    REAL(config_.path_width_dip)*scale());pen.SetDashStyle(DashStyleDash);
                g.DrawLines(&pen,path.data(),static_cast<INT>(tail.points.size()));
                g.Restore(saved);
            }
            if (tail.has_last) node(g,tail.last,point(tail.last));
        }
        const auto now = clock_();
        for (const auto& ring : ripples_) {
            const double fraction = std::min(1., double(now-ring.started)/300.);
            const REAL radius = REAL(config_.node_size_dip/2+25*fraction)*scale();
            const auto p = point(ring.event);
            const auto alpha = static_cast<BYTE>(even_round(255*(1-fraction)));
            if (contrast()) { Pen under(Color(alpha,0,0,0),5*scale());
                g.DrawEllipse(&under,REAL(p.x)-radius,REAL(p.y)-radius,radius*2,radius*2); }
            Pen pen(contrast()?Color(alpha,255,255,255):Color(alpha,255,107,107),2*scale());
            g.DrawEllipse(&pen,REAL(p.x)-radius,REAL(p.y)-radius,radius*2,radius*2);
        }
        g.Flush(FlushIntentionSync);
        // A timer can run between protocol chunks. Its local paint must not
        // replace the transaction's accumulated compositor submission region.
        last_raster_damage_ = r;
    }
    void submit(RECT dirty, bool commit) {
        const RECT whole=full();RECT clipped{};
        if (!IntersectRect(&clipped,&dirty,&whole)) {
            if (commit) receipt_.status = MAUS_RECEIPT_EMPTY;
            return;
        }
        dirty=clipped;
        if (!windows_ || !visible()) {
            if (commit) receipt_.status = MAUS_RECEIPT_OFFSCREEN;
            return;
        }
        POINT destination{config_.origin_x,config_.origin_y}, source{};
        SIZE size{static_cast<LONG>(config_.physical_width),
            static_cast<LONG>(config_.physical_height)};
        BLENDFUNCTION blend{AC_SRC_OVER,0,
            static_cast<BYTE>(contrast()?255:even_round(config_.opacity*255)),AC_SRC_ALPHA};
        UPDATELAYEREDWINDOWINFO info{};
        info.cbSize=sizeof(info); info.pptDst=&destination; info.psize=&size;
        info.hdcSrc=dc_; info.pptSrc=&source; info.pblend=&blend;
        info.dwFlags=ULW_ALPHA; info.prcDirty=&dirty;
        if (!UpdateLayeredWindowIndirect(visual_,&info)) {
            error(MAUS_E_NATIVE,L"UpdateLayeredWindowIndirect failed"); return;
        }
        if (commit) {
            LARGE_INTEGER qpc{}; QueryPerformanceCounter(&qpc);
            receipt_.status=MAUS_RECEIPT_PIXELS_SUBMITTED;
            receipt_.submission_qpc=static_cast<uint64_t>(qpc.QuadPart);
            receipt_.damage={dirty.left,dirty.top,dirty.right,dirty.bottom};
            ++receipt_.paint_count;
        }
    }
    void reset_region() {
        if (nodes_) DeleteObject(nodes_);
        nodes_=CreateRectRgn(0,0,0,0);
        if (!nodes_) throw std::runtime_error("Overlay hit region allocation failed");
    }
    void add_hit(const MausVisibleEventV1& e) {
        const Point p=point(e);
        const double radius=std::max(12.,config_.node_size_dip/2+6)*scale();
        HRGN disk=CreateEllipticRgn(static_cast<int>(std::floor(p.x-radius)),
            static_cast<int>(std::floor(p.y-radius)),static_cast<int>(std::ceil(p.x+radius+1)),
            static_cast<int>(std::ceil(p.y+radius+1)));
        if (!disk) throw std::runtime_error("Overlay node region failed");
        const int result=CombineRgn(nodes_,nodes_,disk,RGN_OR); DeleteObject(disk);
        if (result==ERROR) throw std::runtime_error("Overlay node union failed");
        HRGN clip=CreateRectRgn(0,0,static_cast<int>(config_.physical_width),
            static_cast<int>(config_.physical_height));
        if(!clip) throw std::runtime_error("Overlay node clip failed");
        const int clipped=CombineRgn(nodes_,nodes_,clip,RGN_AND);DeleteObject(clip);
        if(clipped==ERROR) throw std::runtime_error("Overlay node clipping failed");
    }
    void destroy_hit() noexcept {
        cancel();
        if(hit_accessibility_){hit_accessibility_->close();hit_accessibility_.reset();}
        accessible_focus_=UINT64_MAX;accessibility_focus_pending_=false;
        if (hit_) { const HWND h=hit_; hit_=nullptr; DestroyWindow(h); }
    }
    void restore_preview() noexcept {
        if(pixels_ && !preview_pixels_.empty()) {
            const auto width=static_cast<size_t>(preview_rect_.right-preview_rect_.left);
            for(LONG y=preview_rect_.top;y<preview_rect_.bottom;++y)
                std::memcpy(pixels_+size_t(y)*config_.physical_width+preview_rect_.left,
                    preview_pixels_.data()+size_t(y-preview_rect_.top)*width,width*4);
        }
        preview_pixels_.clear();
    }
    void preview_drag() {
        const RECT old=preview_rect_;
        restore_preview();
        const Point initial=point(picked_);
        Point target{std::clamp(initial.x+current_.x-pressed_.x,0.,double(config_.physical_width-1)),
            std::clamp(initial.y+current_.y-pressed_.y,0.,double(config_.physical_height-1))};
        RECT bounds{}; add_damage(bounds,target,(config_.node_size_dip/2+7)*scale());
        const RECT whole=full();
        IntersectRect(&preview_rect_,&bounds,&whole);
        const size_t width=static_cast<size_t>(preview_rect_.right-preview_rect_.left);
        preview_pixels_.resize(width*size_t(preview_rect_.bottom-preview_rect_.top));
        for(LONG y=preview_rect_.top;y<preview_rect_.bottom;++y)
            std::memcpy(preview_pixels_.data()+size_t(y-preview_rect_.top)*width,
                pixels_+size_t(y)*config_.physical_width+preview_rect_.left,width*4);
        { Graphics g(bitmap_.get());g.SetSmoothingMode(SmoothingModeAntiAlias);
          auto preview=picked_;preview.flags|=MAUS_EVENT_SELECTED;
          node(g,preview,target);g.Flush(FlushIntentionSync); }
        RECT dirty{};UnionRect(&dirty,&old,&preview_rect_);submit(dirty,false);
    }
    void sync_hit() {
        if (!windows_) return;
        // Same-identity selection redraws must not destroy the HWND that owns
        // an active drag. New picks are blocked until the transaction ends.
        if (transaction_ && gesture_ && !failed_ && editable_ && visible() &&
            !live_ && (config_.flags&MAUS_OVERLAY_EDITING)) return;
        if (!visible() || !editable_ || live_ || transaction_ || failed_ || !ready_ ||
            !(config_.flags&MAUS_OVERLAY_EDITING)) { destroy_hit(); return; }
        RECT bounds{};
        if (!nodes_ || GetRgnBox(nodes_,&bounds)==NULLREGION) { destroy_hit(); return; }
        if (!hit_) {
            hit_=CreateWindowExW(WS_EX_LAYERED|WS_EX_TOOLWINDOW|WS_EX_TOPMOST,
                hit_class,L"StrawberryMaus overlay node editing",WS_POPUP,
                0,0,0,0,owner_,nullptr,GetModuleHandleW(nullptr),this);
            if (!hit_ || !SetLayeredWindowAttributes(hit_,0,1,LWA_ALPHA))
                throw std::runtime_error("Overlay edit window creation failed");
            hit_accessibility_=create_accessibility(owner_,hit_,MAUS_SURFACE_OVERLAY,
                sink_,failure_,[this](uint64_t index){accessible_focus_=index;
                    accessibility_focus_pending_=index!=UINT64_MAX;});
        }
        HRGN region=CreateRectRgn(0,0,0,0);
        if (!region || CombineRgn(region,nodes_,nullptr,RGN_COPY)==ERROR) {
            if(region) DeleteObject(region); throw std::runtime_error("Overlay region copy failed"); }
        OffsetRgn(region,-bounds.left,-bounds.top);
        if(!SetWindowRgn(hit_,region,FALSE)) { DeleteObject(region);
            throw std::runtime_error("Overlay hit region transfer failed"); }
        if(!SetWindowPos(hit_,HWND_TOPMOST,config_.origin_x+bounds.left,
            config_.origin_y+bounds.top,bounds.right-bounds.left,bounds.bottom-bounds.top,
            SWP_NOACTIVATE|SWP_SHOWWINDOW)) throw std::runtime_error("Overlay hit placement failed");
        publish_accessibility();
    }
    static LRESULT CALLBACK procedure(HWND hwnd,UINT message,WPARAM wp,LPARAM lp) noexcept {
        auto self=reinterpret_cast<NativeOverlay*>(GetWindowLongPtrW(hwnd,GWLP_USERDATA));
        if(message==WM_NCCREATE) {
            self=static_cast<NativeOverlay*>(reinterpret_cast<CREATESTRUCTW*>(lp)->lpCreateParams);
            SetWindowLongPtrW(hwnd,GWLP_USERDATA,reinterpret_cast<LONG_PTR>(self));
        }
        if(!self) return DefWindowProcW(hwnd,message,wp,lp);
        try {
            LRESULT accessible=0;
            if(self->accessibility_message(hwnd,message,wp,lp,accessible))return accessible;
            if(message==WM_TIMER && wp==ripple_timer) { self->tick(); return 0; }
            if(message==WM_NCHITTEST && hwnd==self->visual_) return HTTRANSPARENT;
            if(message==WM_ERASEBKGND) return 1;
            if(message==WM_PAINT) {
                PAINTSTRUCT ps{}; HDC dc=BeginPaint(hwnd,&ps);
                if(hwnd!=self->visual_) FillRect(dc,&ps.rcPaint,
                    static_cast<HBRUSH>(GetStockObject(BLACK_BRUSH)));
                EndPaint(hwnd,&ps); return 0;
            }
            if(hwnd==self->hit_) {
                POINT p{static_cast<SHORT>(LOWORD(lp)),static_cast<SHORT>(HIWORD(lp))};
                if(message==WM_LBUTTONDOWN || message==WM_MOUSEMOVE || message==WM_LBUTTONUP) {
                    ClientToScreen(hwnd,&p);
                    const double x=p.x-self->config_.origin_x, y=p.y-self->config_.origin_y;
                    if(message==WM_LBUTTONDOWN) self->pointer_down(x,y);
                    else if(message==WM_MOUSEMOVE) self->pointer_move(x,y);
                    else self->pointer_up(x,y);
                    return 0;
                }
                if(message==WM_KEYDOWN) { self->key_down(static_cast<UINT>(wp),
                    (GetKeyState(VK_CONTROL)&0x8000)!=0,(GetKeyState(VK_SHIFT)&0x8000)!=0); return 0; }
                if((message==WM_CAPTURECHANGED && !self->releasing_capture_) ||
                    message==WM_CANCELMODE) self->cancel();
                if(message==WM_CLOSE) { self->key_down(VK_ESCAPE,false,false); return 0; }
            }
        } catch (...) { self->error(MAUS_E_INTERNAL,L"Overlay native callback failed"); self->cancel(); }
        return DefWindowProcW(hwnd,message,wp,lp);
    }
    void register_class(const wchar_t* name) {
        WNDCLASSEXW cls{}; cls.cbSize=sizeof(cls); cls.lpfnWndProc=procedure;
        cls.hInstance=GetModuleHandleW(nullptr); cls.hCursor=LoadCursorW(nullptr,IDC_ARROW);
        cls.lpszClassName=name;
        if(!RegisterClassExW(&cls) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS)
            throw std::runtime_error("Overlay window class failed");
    }
public:
    NativeOverlay(HWND owner,CommandSink sink,bool windows,FailureSink failure,
        std::function<uint64_t()> clock):owner_(owner),sink_(std::move(sink)),
        failure_(std::move(failure)),clock_(std::move(clock)),windows_(windows) {
        if(!clock_) clock_=[] { return GetTickCount64(); };
        GdiplusStartupInput startup;
        if(GdiplusStartup(&gdiplus_,&startup,nullptr)!=Ok)
            throw std::runtime_error("Overlay GDI+ startup failed");
        receipt_.surface=MAUS_SURFACE_OVERLAY;
        try {
            if(windows_) {
                register_class(visual_class); register_class(hit_class);
                visual_=CreateWindowExW(WS_EX_LAYERED|WS_EX_TRANSPARENT|WS_EX_TOOLWINDOW|
                    WS_EX_TOPMOST|WS_EX_NOACTIVATE,visual_class,L"StrawberryMaus visual overlay",
                    WS_POPUP,0,0,0,0,nullptr,nullptr,GetModuleHandleW(nullptr),this);
                if(!visual_) throw std::runtime_error("Overlay visual creation failed");
                if(owner_)visual_accessibility_=create_accessibility(owner_,visual_,
                    MAUS_SURFACE_OVERLAY,sink_,failure_);
            }
        } catch (...) { close(); throw; }
    }
    ~NativeOverlay() override { close(); }
    MausResult configure(ViewIdentity identity,const MausOverlayV1& value) override {
        if(auto r=check_thread();r<0) return r;
        if(!value.physical_width || !value.physical_height ||
            value.physical_width>16384 || value.physical_height>16384 || value.reserved ||
            !std::isfinite(value.display_scale) || value.display_scale<=0 ||
            value.display_scale>64 ||
            int64_t(value.origin_x)+value.physical_width>INT32_MAX ||
            int64_t(value.origin_y)+value.physical_height>INT32_MAX ||
            !std::isfinite(value.opacity) || value.opacity<.1 || value.opacity>1 ||
            !std::isfinite(value.node_size_dip) || value.node_size_dip<8 || value.node_size_dip>20 ||
            !std::isfinite(value.path_width_dip) || value.path_width_dip<1 || value.path_width_dip>4 ||
            (value.flags&~overlay_flags)) return MAUS_E_ARGUMENT;
        const bool new_size=!configured_ || value.physical_width!=config_.physical_width ||
            value.physical_height!=config_.physical_height;
        const bool changed=new_size || identity!=identity_ ||
            value.origin_x!=config_.origin_x || value.origin_y!=config_.origin_y ||
            value.display_scale!=config_.display_scale;
        const bool style_changed=value.node_size_dip!=config_.node_size_dip ||
            value.path_width_dip!=config_.path_width_dip ||
            ((value.flags^configured_flags_)&(MAUS_HIGH_CONTRAST|MAUS_GRID_VISIBLE));
        const bool visibility_changed=(value.flags^configured_flags_)&MAUS_OVERLAY_VISIBLE;
        const bool opacity_changed=value.opacity!=config_.opacity;
        if(changed) { cancel(); ++geometry_; }
        if((changed||style_changed)&&!live_) {
            cancel(); ready_=false; receipt_.status=MAUS_RECEIPT_REBUILDING;
        }
        if(identity.document_token!=identity_.document_token) {tails_={};ripples_.clear();}
        if(identity!=identity_) { sequence_=0; has_index_=false; transaction_=false;capture_watermark_=0; }
        identity_=identity; config_=value; configured_=true;configured_flags_=value.flags;
        try {
            if(new_size || !pixels_) allocate();
            if(changed || !nodes_) reset_region();
            if(windows_ && (changed||visibility_changed)) {
                if(visible()) { if(!SetWindowPos(visual_,HWND_TOPMOST,value.origin_x,value.origin_y,
                    static_cast<int>(value.physical_width),static_cast<int>(value.physical_height),
                    SWP_NOACTIVATE|SWP_SHOWWINDOW))
                        throw std::runtime_error("Overlay visual placement failed"); }
                else { ShowWindow(visual_,SW_HIDE); KillTimer(visual_,ripple_timer); }
            }
            if(live_ && (changed||style_changed||visibility_changed)) {
                const auto now=clock_();
                while(!ripples_.empty() && now-ripples_.front().started>=300) ripples_.pop_front();
                render_live(full());
                if(visual_ && !ripples_.empty() && visible()) SetTimer(visual_,ripple_timer,16,nullptr);
            }
            if(changed||style_changed||visibility_changed||opacity_changed) submit(full(),false);
            sync_hit();publish_accessibility();
        } catch(...) { error(MAUS_E_NATIVE,L"Overlay configuration failed"); return MAUS_E_NATIVE; }
        return failed_ ? MAUS_E_NATIVE : MAUS_OK;
    }
    MausResult set_state(ViewIdentity identity,const MausStateV1& state) override {
        if(auto r=check_thread();r<0) return r;
        state_=state;
        if(identity.document_token!=identity_.document_token) {tails_={};ripples_.clear();}
        if(identity!=identity_) {cancel();identity_=identity;sequence_=0;transaction_=false;capture_watermark_=0;
            ready_=false;receipt_.status=MAUS_RECEIPT_REBUILDING;has_index_=false;}
        editable_=state.transport==MAUS_IDLE || state.transport==MAUS_ERROR;
        if(!editable_ || state.flags&(MAUS_PREVIEW_ONLY|MAUS_VIEW_REBUILDING)) {
            editable_=false; cancel();
        }
        if(state.transport==MAUS_RECORDING && !live_) {
            live_=true; tails_={}; ripples_.clear();
            std::vector<AccessibilityItem>().swap(accessible_items_);
        }
        config_.flags=(config_.flags&~overlay_flags)|(state.flags&overlay_flags);
        try { sync_hit();publish_accessibility(); } catch(...) {
            error(MAUS_E_NATIVE,L"Overlay state application failed");return MAUS_E_NATIVE;
        }
        return MAUS_OK;
    }
    MausResult validate_batch(ViewIdentity identity,const MausEventBatchV1& batch,
        const MausVisibleEventV1* events,bool capture) const noexcept override {
        if(auto r=check_thread();r<0) return r;
        if(!configured_ || !pixels_ || identity!=identity_ || batch.edit_revision!=identity.edit_revision)
            return MAUS_E_STALE;
        const uint32_t targets=batch.flags&48u;
        const bool first=(batch.flags&MAUS_BATCH_FIRST)!=0,last=(batch.flags&MAUS_BATCH_LAST)!=0;
        const bool append=(batch.flags&MAUS_BATCH_APPEND)!=0;
        if(!(targets&MAUS_BATCH_OVERLAY) || batch.reserved || batch.events.reserved ||
            (batch.flags&~63u) || batch.events.count>MAUS_MAX_EVENT_BATCH ||
            batch.events.stride_bytes!=sizeof(MausVisibleEventV1) || (batch.events.count&&!events))
            return MAUS_E_ARGUMENT;
        if(batch.flags&MAUS_BATCH_ABORT)
            return !batch.events.count && (transaction_||failed_) && batch.batch_sequence==sequence_
                ? MAUS_OK : MAUS_E_ARGUMENT;
        if(first && transaction_) return MAUS_E_BUSY;
        if(failed_) return MAUS_E_BUSY;
        if(first ? batch.batch_sequence!=sequence_+1 || batch.chunk_offset!=0 :
            !transaction_ || batch.batch_sequence!=sequence_ || batch.chunk_offset!=consumed_ ||
            batch.transaction_event_count!=total_ || capture!=tx_capture_ ||
            batch.source_event_count!=source_count_ || batch.duration_ms!=duration_ ||
            append!=tx_append_ || targets!=tx_targets_) return MAUS_E_STALE;
        if(batch.chunk_offset>batch.transaction_event_count ||
            batch.events.count>batch.transaction_event_count-batch.chunk_offset ||
            (last && batch.chunk_offset+batch.events.count!=batch.transaction_event_count))
            return MAUS_E_ARGUMENT;
        const uint64_t cursor=first?capture_watermark_:last_index_+1;
        if(capture&&append && ((batch.events.count && events[0].event_index!=cursor) ||
            (last && (cursor>batch.source_event_count || batch.events.count!=batch.source_event_count-cursor)))) return MAUS_E_ARGUMENT;
        bool has_previous=!first && has_index_;
        uint64_t previous_index=last_index_,previous_time=last_time_;
        for(uint32_t i=0;i<batch.events.count;++i) {
            const auto& e=events[i];
            if(!valid_event(e) || e.event_index>=batch.source_event_count ||
                e.time_ms>batch.duration_ms || (i==0 && e.event_index!=batch.first_source_index) ||
                (has_previous && (e.event_index<=previous_index || e.time_ms<previous_time ||
                    (capture&&append && e.event_index!=previous_index+1)))) return MAUS_E_ARGUMENT;
            has_previous=true;previous_index=e.event_index;previous_time=e.time_ms;
        }
        return MAUS_OK;
    }
    void invalidate_transaction(uint64_t sequence) noexcept override {
        if(check_thread()<0 || (sequence!=sequence_ && sequence!=sequence_+1)) return;
        cancel();sequence_=sequence;transaction_=false;failed_=true;ready_=false;
        receipt_.status=MAUS_RECEIPT_FAILED;receipt_.submission_qpc=0;
        try {destroy_hit();} catch(...) {}
    }
    MausResult batch(ViewIdentity identity,const MausEventBatchV1& batch,
        const MausVisibleEventV1* events,bool capture) override {
        if(auto result=validate_batch(identity,batch,events,capture);result<0) {
            if(result==MAUS_E_ARGUMENT && transaction_ && batch.batch_sequence==sequence_)
                invalidate_transaction(sequence_);
            return result;
        }
        if(auto r=check_thread();r<0) return r;
        if(!configured_ || !pixels_ || identity!=identity_ || batch.edit_revision!=identity.edit_revision)
            return MAUS_E_STALE;
        const uint32_t targets=batch.flags&(MAUS_BATCH_TIMELINE|MAUS_BATCH_OVERLAY);
        const bool first=(batch.flags&MAUS_BATCH_FIRST)!=0,last=(batch.flags&MAUS_BATCH_LAST)!=0;
        const bool append=(batch.flags&MAUS_BATCH_APPEND)!=0;
        const auto invalid=[&](MausResult value) {
            if(transaction_ && batch.batch_sequence==sequence_) {
                failed_=true;receipt_.status=MAUS_RECEIPT_FAILED;ready_=false;
            }
            return value;
        };
        if(!(targets&MAUS_BATCH_OVERLAY) || batch.reserved || batch.events.reserved ||
            (batch.flags&~uint32_t(63)) || batch.events.count>MAUS_MAX_EVENT_BATCH ||
            batch.events.stride_bytes!=sizeof(MausVisibleEventV1) ||
            (batch.events.count&&!events)) return invalid(MAUS_E_ARGUMENT);
        if(batch.flags&MAUS_BATCH_ABORT) {
            if(batch.events.count || (!transaction_&&!failed_) || batch.batch_sequence!=sequence_)
                return MAUS_E_ARGUMENT;
            cancel(); transaction_=false; failed_=false; ready_=false;
            receipt_.status=MAUS_RECEIPT_FAILED;
            return MAUS_OK;
        }
        if(first && transaction_) return MAUS_E_BUSY;
        if(first ? batch.batch_sequence!=sequence_+1 || batch.chunk_offset!=0 :
            !transaction_ || batch.batch_sequence!=sequence_ || batch.chunk_offset!=consumed_ ||
            batch.transaction_event_count!=total_ || capture!=tx_capture_ ||
            append!=tx_append_ || targets!=tx_targets_) return MAUS_E_STALE;
        if(batch.chunk_offset>batch.transaction_event_count ||
            batch.events.count>batch.transaction_event_count-batch.chunk_offset ||
            (last && batch.chunk_offset+batch.events.count!=batch.transaction_event_count))
            return invalid(MAUS_E_ARGUMENT);
        bool has_previous=!first && has_index_;
        uint64_t previous_index=last_index_, previous_time=last_time_;
        for(uint32_t i=0;i<batch.events.count;++i) {
            const auto& e=events[i];
            if(!valid_event(e) || e.event_index>=batch.source_event_count ||
                e.time_ms>batch.duration_ms ||
                (i==0 && e.event_index!=batch.first_source_index) ||
                (has_previous && (e.event_index<=previous_index || e.time_ms<previous_time ||
                    (capture&&append && e.event_index!=previous_index+1))))
                return invalid(MAUS_E_ARGUMENT);
            has_previous=true; previous_index=e.event_index; previous_time=e.time_ms;
        }
        try {
            if(first) {
                transaction_=true; failed_=false; sequence_=batch.batch_sequence;
                consumed_=0; total_=batch.transaction_event_count;
                source_count_=batch.source_event_count; duration_=batch.duration_ms;
                tx_capture_=capture; tx_append_=append; tx_targets_=targets;
                receipt_.status=MAUS_RECEIPT_REBUILDING;
                receipt_.submission_qpc=0;receipt_.damage={};
                ready_=false;
                if(!append)accessible_items_.clear();
                if(capture)std::vector<AccessibilityItem>().swap(accessible_items_);
                restore_preview(); preview_rect_={};
                if(!gesture_ || capture) destroy_hit();
                if(!append || live_!=capture) {
                    if(!capture || !live_) ripples_.clear();
                    live_=capture; tails_={}; has_previous_={};
                    reset_region(); clear_rect(full());
                    Graphics background(bitmap_.get()); grid(background,full());
                    damage_=full();
                } else damage_={};
            }
            if(capture) {
                for(uint32_t i=0;i<batch.events.count;++i) {
                    const auto& e=events[i]; auto& tail=tails_[e.button-1];
                    const double margin=(config_.node_size_dip/2+8)*scale();
                    if(tail.has_last) add_damage(damage_,point(tail.last),margin);
                    add_damage(damage_,point(e),margin);
                    const bool clears=e.action==MAUS_CLICK || (e.action==MAUS_DRAG&&!tail.held);
                    const bool extends=e.action==MAUS_DRAG || (e.action==MAUS_RELEASE&&tail.held);
                    // Removing the first dashed vertex changes the phase of the
                    // entire retained path. Ordinary extensions only add a segment.
                    if(clears || (extends&&tail.points.size()==256)) tail_damage(damage_,tail);
                    else if(extends&&!tail.points.empty())
                        add_damage(damage_,point(tail.points[tail.points.size()-1]),margin);
                    if(e.action==MAUS_CLICK) {
                        tail.points.clear(); tail.points.push_back(e); tail.held=true;
                        // Replacement capture reconstructs history; animation
                        // belongs only to newly appended, observed clicks.
                        if(append) {
                            const double ring_margin=(config_.node_size_dip/2+29)*scale();
                            if(ripples_.size()==16) {
                                add_damage(damage_,point(ripples_.front().event),ring_margin);
                                ripples_.pop_front();
                            }
                            ripples_.push_back({e,clock_()});
                            add_damage(damage_,point(e),ring_margin);
                        }
                    } else if(e.action==MAUS_DRAG) {
                        if(!tail.held) tail.points.clear();
                        if(tail.points.size()==256) tail.points.pop_front();
                        tail.points.push_back(e); tail.held=true;
                    } else if(e.action==MAUS_RELEASE) {
                        if(tail.held) { if(tail.points.size()==256) tail.points.pop_front();
                            tail.points.push_back(e); } tail.held=false;
                    }
                    tail.last=e; tail.has_last=true;
                }
                render_live(damage_);
                if(visual_ && !ripples_.empty() && visible()) SetTimer(visual_,ripple_timer,16,nullptr);
            } else {
                Graphics g(bitmap_.get()); g.SetSmoothingMode(SmoothingModeAntiAlias);
                for(uint32_t i=0;i<batch.events.count;++i) {
                    const auto& e=events[i]; const size_t b=e.button-1;
                    if(has_previous_[b] && ((e.action==MAUS_DRAG &&
                        (previous_[b].action==MAUS_CLICK || previous_[b].action==MAUS_DRAG)) ||
                        (e.action==MAUS_RELEASE && previous_[b].action==MAUS_DRAG)))
                        segment(g,point(previous_[b]),point(e));
                    node(g,e,point(e)); add_hit(e); previous_[b]=e; has_previous_[b]=true;
                    accessible_event(e);
                }
                g.Flush(FlushIntentionSync);
            }
            consumed_+=batch.events.count; source_count_=batch.source_event_count;
            has_index_=has_previous; last_index_=previous_index; last_time_=previous_time;
            if(last) {
                transaction_=false;ready_=true;
                capture_watermark_=batch.source_event_count;
                receipt_.document_token=identity.document_token;
                receipt_.view_revision=identity.view_revision;
                receipt_.batch_sequence=sequence_;
                receipt_.submitted_source_count=capture?source_count_:consumed_;
                // A zero-event replacement still submits the cleared raster:
                // otherwise the compositor would retain the previous session.
                submit(damage_,true);
                if(!total_ && !failed_) receipt_.status=MAUS_RECEIPT_EMPTY;
                sync_hit();
                publish_accessibility(false);
                if(dragging_ && pressed_button_ && !failed_) preview_drag();
            }
        } catch(...) { transaction_=false; error(MAUS_E_NATIVE,L"Overlay batch rendering failed");
            return MAUS_E_NATIVE; }
        return failed_ ? MAUS_E_NATIVE : MAUS_OK;
    }
    MausResult pointer_down(double x,double y) override {
        if(auto r=check_thread();r<0) return r;
        if(!editable_ || live_ || transaction_ || failed_ || !ready_ ||
            !(config_.flags&MAUS_OVERLAY_EDITING) || !std::isfinite(x) || !std::isfinite(y))
            return MAUS_E_BUSY;
        cancel(); gesture_=next_gesture_++; gesture_identity_=identity_;
        pressed_=current_={x,y}; pressed_button_=true; pending_=true;
        if(hit_) { SetFocus(hit_); SetCapture(hit_); }
        MausPickRequestV1 pick{}; pick.context=context(); pick.geometry_revision=geometry_;
        pick.surface=MAUS_SURFACE_OVERLAY; pick.selection_mode=MAUS_SELECT_REPLACE;
        pick.client_x=x; pick.client_y=y;
        pick.tolerance_px=std::max(12.,config_.node_size_dip/2+6)*scale();
        pick.client_content_rect={0,0,static_cast<int32_t>(config_.physical_width),
            static_cast<int32_t>(config_.physical_height)};
        pick.viewport.span_ms=1; pick.flags=MAUS_PICK_BEGIN_GESTURE;
        const auto result=send(MAUS_COMMAND_PICK,pick);
        if(result<0) cancel(); return result;
    }
    MausResult pick_result(ViewIdentity identity,const MausPickResultV1& result) override {
        if(auto r=check_thread();r<0) return r;
        if(!pending_ || identity!=gesture_identity_ || result.gesture_id!=gesture_ ||
            result.geometry_revision!=geometry_ || result.surface!=MAUS_SURFACE_OVERLAY)
            return MAUS_E_STALE;
        pending_=false;
        if((result.flags&~uint32_t(MAUS_PICK_HIT|MAUS_PICK_CANCELLED)) ||
            ((result.flags&MAUS_PICK_HIT) && (!valid_event(result.event) ||
                result.event.event_index>=source_count_))) {cancel();return MAUS_E_ARGUMENT;}
        if(!(result.flags&MAUS_PICK_HIT) || (result.flags&MAUS_PICK_CANCELLED)) {
            cancel();return MAUS_OK;
        }
        picked_=result.event;
        MausSelectionV1 select{}; select.context=context(); select.mode=MAUS_SELECT_REPLACE;
        select.event_index=picked_.event_index;
        auto r=send(MAUS_COMMAND_SELECT,select);
        if(r<0) { cancel(); return r; }
        if(!pressed_button_) { cancel(); return MAUS_OK; }
        dragging_=true;
        return MAUS_OK;
    }
    void pointer_move(double x,double y) override {
        if(check_thread()<0 || !std::isfinite(x) || !std::isfinite(y)) return;
        current_={x,y};
        if(dragging_ && pressed_button_ && !transaction_) preview_drag();
    }
    void pointer_up(double x,double y) override {
        if(check_thread()<0 || !pressed_button_) return;
        pointer_move(x,y); pressed_button_=false;
        if(pending_) {
            if(x!=pressed_.x || y!=pressed_.y) cancel();
            if(hit_ && GetCapture()==hit_) {releasing_capture_=true;ReleaseCapture();
                releasing_capture_=false;}
            return;
        }
        if(dragging_ && (current_.x!=pressed_.x || current_.y!=pressed_.y)) {
            const Point initial=point(picked_);
            MausEventEditV1 edit{}; edit.context=context(); edit.event_index=picked_.event_index;
            edit.changed_fields=MAUS_EDIT_X|MAUS_EDIT_Y;
            edit.normalized_x=std::clamp((initial.x+current_.x-pressed_.x)/config_.physical_width,0.,1.);
            edit.normalized_y=std::clamp((initial.y+current_.y-pressed_.y)/config_.physical_height,0.,1.);
            send(MAUS_COMMAND_EVENT_EDIT,edit);
        }
        cancel();
    }
    void key_down(UINT key,bool ctrl,bool shift) override {
        if(check_thread()<0) return;
        if(key==VK_ESCAPE) {
            if(gesture_) { cancel(); return; }
            MausValueCommandV1 value{}; value.context=context(); value.value.kind=MAUS_VALUE_BOOL;
            value.value.data.u64=0; send(MAUS_COMMAND_OVERLAY_EDITING,value);
            if(owner_) SetFocus(owner_); return;
        }
        const bool navigation=key==VK_TAB || key==VK_LEFT || key==VK_RIGHT;
        if(editable_&&accessibility_focus_pending_&&accessible_focus_!=UINT64_MAX&&
            (navigation||key==VK_RETURN||key==VK_DELETE)) {
            MausSelectionV1 selected{};selected.context=context();
            selected.mode=MAUS_SELECT_REPLACE;selected.event_index=accessible_focus_;
            if(send(MAUS_COMMAND_SELECT,selected)<0)return;
            accessibility_focus_pending_=false;
        }
        if(editable_&&navigation) {
            if((ctrl||shift)&&key!=VK_TAB) {
                MausCommandContextV1 begin=context();begin.gesture_id=next_gesture_++;
                if(send(MAUS_COMMAND_GESTURE_BEGIN,begin)<0)return;
                MausShiftV1 change{};change.context=begin;
                change.delta_ms=(key==VK_LEFT?-1:1)*(shift?100:1);
                send(MAUS_COMMAND_SHIFT,change);
            } else {
                MausNavigateV1 move{};move.context=context();
                move.direction=key==VK_LEFT||(key==VK_TAB&&shift)?-1:1;
                move.boundary=key==VK_TAB?MAUS_NAV_LEAVE:MAUS_NAV_CLAMP;
                send(MAUS_COMMAND_NAVIGATE,move);
            }
            return;
        }
        uint32_t command=0;
        if(ctrl && key=='Z') command=shift?MAUS_COMMAND_REDO:MAUS_COMMAND_UNDO;
        else if(ctrl && key=='Y') command=MAUS_COMMAND_REDO;
        else if(key==VK_DELETE) command=MAUS_COMMAND_DELETE;
        else if(key==VK_RETURN) command=MAUS_COMMAND_PROPERTIES;
        if(command && editable_) { const auto ctx=context(); send(command,ctx); }
    }
    MausResult focus(const MausFocusV1& value) override {
        if(auto r=check_thread();r<0) return r;
        if(value.target==MAUS_FOCUS_NODE && hit_) {
            accessible_focus_=(value.flags&MAUS_FOCUS_HAS_INDEX)?value.event_index:UINT64_MAX;
            accessibility_focus_pending_=false;SetFocus(hit_);publish_accessibility();
        }
        else if(value.target!=MAUS_FOCUS_NODE) cancel();
        return MAUS_OK;
    }
    bool accessibility_message(HWND window,UINT message,WPARAM w,LPARAM l,
        LRESULT& result) override {
        return (visual_accessibility_&&visual_accessibility_->handle_message(window,message,w,l,result))||
            (hit_accessibility_&&hit_accessibility_->handle_message(window,message,w,l,result));
    }
    void cancel() noexcept override {
        const bool active=gesture_!=0;
        const auto ctx=context();
        const RECT restored=preview_rect_;
        restore_preview();preview_rect_={};
        std::vector<uint32_t>().swap(preview_pixels_);
        pending_=dragging_=pressed_button_=false; gesture_=0;
        if(hit_ && GetCapture()==hit_) ReleaseCapture();
        if(!closed_ && !IsRectEmpty(&restored)) {try {submit(restored,false);}catch(...) {}}
        if(active && !closed_) { try {
            if(sink_) sink_(gesture_identity_,MAUS_COMMAND_GESTURE_CANCEL,&ctx,sizeof(ctx));
        } catch(...) {} }
    }
    void tick() override {
        if(check_thread()<0 || !live_ || ripples_.empty()) return;
        const auto dirty=ripple_damage();
        const auto now=clock_();
        while(!ripples_.empty() && now-ripples_.front().started>=300) ripples_.pop_front();
        render_live(dirty); submit(dirty,false);
        if(visual_ && ripples_.empty()) KillTimer(visual_,ripple_timer);
    }
    void close() noexcept override {
        if(closed_ || GetCurrentThreadId()!=thread_) return;
        closed_=true; cancel();
        if(hit_accessibility_){hit_accessibility_->close();hit_accessibility_.reset();}
        if(visual_accessibility_){visual_accessibility_->close();visual_accessibility_.reset();}
        std::vector<AccessibilityItem>().swap(accessible_items_);
        if(hit_) {DestroyWindow(hit_); hit_=nullptr;}
        if(visual_) {KillTimer(visual_,ripple_timer); DestroyWindow(visual_); visual_=nullptr;}
        if(nodes_) {DeleteObject(nodes_); nodes_=nullptr;}
        tails_={}; ripples_.clear();std::vector<uint32_t>().swap(preview_pixels_);
        release_raster();
        if(gdiplus_) {GdiplusShutdown(gdiplus_); gdiplus_=0;}
    }
    MausSurfaceReceiptV1 receipt() const noexcept override {return receipt_;}
    HWND visual_hwnd() const noexcept override {return visual_;}
    HWND hit_hwnd() const noexcept override {return hit_;}
    bool owns_capture() const noexcept override {return hit_ && GetCapture()==hit_;}
    uint64_t live_raster_passes() const noexcept override {return live_raster_passes_;}
    RECT raster_damage() const noexcept override {return last_raster_damage_;}
    uint64_t owned_bytes() const noexcept override {
        const uint64_t raster=pixels_?uint64_t(config_.physical_width)*config_.physical_height*4:0;
        uint64_t accessible=visual_accessibility_?visual_accessibility_->owned_bytes():0;
        if(hit_accessibility_)accessible+=hit_accessibility_->owned_bytes();
        for(const auto& item:accessible_items_)
            accessible+=(item.name.capacity()+item.help.capacity())*sizeof(wchar_t);
        return raster+(closed_?0:sizeof(tails_)+sizeof(ripples_))+
            uint64_t(preview_pixels_.capacity())*4+(nodes_?GetRegionData(nodes_,0,nullptr):0)+
            uint64_t(accessible_items_.capacity())*sizeof(AccessibilityItem)+accessible;
    }
    uint32_t pixel(uint32_t x,uint32_t y) const noexcept override {
        return pixels_ && x<config_.physical_width && y<config_.physical_height ?
            pixels_[size_t(y)*config_.physical_width+x]:0;
    }
    bool node_hit(int32_t x,int32_t y) const noexcept override {
        return nodes_ && PtInRegion(nodes_,x,y)!=FALSE;
    }
};
}
std::unique_ptr<Overlay> create_overlay(HWND owner,CommandSink sink,bool windows,
    FailureSink failure,std::function<uint64_t()> clock) {
    return std::make_unique<NativeOverlay>(owner,std::move(sink),windows,
        std::move(failure),std::move(clock));
}
}
