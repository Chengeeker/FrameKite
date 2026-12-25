// Self-test for the MagpieFX runtime prototype. Runs an effect on a synthetic
// RGBA8 image through D3D11 and verifies the output against a CPU reference.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <wrl/client.h>
#include <cstdio>
#include <cmath>
#include <cstdint>
#include <vector>
#include <string>

using Microsoft::WRL::ComPtr;
#pragma comment(lib, "d3d11.lib")

HMODULE g_mod = nullptr;
using FnCreate = void* (*)(ID3D11Device*, const char*);
using FnCompile = int (*)(void*);
using FnSetParam = int (*)(void*, const char*, float);
using FnResize = int (*)(void*, uint32_t, uint32_t, uint32_t, uint32_t);
using FnRun = int (*)(void*, const void*);
using FnReadback = int (*)(void*, void*);
using FnDestroy = void (*)(void*);
using FnError = const char* (*)(void*);
FnCreate pCreate; FnCompile pCompile; FnSetParam pSetParam; FnResize pResize;
FnRun pRun; FnReadback pReadback; FnDestroy pDestroy; FnError pError;

template <typename T> T Sym(const char* name) { return (T)GetProcAddress(g_mod, name); }

static void FillInput(std::vector<uint8_t>& img, int w, int h) {
    img.resize((size_t)w * h * 4);
    for (int y = 0; y < h; ++y)
        for (int x = 0; x < w; ++x) {
            size_t i = ((size_t)y * w + x) * 4;
            img[i + 0] = (uint8_t)((x * 255) / (w - 1));
            img[i + 1] = (uint8_t)((y * 255) / (h - 1));
            img[i + 2] = (uint8_t)(((x ^ y) & 1) ? 200 : 40);
            img[i + 3] = 255;
        }
}

// Bilinear CPU reference matching what the GPU sampler does on center-aligned UVs.
static void RefBilinear(const std::vector<uint8_t>& in, int iw, int ih, std::vector<uint8_t>& out, int ow, int oh) {
    out.resize((size_t)ow * oh * 4);
    for (int y = 0; y < oh; ++y)
        for (int x = 0; x < ow; ++x) {
            float fx = (x + 0.5f) * iw / ow - 0.5f;
            float fy = (y + 0.5f) * ih / oh - 0.5f;
            int x0 = (int)floorf(fx), y0 = (int)floorf(fy);
            float tx = fx - x0, ty = fy - y0;
            for (int c = 0; c < 4; ++c) {
                auto at = [&](int xx, int yy) -> float {
                    xx = xx < 0 ? 0 : (xx >= iw ? iw - 1 : xx);
                    yy = yy < 0 ? 0 : (yy >= ih ? ih - 1 : yy);
                    return in[((size_t)yy * iw + xx) * 4 + c] / 255.0f;
                };
                float v = at(x0, y0) * (1 - tx) * (1 - ty) + at(x0 + 1, y0) * tx * (1 - ty) +
                          at(x0, y0 + 1) * (1 - tx) * ty + at(x0 + 1, y0 + 1) * tx * ty;
                out[((size_t)y * ow + x) * 4 + c] = (uint8_t)std::lround(v * 255.0f);
            }
        }
}

int wmain(int argc, wchar_t** argv) {
    if (argc < 3) { wprintf(L"usage: fx_selftest <runtime.dll> <effects_dir>\n"); return 2; }
    g_mod = LoadLibraryW(argv[1]);
    if (!g_mod) { wprintf(L"load runtime failed %lu\n", GetLastError()); return 3; }
    pCreate = Sym<FnCreate>("MagpieFxCreate");
    pCompile = Sym<FnCompile>("MagpieFxCompile");
    pSetParam = Sym<FnSetParam>("MagpieFxSetParam");
    pResize = Sym<FnResize>("MagpieFxResize");
    pRun = Sym<FnRun>("MagpieFxRun");
    pReadback = Sym<FnReadback>("MagpieFxReadback");
    pDestroy = Sym<FnDestroy>("MagpieFxDestroy");
    pError = Sym<FnError>("MagpieFxError");

    ComPtr<ID3D11Device> dev;
    D3D_FEATURE_LEVEL fl{};
    HRESULT hr = D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION,
                                   dev.GetAddressOf(), &fl, nullptr);
    if (FAILED(hr)) { wprintf(L"no D3D11 device hr=%08lx\n", hr); return 4; }

    int iw = 160, ih = 90, ow = 320, oh = 180;
    std::vector<uint8_t> input, output((size_t)ow * oh * 4), ref;
    FillInput(input, iw, ih);
    RefBilinear(input, iw, ih, ref, ow, oh);

    int failures = 0;
    const wchar_t* names[] = {
        L"Bilinear.hlsl",
        L"Bicubic.hlsl",
        L"SGSR.hlsl",
        L"Lanczos.hlsl",
        L"CuNNy2\\CuNNy-fast-NVL.hlsl",
        L"FSRCNNX\\FSRCNNX.hlsl",
        L"NIS\\NIS.hlsl",
    };
    for (auto* name : names) {
        std::wstring path = std::wstring(argv[2]) + L"\\" + name;
        void* h = pCreate(dev.Get(), std::string(path.begin(), path.end()).c_str());
        if (!h) { wprintf(L"%ls: create failed\n", name); ++failures; continue; }
        int rc = pCompile(h);
        if (rc) { wprintf(L"%ls: compile rc=%d %S\n", name, rc, pError(h)); ++failures; pDestroy(h); continue; }
        rc = pResize(h, iw, ih, ow, oh);
        if (rc) { wprintf(L"%ls: resize rc=%d %S\n", name, rc, pError(h)); ++failures; pDestroy(h); continue; }
        rc = pRun(h, input.data());
        if (rc) { wprintf(L"%ls: run rc=%d\n", name, rc); ++failures; pDestroy(h); continue; }
        rc = pReadback(h, output.data());
        if (rc) { wprintf(L"%ls: readback rc=%d\n", name, rc); ++failures; pDestroy(h); continue; }
        long long diff = 0; int maxDiff = 0;
        for (size_t i = 0; i < output.size(); ++i) { int d = std::abs((int)output[i] - (int)ref[i]); diff += d; if (d > maxDiff) maxDiff = d; }
        double mean = (double)diff / output.size();
        wprintf(L"%ls: mean|diff|=%.3f maxDiff=%d example=%d,%d,%d,%d\n", name, mean, maxDiff,
                output[0], output[1], output[2], output[3]);
        if (wcscmp(name, L"Bilinear.hlsl") == 0 && (mean > 1.0 || maxDiff > 2)) {
            wprintf(L"FAIL: %ls exceeded bilinear tolerance (mean=%.3f max=%d)\n", name, mean, maxDiff);
            ++failures;
        }
        pDestroy(h);
    }
    return failures ? 1 : 0;
}
