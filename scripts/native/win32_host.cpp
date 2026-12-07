// Native presentation memory hypothesis only. No capture/playback implementation.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <objidl.h>
#include <gdiplus.h>
#include <cstdio>
#include <cstring>
#include <memory>
#include <new>

static thread_local char error_text[256] = {};
static int win_error(const char* operation) {
    sprintf_s(error_text, "%s: Win32 error %lu", operation, GetLastError());
    return 0;
}
static int gd_error(const char* operation, Gdiplus::Status status) {
    sprintf_s(error_text, "%s: GDI+ status %d", operation, status);
    return 0;
}

struct Host {
    DWORD thread = GetCurrentThreadId();
    HINSTANCE module = GetModuleHandleW(nullptr);
    HWND window = nullptr, overlay = nullptr, timeline = nullptr, status = nullptr;
    ATOM main_class = 0, overlay_class = 0, timeline_class = 0;
    wchar_t main_name[80] = {}, overlay_name[80] = {}, timeline_name[80] = {};
    HFONT font = nullptr;
    HDC dc = nullptr;
    HBITMAP dib = nullptr;
    HGDIOBJ prior_bitmap = nullptr;
    BYTE* pixels = nullptr;
    ULONG_PTR token = 0;
    int x = 0, y = 0, width = 0, height = 0;
    unsigned long long count = 0, duration = 0;
    std::unique_ptr<Gdiplus::Bitmap> image;
    std::unique_ptr<Gdiplus::Graphics> graphics;

