// Isolated feasibility DLL: no production code, hooks, or injected input.
// Build with scripts/native/build_dcomp.ps1; all calls on the Qt owner thread.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <d2d1_1.h>
#include <dcomp.h>
#include <wrl/client.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <new>

using Microsoft::WRL::ComPtr;
static thread_local char last_error[256] = {};
static HRESULT fail(HRESULT result, const char* operation) {
    sprintf_s(last_error, "%s: HRESULT 0x%08lX", operation, result);
    return result;
}
#define CHECK(call) do { HRESULT value = (call); if (FAILED(value)) \
    return fail(value, #call); } while (0)

struct Overlay {
    HWND window = nullptr;
    HINSTANCE instance = GetModuleHandleW(nullptr);
    ATOM atom = 0;
    DWORD thread = GetCurrentThreadId();
    wchar_t class_name[96] = {};
    wchar_t adapter_name[128] = {};
    UINT width = 0, height = 0;
    D3D_FEATURE_LEVEL level = {};
    ComPtr<ID3D11Device> d3d;
    ComPtr<ID3D11DeviceContext> immediate;
    ComPtr<IDXGISwapChain1> swap;
    ComPtr<ID2D1Factory1> factory;
    ComPtr<ID2D1Device> device;
    ComPtr<ID2D1DeviceContext> paint;
    ComPtr<ID2D1Bitmap1> bitmap;
    ComPtr<ID2D1SolidColorBrush> brush;
    ComPtr<IDCompositionDevice> composition;
    ComPtr<IDCompositionTarget> target;
    ComPtr<IDCompositionVisual> visual;

    static LRESULT CALLBACK procedure(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
        if (msg == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
        if (msg == WM_NCHITTEST) return HTTRANSPARENT;
        if (msg == WM_ERASEBKGND) return 1;
        if (msg == WM_PAINT) {
            PAINTSTRUCT ps;
            BeginPaint(hwnd, &ps);
            EndPaint(hwnd, &ps);
            return 0;
        }
        return DefWindowProcW(hwnd, msg, w, l);
    }

    HRESULT initialize(int x, int y, int w, int h, const wchar_t* nonce) {
        if (w <= 0 || h <= 0 || !nonce) return fail(E_INVALIDARG, "geometry/nonce");
        width = w; height = h;
        swprintf_s(class_name, L"MausDCompPOC_%lu_%p", GetCurrentProcessId(), this);
        WNDCLASSEXW wc = {sizeof(wc)};
        wc.lpfnWndProc = procedure; wc.hInstance = instance;
        wc.lpszClassName = class_name;
        atom = RegisterClassExW(&wc);
        if (!atom) return fail(HRESULT_FROM_WIN32(GetLastError()), "RegisterClassExW");
        window = CreateWindowExW(
            WS_EX_NOREDIRECTIONBITMAP | WS_EX_LAYERED | WS_EX_TRANSPARENT |
            WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
            class_name, nonce, WS_POPUP, x, y, w, h, nullptr, nullptr, instance, nullptr);
        if (!window) return fail(HRESULT_FROM_WIN32(GetLastError()), "CreateWindowExW");
        if (!SetLayeredWindowAttributes(window, 0, 255, LWA_ALPHA))
            return fail(HRESULT_FROM_WIN32(GetLastError()), "SetLayeredWindowAttributes");
        CHECK(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
            &d3d, &level, &immediate));
        ComPtr<IDXGIDevice> dxgi;
        ComPtr<IDXGIAdapter> adapter;
        ComPtr<IDXGIFactory2> dxgi_factory;
        CHECK(d3d.As(&dxgi)); CHECK(dxgi->GetAdapter(&adapter));
        DXGI_ADAPTER_DESC description = {};
        CHECK(adapter->GetDesc(&description));
        wcscpy_s(adapter_name, description.Description);
        CHECK(adapter->GetParent(IID_PPV_ARGS(&dxgi_factory)));
        DXGI_SWAP_CHAIN_DESC1 desc = {};
        desc.Width = width; desc.Height = height;
        desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        desc.SampleDesc.Count = 1;
        desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        desc.BufferCount = 2; desc.Scaling = DXGI_SCALING_STRETCH;
        desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
        desc.AlphaMode = DXGI_ALPHA_MODE_PREMULTIPLIED;
        CHECK(dxgi_factory->CreateSwapChainForComposition(d3d.Get(), &desc, nullptr, &swap));
        D2D1_FACTORY_OPTIONS options = {};
        CHECK(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED,
            __uuidof(ID2D1Factory1), &options, reinterpret_cast<void**>(factory.GetAddressOf())));
        CHECK(factory->CreateDevice(dxgi.Get(), &device));
        CHECK(device->CreateDeviceContext(D2D1_DEVICE_CONTEXT_OPTIONS_NONE, &paint));
        ComPtr<IDXGISurface> surface;
        CHECK(swap->GetBuffer(0, IID_PPV_ARGS(&surface)));
        const auto properties = D2D1::BitmapProperties1(
            D2D1_BITMAP_OPTIONS_TARGET | D2D1_BITMAP_OPTIONS_CANNOT_DRAW,
            D2D1::PixelFormat(desc.Format, D2D1_ALPHA_MODE_PREMULTIPLIED), 96, 96);
        CHECK(paint->CreateBitmapFromDxgiSurface(surface.Get(), &properties, &bitmap));
        paint->SetTarget(bitmap.Get());
        paint->SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
        CHECK(paint->CreateSolidColorBrush(D2D1::ColorF(1.f, 1.f, 1.f, 1.f), &brush));
        CHECK(DCompositionCreateDevice(dxgi.Get(), __uuidof(IDCompositionDevice),
            reinterpret_cast<void**>(composition.GetAddressOf())));
        CHECK(composition->CreateTargetForHwnd(window, TRUE, &target));
        CHECK(composition->CreateVisual(&visual));
        CHECK(visual->SetContent(swap.Get())); CHECK(target->SetRoot(visual.Get()));
        CHECK(composition->Commit());
        ShowWindow(window, SW_SHOWNOACTIVATE);
        return S_OK;
    }

    HRESULT draw(float fade, bool present) {
        if (GetCurrentThreadId() != thread || fade < 0 || fade > 1)
            return fail(E_INVALIDARG, "draw owner thread/fade");
        paint->BeginDraw(); paint->Clear(D2D1::ColorF(0, 0, 0, 0));
        brush->SetColor(D2D1::ColorF(.55f, .62f, .70f, .18f));
        for (UINT x = 0; x < width; x += 32)
            paint->DrawLine(D2D1::Point2F(x + .5f, 0),
                D2D1::Point2F(x + .5f, static_cast<float>(height)), brush.Get());
        for (UINT y = 0; y < height; y += 32)
            paint->DrawLine(D2D1::Point2F(0, y + .5f),
                D2D1::Point2F(static_cast<float>(width), y + .5f), brush.Get());
        brush->SetColor(D2D1::ColorF(.95f, .15f, .23f, fade));
        paint->FillEllipse(D2D1::Ellipse(D2D1::Point2F(260.25f, 190.25f),
            17.25f, 17.25f), brush.Get());
        paint->DrawLine(D2D1::Point2F(180.25f, 230.25f),
            D2D1::Point2F(350.75f, 180.25f), brush.Get(), 2.5f);
        paint->DrawEllipse(D2D1::Ellipse(D2D1::Point2F(380.5f, 220.5f),
            22.5f, 22.5f), brush.Get(), 2.5f);
        // Non-grid diagnostic patches: known transparent, half, opaque samples.
        brush->SetColor(D2D1::ColorF(240.f/255, 40.f/255, 60.f/255, .5f));
        paint->FillRectangle(D2D1::RectF(290, 290, 310, 310), brush.Get());
        brush->SetColor(D2D1::ColorF(40.f/255, 220.f/255, 80.f/255, 1));
        paint->FillRectangle(D2D1::RectF(330, 290, 350, 310), brush.Get());
        CHECK(paint->EndDraw());
        if (present) CHECK(swap->Present(1, 0));
        return S_OK;
    }

    HRESULT sample(UINT x, UINT y, UINT w, UINT h, unsigned char* output) {
        if (GetCurrentThreadId() != thread || !output || !w || !h ||
            x + w > width || y + h > height) return fail(E_INVALIDARG, "sample bounds");
        ComPtr<ID3D11Texture2D> source, staging;
        CHECK(swap->GetBuffer(0, IID_PPV_ARGS(&source)));
        D3D11_TEXTURE2D_DESC desc = {};
        desc.Width = w; desc.Height = h; desc.MipLevels = 1; desc.ArraySize = 1;
        desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM; desc.SampleDesc.Count = 1;
        desc.Usage = D3D11_USAGE_STAGING; desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        CHECK(d3d->CreateTexture2D(&desc, nullptr, &staging));
        D3D11_BOX box = {x, y, 0, x+w, y+h, 1};
        immediate->CopySubresourceRegion(staging.Get(), 0, 0, 0, 0, source.Get(), 0, &box);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        CHECK(immediate->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &mapped));
        for (UINT row = 0; row < h; ++row)
            memcpy(output + row*w*4, static_cast<char*>(mapped.pData) + row*mapped.RowPitch, w*4);
        immediate->Unmap(staging.Get(), 0);
        return S_OK;
    }

    HRESULT close() {
        if (GetCurrentThreadId() != thread) return fail(E_UNEXPECTED, "cleanup thread");
        HRESULT result = S_OK;
        if (window) ShowWindow(window, SW_HIDE);
        if (target) { target->SetRoot(nullptr); if (composition) composition->Commit(); }
        visual.Reset(); target.Reset(); composition.Reset(); brush.Reset();
        if (paint) paint->SetTarget(nullptr);
        bitmap.Reset(); paint.Reset(); device.Reset(); factory.Reset(); swap.Reset();
        if (immediate) { immediate->ClearState(); immediate->Flush(); }
        immediate.Reset(); d3d.Reset();
        if (window && !DestroyWindow(window)) result = HRESULT_FROM_WIN32(GetLastError());
        window = nullptr;
        if (atom && !UnregisterClassW(class_name, instance)) result = HRESULT_FROM_WIN32(GetLastError());
        atom = 0; return result;
    }
    ~Overlay() { close(); }
};

