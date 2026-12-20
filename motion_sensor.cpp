// Independent, read-only WGC observer in the controller, never loaded into the target.
// The interface returns timing, health and aggregate content/motion counts only.
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <array>
#include <atomic>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <memory>
#include <thread>
#include "motion_shader.h"

namespace capture = winrt::Windows::Graphics::Capture;
namespace graphics = winrt::Windows::Graphics::DirectX;
using winrt::com_ptr;
using winrt::check_hresult;
using winrt::check_bool;

constexpr int width = 160, height = 90;
using Luma = std::array<uint8_t,width*height>;

// A duplicate or a small blinking cursor is insufficient evidence for a
// high-rate source. Count widespread changes across the inner picture.
extern "C" __declspec(dllexport) int ContentChanged(const uint8_t* a,const uint8_t* b) noexcept {
    if (!a || !b) return 0;
    int cells=0, sum=0;
    for (int y=6;y<height-6;++y)
        for (int i=y*width+8;i<(y+1)*width-8;++i) {
            int d=std::abs(int(a[i])-int(b[i]));
            cells+=d>=3;
            sum+=std::min(d,20);
        }
    constexpr int count=(width-16)*(height-12);
    return cells*50>=count && 4*sum>=count;
}

static double Clock() {
    static const double hz = [] {
        LARGE_INTEGER f{};
        QueryPerformanceFrequency(&f);
        return double(f.QuadPart);
    }();
    LARGE_INTEGER t{};
    QueryPerformanceCounter(&t);
    return double(t.QuadPart)/hz;
}

// Fixed-grid photometric test: accept only low change or motion explained by a
// translation of at most one thumbnail cell. Large changes restore the veto.
// Exclude the outer strip where fixed HUD elements can dominate. The two inputs
// here are supplied by the caller only, useful for deterministic unit tests.
extern "C" __declspec(dllexport) int QuietLuma(const uint8_t* before, const uint8_t* after) noexcept {
    if (!before || !after) return 0;
    constexpr int count=(width-16)*(height-12);
    int sum=0, changed=0;
    for (int y=6; y<height-6; ++y)
        for (int x=8; x<width-8; ++x) {
            const int i=y*width+x;
            const int d=std::abs(int(before[i])-int(after[i]));
            sum+=d;
            changed+=d>18;
        }
    if (sum < 3*count || changed*12 < count) return 1;
    if (sum > 32*count || changed*10 > 6*count) return 0;
    const bool mild=sum<15*count;
    // Low-pass both frames before testing translations. A thin horizontal
    // line crossing a cell boundary can otherwise masquerade as a scene cut.
    Luma a{}, b{};
    auto blur=[](const uint8_t* p,Luma& r) {
        for (int j=width+1;j<width*(height-1)-1;++j)
            r[j]=uint8_t((4*p[j]+2*(p[j-1]+p[j+1]+p[j-width]+p[j+width])+
                           p[j-width-1]+p[j-width+1]+p[j+width-1]+p[j+width+1]+8)/16);
    };
    blur(before,a); blur(after,b);
    before=a.data(); after=b.data();
    sum=0;
    for (int y=6;y<height-6;++y)
        for (int i=y*width+8; i<(y+1)*width-8; ++i)
            sum+=std::abs(int(before[i])-int(after[i]));
    if (mild && sum*2<15*count) return 1;
    // Check both integer and quarter-cell displacements. Avoid expensive flow
    // estimation and never return the actual image or displacement.
    constexpr int offsets[]={0,1,-1,2,-2,3,-3,4,-4};
    for (int dy:offsets)
        for (int dx:offsets) {
            if (!(dx || dy)) continue;
            const int sx=dx<0 ? -1 : 1, sy=dy<0 ? -width : width;
            const int ax=std::abs(dx), ay=std::abs(dy);
            // Larger global changes must be explained much more closely.
            const int limit=(sum<10*count ? 11 : 8)*sum;
            int cost=0;
            for (int y=6; y<height-6 && cost<limit; ++y)
                for (int x=8; x<width-8; ++x) {
                    const int i=y*width+x;
                    const int v0=before[i]*(4-ax)+before[i+sx]*ax;
                    const int v1=before[i+sy]*(4-ax)+before[i+sy+sx]*ax;
                    cost+=std::abs(16*int(after[i])-v0*(4-ay)-v1*ay);
                }
            if (cost < limit) return 1;
        }
    return 0;
}

struct Reader {
    winrt::handle ready{CreateEventW(nullptr,FALSE,FALSE,nullptr)};
    com_ptr<ID3D11Device> device;
    com_ptr<IDXGIDevice2> dxgi;
    com_ptr<ID3D11DeviceContext> context;
    com_ptr<ID3D11Texture2D> tile, staging;
    com_ptr<ID3D11UnorderedAccessView> uav;
    com_ptr<ID3D11SamplerState> sampler;
    com_ptr<ID3D11ComputeShader> shader;
    double pending=0;