    static LRESULT CALLBACK host_proc(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
        if (msg == WM_CLOSE) { ShowWindow(hwnd, SW_HIDE); return 0; }
        return DefWindowProcW(hwnd, msg, w, l);
    }
    static LRESULT CALLBACK overlay_proc(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
        if (msg == WM_NCHITTEST) return HTTRANSPARENT;
        if (msg == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
        if (msg == WM_ERASEBKGND) return 1;
        return DefWindowProcW(hwnd, msg, w, l);
    }
    static LRESULT CALLBACK timeline_proc(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
        if (msg == WM_PAINT) {
            PAINTSTRUCT ps;
            HDC target = BeginPaint(hwnd, &ps);
            RECT rect; GetClientRect(hwnd, &rect);
            FillRect(target, &rect, GetSysColorBrush(COLOR_WINDOW));
            SetBkMode(target, TRANSPARENT);
            SetTextColor(target, RGB(26, 26, 46));
            HGDIOBJ old_font = SelectObject(target, GetStockObject(DEFAULT_GUI_FONT));
            HPEN lines = CreatePen(PS_SOLID, 1, RGB(170, 170, 185));
            HGDIOBJ old_pen = SelectObject(target, lines);
            const wchar_t* names[] = {L"Left", L"Right", L"Middle"};
            for (int track = 0; track < 3; ++track) {
                TextOutW(target, 8, track*60+22, names[track],
                    static_cast<int>(wcslen(names[track])));
                MoveToEx(target, 70, track*60+59, nullptr);
                LineTo(target, rect.right, track*60+59);
                for (int i = 0; i < 10; ++i) {
                    int px = 90+i*80;
                    MoveToEx(target, px, track*60+4, nullptr);
                    LineTo(target, px, track*60+56);
                }
            }
            // Reference nodes only: no fabricated session projection.
            HBRUSH nodes = CreateSolidBrush(RGB(255, 107, 107));
            HGDIOBJ old_brush = SelectObject(target, nodes);
            Ellipse(target, 120, 23, 134, 37);
            Ellipse(target, 280, 83, 294, 97);
            Ellipse(target, 440, 143, 454, 157);
            SelectObject(target, old_brush); DeleteObject(nodes);
            SelectObject(target, old_pen); DeleteObject(lines);
            SelectObject(target, old_font);
            EndPaint(hwnd, &ps); return 0;
        }
        return DefWindowProcW(hwnd, msg, w, l);
    }
    ATOM register_class(const wchar_t* name, WNDPROC proc) {
        WNDCLASSEXW wc = {sizeof(wc)};
        wc.lpfnWndProc = proc; wc.hInstance = module;
        wc.lpszClassName = name; wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        wc.hbrBackground = GetSysColorBrush(COLOR_BTNFACE);
        return RegisterClassExW(&wc);
    }
    HWND control(const wchar_t* kind, const wchar_t* text, DWORD style,
        int px, int py, int w, int h, int id) {
        HWND child = CreateWindowExW(0, kind, text, WS_CHILD | WS_VISIBLE | style,
            px, py, w, h, window, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), module, nullptr);
        if (child) SendMessageW(child, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        return child;
    }
    int create(const wchar_t* nonce, int ox, int oy, int w, int h) {
        x = ox; y = oy; width = w; height = h;
        swprintf_s(main_name, L"MausHost_%p", this);
        swprintf_s(overlay_name, L"MausHostOverlay_%p", this);
        swprintf_s(timeline_name, L"MausHostTimeline_%p", this);
        main_class = register_class(main_name, host_proc);
        overlay_class = register_class(overlay_name, overlay_proc);
        timeline_class = register_class(timeline_name, timeline_proc);
        if (!main_class || !overlay_class || !timeline_class) return win_error("RegisterClassExW");
        font = CreateFontW(-14, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
            DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
            CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
        if (!font) return win_error("CreateFontW");
        window = CreateWindowExW(WS_EX_APPWINDOW, main_name, nonce,
            WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN,
            x+120, y+120, 1020, 560, nullptr, nullptr, module, nullptr);
        if (!window) return win_error("CreateWindowExW host");
        if (!control(L"STATIC", L"Native host memory POC - controls are not a working recording UI",
            0, 16, 12, 930, 24, 101)) return win_error("title control");
        const wchar_t* buttons[] = {L"Record", L"Pause", L"Stop", L"Play", L"Open", L"Save", L"Undo", L"Redo"};
        for (int i = 0; i < 8; ++i) {
            HWND button = control(L"BUTTON", buttons[i], WS_TABSTOP | BS_PUSHBUTTON,
                16+i*112, 45, 104, 30, 110+i);
            if (!button) return win_error("button");
            EnableWindow(button, FALSE); // POC must not promise unwired operations.
        }
        if (!control(L"STATIC", L"Display", 0, 16, 92, 64, 24, 130)) return win_error("label");
        HWND combo = control(L"COMBOBOX", L"Display", WS_TABSTOP | CBS_DROPDOWNLIST,
            80, 88, 300, 180, 131);
        if (!combo) return win_error("combo");
        SendMessageW(combo, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(L"Primary display (measurement only)"));
        SendMessageW(combo, CB_SETCURSEL, 0, 0);
        if (!control(L"STATIC", L"Description", 0, 400, 92, 80, 24, 132)) return win_error("label");
        if (!control(L"EDIT", L"Synthetic memory fixture; no native capture",
            WS_TABSTOP | WS_BORDER | ES_AUTOHSCROLL, 488, 88, 460, 26, 133)) return win_error("edit");
        if (!control(L"STATIC", L"Reference timeline - three 60px tracks; no editing gestures",
            0, 16, 138, 900, 24, 134)) return win_error("timeline label");
        timeline = control(timeline_name, L"Reference timeline", 0, 16, 166, 932, 180, 135);
        if (!timeline) return win_error("timeline");
        status = control(L"STATIC", L"Real controller idle; 0 recorded events",
            0, 16, 372, 932, 60, 136);
        if (!status) return win_error("status");
        return 1;
    }
    int make_overlay(const wchar_t* nonce) {
        Gdiplus::GdiplusStartupInput startup;
        auto result = Gdiplus::GdiplusStartup(&token, &startup, nullptr);
        if (result != Gdiplus::Ok) return gd_error("GdiplusStartup", result);
        overlay = CreateWindowExW(WS_EX_LAYERED | WS_EX_TRANSPARENT |
            WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
            overlay_name, nonce, WS_POPUP, x, y, width, height,
            nullptr, nullptr, module, nullptr);
        if (!overlay) return win_error("CreateWindowExW overlay");
        dc = CreateCompatibleDC(nullptr);
        if (!dc) return win_error("CreateCompatibleDC");
        BITMAPINFO info = {};
        info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        info.bmiHeader.biWidth = width; info.bmiHeader.biHeight = -height;
        info.bmiHeader.biPlanes = 1; info.bmiHeader.biBitCount = 32;
        info.bmiHeader.biCompression = BI_RGB;
        dib = CreateDIBSection(dc, &info, DIB_RGB_COLORS,
            reinterpret_cast<void**>(&pixels), nullptr, 0);
        if (!dib) return win_error("CreateDIBSection");
        prior_bitmap = SelectObject(dc, dib);
        image.reset(new Gdiplus::Bitmap(width, height, width*4,
            PixelFormat32bppPARGB, pixels));
        if (!image) return win_error("Bitmap allocation");
        if (image->GetLastStatus() != Gdiplus::Ok) return gd_error("Bitmap", image->GetLastStatus());
        graphics.reset(new Gdiplus::Graphics(image.get()));
        if (!graphics) return win_error("Graphics allocation");
        if (graphics->GetLastStatus() != Gdiplus::Ok) return gd_error("Graphics", graphics->GetLastStatus());
        return 1;
    }
    int draw(BYTE fade) {
        using namespace Gdiplus;
        if (!graphics) return 0;
        graphics->Clear(Color(0, 0, 0, 0));
        graphics->SetSmoothingMode(SmoothingModeAntiAlias);
        graphics->SetCompositingMode(CompositingModeSourceOver);
        Pen grid(Color(46, 140, 158, 178), 1.f);
        for (int px = 0; px < width; px += 32)
            graphics->DrawLine(&grid, px+.5f, 0.f, px+.5f, static_cast<float>(height));
        for (int py = 0; py < height; py += 32)
            graphics->DrawLine(&grid, 0.f, py+.5f, static_cast<float>(width), py+.5f);
        SolidBrush node(Color(fade, 240, 40, 60));
        Pen path(Color(fade, 240, 40, 60), 2.5f);
        graphics->FillEllipse(&node, 243.f, 173.f, 34.5f, 34.5f);
        graphics->DrawLine(&path, 180.25f, 230.25f, 350.75f, 180.25f);
        graphics->DrawEllipse(&path, 358.f, 198.f, 45.f, 45.f);
        SolidBrush half(Color(128, 240, 40, 60)), opaque(Color(255, 40, 220, 80));
        graphics->FillRectangle(&half, 290, 290, 20, 20);
        graphics->FillRectangle(&opaque, 330, 290, 20, 20);
        graphics->Flush(FlushIntentionSync);
        auto result = graphics->GetLastStatus();
        if (result != Ok) return gd_error("Graphics.Flush", result);
        POINT destination = {x, y}, source = {0, 0}; SIZE size = {width, height};
        BLENDFUNCTION blend = {AC_SRC_OVER, 0, 255, AC_SRC_ALPHA};
        if (!UpdateLayeredWindow(overlay, nullptr, &destination, &size, dc,
            &source, 0, &blend, ULW_ALPHA)) return win_error("UpdateLayeredWindow");
        ShowWindow(overlay, SW_SHOWNOACTIVATE);
        return 1;
    }
    int close() {
        if (thread != GetCurrentThreadId()) { strcpy_s(error_text, "Wrong cleanup thread"); return 0; }
        int success = 1;
        if (overlay && !DestroyWindow(overlay)) success = win_error("DestroyWindow overlay");
        overlay = nullptr;
        graphics.reset(); image.reset();
        if (dc && prior_bitmap) SelectObject(dc, prior_bitmap);
        if (dib && !DeleteObject(dib)) success = win_error("DeleteObject DIB");
        dib = nullptr;
        if (dc && !DeleteDC(dc)) success = win_error("DeleteDC");
        dc = nullptr;
        if (token) Gdiplus::GdiplusShutdown(token);
        token = 0;
        if (window && !DestroyWindow(window)) success = win_error("DestroyWindow host");
        window = nullptr;
        if (font && !DeleteObject(font)) success = win_error("DeleteObject font");
        font = nullptr;
        if (main_class && !UnregisterClassW(main_name, module)) success = win_error("Unregister main");
        if (overlay_class && !UnregisterClassW(overlay_name, module)) success = win_error("Unregister overlay");
        if (timeline_class && !UnregisterClassW(timeline_name, module)) success = win_error("Unregister timeline");
        main_class = overlay_class = timeline_class = 0;
        return success;
    }
    ~Host() { close(); }
};

extern "C" {
__declspec(dllexport) const char* nh_error() { return error_text; }
__declspec(dllexport) Host* nh_create(const wchar_t* nonce, int x, int y, int w, int h) {
    if (!nonce || w <= 0 || h <= 0) return nullptr;
    Host* host = new(std::nothrow) Host();
    if (!host) return nullptr;
    if (!host->create(nonce, x, y, w, h)) { delete host; return nullptr; }
    return host;
}
__declspec(dllexport) HWND nh_window(Host* host, int overlay) { return overlay ? host->overlay : host->window; }
__declspec(dllexport) void nh_show(Host* host) { ShowWindow(host->window, SW_SHOWNOACTIVATE); UpdateWindow(host->window); }
__declspec(dllexport) int nh_overlay(Host* host, const wchar_t* nonce) { return host->make_overlay(nonce); }
__declspec(dllexport) int nh_draw(Host* host, BYTE fade) { return host->draw(fade); }
__declspec(dllexport) void nh_status(Host* host, unsigned long long count, unsigned long long duration) {
    host->count = count; host->duration = duration;
    wchar_t text[180]; swprintf_s(text,
        L"Real shared session: %llu synthetic fixture events, %llu ms. Native input NOT captured.", count, duration);
    SetWindowTextW(host->status, text);
}
__declspec(dllexport) unsigned long nh_pixel(Host* host, int x, int y) {
    if (!host->pixels || x < 0 || y < 0 || x >= host->width || y >= host->height) return 0;
    unsigned long pixel; memcpy(&pixel, host->pixels + (y*host->width+x)*4, 4); return pixel;
}
__declspec(dllexport) int nh_destroy(Host* host) {
    if (!host) return 1;
    int result = host->close(); delete host; return result;
}
}