extern "C" {
__declspec(dllexport) const char* dc_error() { return last_error; }
__declspec(dllexport) HRESULT dc_create(int x, int y, int w, int h,
    const wchar_t* nonce, Overlay** result) {
    if (!result) return E_POINTER;
    *result = nullptr;
    Overlay* item = new(std::nothrow) Overlay();
    if (!item) return E_OUTOFMEMORY;
    HRESULT status = item->initialize(x, y, w, h, nonce);
    if (FAILED(status)) { delete item; return status; }
    *result = item; return status;
}
__declspec(dllexport) HWND dc_window(Overlay* item) { return item->window; }
__declspec(dllexport) const wchar_t* dc_adapter(Overlay* item) { return item->adapter_name; }
__declspec(dllexport) HRESULT dc_draw(Overlay* item, float fade, int present) {
    return item->draw(fade, present != 0);
}
__declspec(dllexport) HRESULT dc_sample(Overlay* item, UINT x, UINT y, UINT w,
    UINT h, unsigned char* output) { return item->sample(x, y, w, h, output); }
__declspec(dllexport) HRESULT dc_destroy(Overlay* item) {
    if (!item) return S_OK;
    HRESULT result = item->close();
    if (FAILED(result)) return fail(result, "close");
    delete item; return result;
}
}
