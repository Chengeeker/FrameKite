// Benchmark-only flip-model pattern. Can draw only in this test process's window.
// Its caller supplies a title bitmap, it never reads any window or receives input.
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <mutex>
#include <memory>
#include "grid_ps.h"
#include "grid_vs.h"
using Microsoft::WRL::ComPtr;

static void Check(HRESULT hr) { if (FAILED(hr)) throw hr; }
static double Clock() {
    static const double hz=[] {
        LARGE_INTEGER freq;
        QueryPerformanceFrequency(&freq);
        return double(freq.QuadPart);
    }();
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return double(t.QuadPart)/hz;
}

struct Times { double submit, returned; };
struct Grid {
    HWND hwnd;
    float dpi;
    HANDLE stop=CreateEventW(nullptr,TRUE,FALSE,nullptr);
    HANDLE timer=CreateWaitableTimerExW(nullptr,nullptr,CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,TIMER_ALL_ACCESS);
    std::atomic<int> rate{90};
    std::atomic<bool> duplicate{false};
    std::atomic<double> pan{0.};
    std::atomic<unsigned> count{0};
    Times times[65536]{};
    std::mutex lock;
    BYTE title[1664*64*4]{};
    std::atomic<bool> changed{true};
    Grid(HWND window, float scale): hwnd(window),dpi(scale) {}
    ~Grid() {
        if (timer) CloseHandle(timer);
        if (stop) CloseHandle(stop);
    }
    bool owns() const {
        DWORD pid{};
        RECT rc{};
        return GetWindowThreadProcessId(hwnd,&pid) && pid==GetCurrentProcessId() &&
            GetForegroundWindow()==hwnd && GetClientRect(hwnd,&rc) &&
            rc.right==2560 && rc.bottom==1440;
    }
    bool wait(double deadline) const {
        double dt=deadline-Clock();
        if (dt>.00025) {
            LARGE_INTEGER due;
            due.QuadPart=-LONGLONG((dt-.00018)*1e7);
            if (!SetWaitableTimer(timer,&due,0,nullptr,nullptr,FALSE)) throw E_FAIL;
            HANDLE handles[]={stop,timer};
            if (WaitForMultipleObjects(2,handles,FALSE,1000)!=WAIT_OBJECT_0+1) return false;
        }
        while (Clock()<deadline) YieldProcessor();
        return WaitForSingleObject(stop,0)==WAIT_TIMEOUT;
    }