    Reader() {
        check_bool(!!ready);
        check_hresult(D3D11CreateDevice(nullptr,D3D_DRIVER_TYPE_HARDWARE,nullptr,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,nullptr,0,D3D11_SDK_VERSION,device.put(),
            nullptr,context.put()));
        dxgi=device.as<IDXGIDevice2>();
        check_hresult(device->CreateComputeShader(g_motion_shader,sizeof(g_motion_shader),
                                                  nullptr,shader.put()));
        D3D11_TEXTURE2D_DESC d{};
        d.Width=width; d.Height=height; d.Format=DXGI_FORMAT_R8_UINT;
        d.MipLevels=d.ArraySize=d.SampleDesc.Count=1;
        d.Usage=D3D11_USAGE_DEFAULT; d.BindFlags=D3D11_BIND_UNORDERED_ACCESS;
        check_hresult(device->CreateTexture2D(&d,nullptr,tile.put()));
        check_hresult(device->CreateUnorderedAccessView(tile.get(),nullptr,uav.put()));
        d.Usage=D3D11_USAGE_STAGING; d.BindFlags=0; d.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
        check_hresult(device->CreateTexture2D(&d,nullptr,staging.put()));
        D3D11_SAMPLER_DESC sd{};
        sd.Filter=D3D11_FILTER_MIN_MAG_LINEAR_MIP_POINT;
        sd.AddressU=sd.AddressV=sd.AddressW=D3D11_TEXTURE_ADDRESS_CLAMP;
        sd.MaxLOD=D3D11_FLOAT32_MAX;
        sd.ComparisonFunc=D3D11_COMPARISON_NEVER;
        check_hresult(device->CreateSamplerState(&sd,sampler.put()));
        auto view=uav.get();
        auto filter=sampler.get();
        context->CSSetShader(shader.get(),nullptr,0);
        context->CSSetSamplers(0,1,&filter);
        context->CSSetUnorderedAccessViews(0,1,&view,nullptr);
    }

    void submit(capture::Direct3D11CaptureFrame const& frame, double stamp) {
        auto surface=frame.Surface().as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>();
        com_ptr<ID3D11Texture2D> tex;
        check_hresult(surface->GetInterface(__uuidof(ID3D11Texture2D),tex.put_void()));
        com_ptr<ID3D11ShaderResourceView> srv;
        check_hresult(device->CreateShaderResourceView(tex.get(),nullptr,srv.put()));
        auto src=srv.get();
        context->CSSetShaderResources(0,1,&src);
        context->Dispatch((width+7)/8,(height+7)/8,1);
        src=nullptr;
        context->CSSetShaderResources(0,1,&src);
        context->CopyResource(staging.get(),tile.get());
        // Flush just this observer's copy. The event wakes this thread, never
        // the generator or controller. Map still uses DO_NOT_WAIT.
        check_hresult(dxgi->EnqueueSetEvent(ready.get()));
        pending=stamp;
    }

    bool read(Luma& out) {
        D3D11_MAPPED_SUBRESOURCE m{};
        HRESULT hr=context->Map(staging.get(),0,D3D11_MAP_READ,D3D11_MAP_FLAG_DO_NOT_WAIT,&m);
        if (hr==DXGI_ERROR_WAS_STILL_DRAWING) return false;
        check_hresult(hr);
        for (int y=0;y<height;++y)
            memcpy(out.data()+y*width,static_cast<uint8_t*>(m.pData)+size_t(y)*m.RowPitch,width);
        context->Unmap(staging.get(),0);
        return true;
    }
};

struct Observer {
    HWND window;
    DWORD owner;
    winrt::handle done{CreateEventW(nullptr,TRUE,FALSE,nullptr)};
    std::atomic<uint64_t> status{0};
    std::atomic<uint64_t> counts{0};
    std::atomic<bool> audit{false};
    std::atomic<HRESULT> error{S_OK};
    std::thread thread;

    bool visible() const {
        DWORD pid=0;
        return window && owner && GetForegroundWindow()==window && !IsIconic(window) &&
            GetWindowThreadProcessId(window,&pid) && pid==owner;
    }