    void run() {
        if (!owns() || !stop || !timer) throw E_INVALIDARG;
        ComPtr<ID3D11Device> device;
        ComPtr<ID3D11DeviceContext> ctx;
        Check(D3D11CreateDevice(nullptr,D3D_DRIVER_TYPE_HARDWARE,nullptr,
             D3D11_CREATE_DEVICE_BGRA_SUPPORT,nullptr,0,D3D11_SDK_VERSION,&device,nullptr,&ctx));
        ComPtr<IDXGIDevice1> native;
        ComPtr<IDXGIAdapter> adapter;
        ComPtr<IDXGIFactory5> factory;
        Check(device.As(&native));
        Check(native->GetAdapter(&adapter));
        Check(adapter->GetParent(IID_PPV_ARGS(&factory)));
        Check(native->SetMaximumFrameLatency(1));
        BOOL tearing=FALSE;
        Check(factory->CheckFeatureSupport(DXGI_FEATURE_PRESENT_ALLOW_TEARING,&tearing,sizeof(tearing)));
        DXGI_SWAP_CHAIN_DESC1 swap{};
        swap.Width=2560;
        swap.Height=1440;
        swap.Format=DXGI_FORMAT_B8G8R8A8_UNORM;
        swap.SampleDesc.Count=1;
        swap.BufferUsage=DXGI_USAGE_RENDER_TARGET_OUTPUT;
        swap.BufferCount=3;
        swap.SwapEffect=DXGI_SWAP_EFFECT_FLIP_DISCARD;
        swap.Flags=tearing?DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING:0;
        ComPtr<IDXGISwapChain1> chain;
        Check(factory->CreateSwapChainForHwnd(device.Get(),hwnd,&swap,nullptr,nullptr,&chain));
        Check(factory->MakeWindowAssociation(hwnd,DXGI_MWA_NO_ALT_ENTER));
        ComPtr<ID3D11Texture2D> back;
        ComPtr<ID3D11RenderTargetView> target;
        Check(chain->GetBuffer(0,IID_PPV_ARGS(&back)));
        Check(device->CreateRenderTargetView(back.Get(),nullptr,&target));

        ComPtr<ID3D11VertexShader> vs;
        ComPtr<ID3D11PixelShader> ps;
        Check(device->CreateVertexShader(vertexCode,sizeof(vertexCode),nullptr,&vs));
        Check(device->CreatePixelShader(pixelCode,sizeof(pixelCode),nullptr,&ps));
        ComPtr<ID3D11Buffer> phase;
        D3D11_BUFFER_DESC desc{};
        desc.ByteWidth=16;
        desc.BindFlags=D3D11_BIND_CONSTANT_BUFFER;
        Check(device->CreateBuffer(&desc,nullptr,&phase));
        D3D11_TEXTURE2D_DESC lab{};
        lab.Width=1664;
        lab.Height=64;
        lab.ArraySize=lab.MipLevels=lab.SampleDesc.Count=1;
        lab.Format=DXGI_FORMAT_B8G8R8A8_UNORM;
        lab.BindFlags=D3D11_BIND_SHADER_RESOURCE;
        ComPtr<ID3D11Texture2D> label;
        ComPtr<ID3D11ShaderResourceView> srv;
        Check(device->CreateTexture2D(&lab,nullptr,&label));
        Check(device->CreateShaderResourceView(label.Get(),nullptr,&srv));
        D3D11_VIEWPORT vp{0,0,2560,1440,0,1};
        ctx->RSSetViewports(1,&vp);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(vs.Get(),nullptr,0);
        ctx->PSSetShader(ps.Get(),nullptr,0);
        ctx->PSSetConstantBuffers(0,1,phase.GetAddressOf());
        ctx->PSSetShaderResources(0,1,srv.GetAddressOf());
        double next=Clock();
        while (wait(next)) {
            if (!owns()) throw E_ABORT;
            if (changed.exchange(false)) {
                std::lock_guard<std::mutex> guard(lock);
                ctx->UpdateSubresource(label.Get(),0,nullptr,title,1664*4,0);
            }
            const double stamp=Clock(), start=pan.load();
            double extra=0;
            if (start>0) {
                extra=2000.*std::clamp(stamp-start+2.4,0.,.42);
                for (double sec:{3.,9.})
                    extra+=2000.*std::clamp(stamp-start-sec,0.,1.);
            }
            float shifts[]={float(std::fmod(std::floor(stamp*240.+extra),120.)),
                            float(std::fmod(std::floor(stamp*240.),120.)),dpi,0};
            if (duplicate.load()) shifts[0]=shifts[1]=float((count.load()/2*4)%120);
            ctx->UpdateSubresource(phase.Get(),0,nullptr,shifts,0,0);
            ctx->OMSetRenderTargets(1,target.GetAddressOf(),nullptr);
            ctx->Draw(3,0);
            const unsigned i=count.load();
            if (i>=std::size(times)) throw E_BOUNDS;
            times[i].submit=Clock();
            HRESULT hr=chain->Present(0,tearing?DXGI_PRESENT_ALLOW_TEARING:0);
            times[i].returned=Clock();
            if (hr!=S_OK) throw hr;
            count.store(i+1);
            double period=1./rate.load();
            next+=period;
            // Keep irregular intervals, never issue several Presents to make up a stall.
            if (next<times[i].returned) next=times[i].returned+period;
        }
    }
};

#define API extern "C" __declspec(dllexport)
API Grid* NewGrid(HWND hwnd,float dpi) noexcept {
    try {
        auto g=std::make_unique<Grid>(hwnd,dpi);
        return g->owns() && dpi>=.5f && dpi<=5.f ? g.release() : nullptr;
    } catch (...) {return nullptr;}
}
API HRESULT RunGrid(Grid* g) noexcept {
    try { g->run(); return S_OK; }
    catch (HRESULT hr) { return hr; }
    catch (...) { return E_FAIL; }
}
API void SetGrid(Grid* g,int hz,double pan,int repeat,const BYTE* text) noexcept {
    if (hz==90 || hz==120) g->rate.store(hz);
    g->pan.store(pan);
    g->duplicate.store(repeat!=0);
    if (text) {
        std::lock_guard<std::mutex> guard(g->lock);
        memcpy(g->title,text,sizeof(g->title));
        g->changed.store(true);
    }
}
API unsigned ReadGrid(Grid* g, Times* dst,unsigned offset,unsigned length) noexcept {
    const unsigned count=g->count.load();
    if (!dst) return count;
    if (offset>=count) return 0;
    length=std::min(length,count-offset);
    memcpy(dst,g->times+offset,length*sizeof(Times));
    return length;
}
API void StopGrid(Grid* g) noexcept { SetEvent(g->stop); }
API void FreeGrid(Grid* g) noexcept { delete g; }