    void observe() {
        if (!visible()) return;
        Reader reader;
        com_ptr<::IInspectable> insp;
        check_hresult(CreateDirect3D11DeviceFromDXGIDevice(
            reader.device.as<IDXGIDevice>().get(),insp.put()));
        const auto item=winrt::get_activation_factory<capture::GraphicsCaptureItem,
                                                       IGraphicsCaptureItemInterop>();
        capture::GraphicsCaptureItem target{nullptr};
        check_hresult(item->CreateForWindow(window,winrt::guid_of<capture::GraphicsCaptureItem>(),
                                           winrt::put_abi(target)));
        const auto size=target.Size();
        if (!visible() || size.Width<width || size.Height<height) return;
        auto pool=capture::Direct3D11CaptureFramePool::CreateFreeThreaded(
            insp.as<graphics::Direct3D11::IDirect3DDevice>(),
            graphics::DirectXPixelFormat::B8G8R8A8UIntNormalized,2,size);
        auto arrived=std::make_shared<winrt::handle>(CreateEventW(nullptr,FALSE,FALSE,nullptr));
        check_bool(!!*arrived);
        auto token=pool.FrameArrived(winrt::auto_revoke,[arrived](auto const&,auto const&) noexcept {
            SetEvent(arrived->get());
        });
        auto session=pool.CreateCaptureSession(target);
        session.IsCursorCaptureEnabled(false);
        session.IsBorderRequired(false);
        // Ask WGC for the same high-rate stream. Subsample downstream instead
        // of requesting a separate 60 Hz clock from the compositor.
        session.MinUpdateInterval(std::chrono::milliseconds(1));
        if (!visible() || WaitForSingleObject(done.get(),0)!=WAIT_TIMEOUT) return;
        session.StartCapture();
        Luma prior{}, prev{}, cur{};
        double last=0, older=0;
        double since=0;
        unsigned seen=0, different=0;
        int quiet=0;
        HANDLE signals[]{done.get(),reader.ready.get(),arrived->get()};
        while (visible()) {
            DWORD result=WaitForMultipleObjects(3,signals,FALSE,45);
            if (result==WAIT_OBJECT_0 || result==WAIT_FAILED || !visible()) break;
            if (reader.pending>0) {
                // The panel independently rejects stale timestamps. A temporary
                // GPU stall must not tear down a second capture session mid-turn.
                if (Clock()-reader.pending>.9) { error.store(HRESULT_FROM_WIN32(ERROR_TIMEOUT)); break; }
                if (!reader.read(cur)) continue;
                double t=reader.pending;
                reader.pending=0;
                bool fresh=last>0 && t-last>.004 && t-last<.073 && std::abs(Clock()-t)<.065;
                if (audit.load() && fresh) {
                    if (since==0) since=last;
                    ++seen;
                    different+=ContentChanged(prev.data(),cur.data());
                    if (t-since>=.48) {
                        auto rate=[span=t-since](unsigned n) {
                            return uint64_t(std::clamp(std::lround(n/span),0L,255L));
                        };
                        counts.store((uint64_t(t*1000)<<16)|(rate(seen)<<8)|rate(different));
                        since=t;
                        seen=different=0;
                    }
                } else {
                    since=0;
                    seen=different=0;
                    counts.store(0);
                }
                bool still=fresh && QuietLuma(prev.data(),cur.data());
                // Also test a longer baseline at high rates. A small adjacent
                // shift can conceal the beginning of a fast pan or reversal.
                if (still && older>0 && t-older<=.036 && t-last<.015)
                    still=QuietLuma(prior.data(),cur.data())!=0;
                quiet=still?std::min(quiet+1,5):0;
                // 0 unknown, 1 confirmed quiet, 2 motion. Never relax on one pair.
                unsigned state=quiet>=5 ? 1u : (fresh && !still ? 2u : 0u);
                status.store((uint64_t(t*1000)<<2)|state);
                prior=prev;
                prev=cur;
                older=last;
                last=t;
            }
            auto frame=pool.TryGetNextFrame();
            if (!frame) continue;
            if (auto newer=pool.TryGetNextFrame()) {
                frame.Close();
                frame=std::move(newer);
            }
            const auto dim=frame.ContentSize();
            if (dim.Width!=size.Width || dim.Height!=size.Height) { error.store(E_BOUNDS); break; }
            const double t=double(frame.SystemRelativeTime().count())*1e-7;
            if (t-last>=(audit.load()?.004:.0095) && std::abs(Clock()-t)<.045)
                reader.submit(frame,t);
            frame.Close();
        }
        status.store(0);
        token.revoke();
        session.Close();
        pool.Close();
    }

    Observer(HWND hwnd,DWORD pid): window(hwnd), owner(pid) {
        check_bool(!!done);
        thread=std::thread([this] {
            try {
                winrt::init_apartment(winrt::apartment_type::multi_threaded);
                try { observe(); }
                catch (...) { error.store(winrt::to_hresult()); }
                winrt::uninit_apartment();
            } catch (...) { error.store(winrt::to_hresult()); }
            status.store(3);
        });
    }
    ~Observer() {
        SetEvent(done.get());
        if (thread.joinable()) thread.join();
    }
};

extern "C" __declspec(dllexport) Observer* StartMotion(HWND window,DWORD owner) noexcept {
    try { return new Observer(window,owner); }
    catch (...) { return nullptr; }
}
extern "C" __declspec(dllexport) uint64_t MotionStatus(Observer* obj) noexcept {
    return obj?obj->status.load():3;
}
extern "C" __declspec(dllexport) uint64_t CheckCadence(Observer* obj,int enabled) noexcept {
    if (!obj) return 0;
    obj->audit.store(enabled!=0);
    if (!enabled) obj->counts.store(0);
    return obj->counts.load();
}
extern "C" __declspec(dllexport) HRESULT MotionError(Observer* obj) noexcept {
    return obj?obj->error.load():E_POINTER;
}
extern "C" __declspec(dllexport) void StopMotion(Observer* obj) noexcept { delete obj; }
