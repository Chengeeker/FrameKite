// SPDX-License-Identifier: GPL-3.0-only
// In-process MagpieFX v4 runtime: parses PS-style single/multi-pass effects
// with intermediate textures and runs them as D3D11 compute shaders. Never
// starts Magpie.exe and never uses Magpie's renderer.
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <atomic>
#include <thread>
#include <vector>
#include <string>
#include <map>
#include <functional>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cctype>
#include <cmath>
#include <algorithm>
#include <utility>

using Microsoft::WRL::ComPtr;
#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "d3dcompiler.lib")
#pragma comment(lib, "user32.lib")

namespace {

std::string Trim(std::string_view s) {
    size_t a = 0, b = s.size();
    while (a < b && std::isspace((unsigned char)s[a])) ++a;
    while (b > a && std::isspace((unsigned char)s[b - 1])) --b;
    return std::string(s.substr(a, b - a));
}
std::vector<std::string> Split(std::string_view s, char c) {
    std::vector<std::string> out;
    size_t start = 0;
    while (true) {
        size_t p = s.find(c, start);
        if (p == std::string_view::npos) { out.emplace_back(s.substr(start)); break; }
        out.emplace_back(s.substr(start, p - start));
        start = p + 1;
    }
    return out;
}
std::string Upper(std::string s) { for (char& c : s) c = (char)std::toupper((unsigned char)c); return s; }

std::string ReadFile(const std::string& p) {
    FILE* f = nullptr;
    if (fopen_s(&f, p.c_str(), "rb") != 0 || !f) return {};
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    std::string s((size_t)n, 0);
    if (n > 0 && fread(s.data(), 1, (size_t)n, f) != (size_t)n) s.clear();
    fclose(f);
    return s;
}

// Remove comments except //! metadata lines.
std::string StripComments(const std::string& src) {
    std::string out;
    out.reserve(src.size());
    for (size_t i = 0; i < src.size();) {
        if (src[i] == '/' && i + 1 < src.size() && src[i + 1] == '/') {
            size_t end = src.find('\n', i);
            if (end == std::string::npos) end = src.size();
            std::string line = src.substr(i, end - i);
            if (line.rfind("//!", 0) == 0) { out += line; i = end; }
            else { i = end; if (i < src.size() && src[i] == '\n') { out += '\n'; ++i; } }
        } else if (src[i] == '/' && i + 1 < src.size() && src[i + 1] == '*') {
            size_t end = src.find("*/", i + 2);
            i = end == std::string::npos ? src.size() : end + 2;
        } else {
            out += src[i++];
        }
    }
    return out;
}

// Drop `#include "...StubDefs.hlsli"` lines: the runtime supplies its own prelude.
std::string RemoveStubIncludes(const std::string& src) {
    std::string out;
    size_t pos = 0;
    while (pos <= src.size()) {
        size_t eol = src.find('\n', pos);
        if (eol == std::string::npos) eol = src.size();
        std::string line = src.substr(pos, eol - pos);
        std::string t = Trim(line);
        bool isStub = t.rfind("#include", 0) == 0 && t.find("StubDefs.hlsli") != std::string::npos;
        if (!isStub) { out += line; out += '\n'; }
        if (eol >= src.size()) break;
        pos = eol + 1;
    }
    return out;
}

struct Param {
    std::string name;
    bool isInt = false;
    float fDef = 0;
    int iDef = 0;
    bool isSourceTexture = false;
};

struct TextureDesc {
    std::string name;
    std::string widthExpr;
    std::string heightExpr;
    std::string sourceFile;
    DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UNORM;
    bool isInput = false;
    bool isOutput = false;
    uint32_t width = 0, height = 0;
    ComPtr<ID3D11Texture2D> tex;
    ComPtr<ID3D11ShaderResourceView> srv;
    ComPtr<ID3D11UnorderedAccessView> uav;
};

struct Pass {
    int idx = 0;
    bool psStyle = false;
    uint32_t blockW = 16, blockH = 16;
    uint32_t threadsX = 64, threadsY = 1, threadsZ = 1;
    std::vector<std::string> inputs, outputs;
    std::string body;
    ComPtr<ID3DBlob> bytecode;
    ComPtr<ID3D11ComputeShader> shader;
    uint32_t outW = 0, outH = 0;
};

struct SamplerDesc {
    std::string name;
    bool linear = true;
    bool clamp = true;
};

struct Runtime {
    std::string effectDir;
    std::string error;
    std::vector<Param> params;
    std::vector<TextureDesc> textures;
    std::map<std::string, size_t> texIndex;
    std::vector<SamplerDesc> samplers;
    std::vector<std::string> commonBlocks;
    std::vector<Pass> passes;

    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> ctx;
    ComPtr<ID3D11Buffer> cb;
    std::vector<ComPtr<ID3D11SamplerState>> samplerStates;
    uint32_t inW = 0, inH = 0, outW = 0, outH = 0;

    TextureDesc* FindTex(const std::string& name) {
        auto it = texIndex.find(name);
        return it == texIndex.end() ? nullptr : &textures[it->second];
    }

    void ClearBindings() {
        if (!ctx) return;
        ID3D11ShaderResourceView* nullSrvs[8] = {};
        ID3D11UnorderedAccessView* nullUavs[8] = {};
        ctx->CSSetShaderResources(0, 8, nullSrvs);
        ctx->CSSetUnorderedAccessViews(0, 8, nullUavs, nullptr);
        ctx->CSSetShader(nullptr, nullptr, 0);
    }

    ~Runtime() {
        ClearBindings();
    }
};

DXGI_FORMAT ParseFormat(const std::string& fmt) {
    std::string u = Upper(Trim(fmt));
    if (u.empty() || u == "R8G8B8A8_UNORM") return DXGI_FORMAT_R8G8B8A8_UNORM;
    if (u == "R16G16B16A16_FLOAT") return DXGI_FORMAT_R16G16B16A16_FLOAT;
    if (u == "R16G16B16A16_UNORM") return DXGI_FORMAT_R16G16B16A16_UNORM;
    if (u == "R11G11B10_FLOAT") return DXGI_FORMAT_R11G11B10_FLOAT;
    if (u == "R10G10B10A2_UNORM") return DXGI_FORMAT_R10G10B10A2_UNORM;
    if (u == "R32G32B32A32_FLOAT") return DXGI_FORMAT_R32G32B32A32_FLOAT;
    if (u == "R16G16_FLOAT") return DXGI_FORMAT_R16G16_FLOAT;
    if (u == "R16_FLOAT") return DXGI_FORMAT_R16_FLOAT;
    if (u == "R8G8_UNORM") return DXGI_FORMAT_R8G8_UNORM;
    if (u == "R8_UNORM") return DXGI_FORMAT_R8_UNORM;
    if (u == "R32_FLOAT") return DXGI_FORMAT_R32_FLOAT;
    return DXGI_FORMAT_UNKNOWN;
}

// Simple recursive-descent evaluator for //!WIDTH and //!HEIGHT expressions.
struct DimEval {
    const char* p;
    uint32_t iw, ih, ow, oh;
    bool ok = true;

    void Skip() { while (*p && std::isspace((unsigned char)*p)) ++p; }
    double Expr() {
        double v = Term();
        while (ok) {
            Skip();
            if (*p == '+') { ++p; v += Term(); }
            else if (*p == '-') { ++p; v -= Term(); }
            else break;
        }
        return v;
    }
    double Term() {
        double v = Factor();
        while (ok) {
            Skip();
            if (*p == '*') { ++p; v *= Factor(); }
            else if (*p == '/') { ++p; double d = Factor(); if (d == 0) ok = false; else v /= d; }
            else break;
        }
        return v;
    }
    double Factor() {
        Skip();
        if (*p == '(') {
            ++p;
            double v = Expr();
            Skip();
            if (*p == ')') ++p; else ok = false;
            return v;
        }
        if (std::isdigit((unsigned char)*p) || *p == '.') {
            char* end = nullptr;
            double v = strtod(p, &end);
            p = end;
            return v;
        }
        if (std::isalpha((unsigned char)*p) || *p == '_') {
            const char* start = p;
            while (std::isalnum((unsigned char)*p) || *p == '_') ++p;
            std::string id = Upper(std::string(start, p));
            if (id == "INPUT_WIDTH") return (double)iw;
            if (id == "INPUT_HEIGHT") return (double)ih;
            if (id == "OUTPUT_WIDTH") return (double)ow;
            if (id == "OUTPUT_HEIGHT") return (double)oh;
            ok = false;
            return 0;
        }
        ok = false;
        return 0;
    }
};

bool EvalDim(const std::string& expr, uint32_t iw, uint32_t ih, uint32_t ow, uint32_t oh, uint32_t& out) {
    DimEval e{expr.c_str(), iw, ih, ow, oh};
    double v = e.Expr();
    e.Skip();
    if (!e.ok || *e.p != '\0' || v <= 0) return false;
    out = (uint32_t)std::max(1L, std::lround(v));
    return true;
}

struct Block { std::string keyword; std::string text; };

// Split the source at every block-start //! keyword (PARAMETER, TEXTURE, SAMPLER, PASS).
// Returns metadata blocks; header block holds MAGPIE/VERSION etc.
std::vector<Block> SplitBlocks(const std::string& src) {
    std::vector<Block> blocks;
    blocks.push_back({"HEADER", ""});
    size_t pos = 0;
    while (pos <= src.size()) {
        size_t eol = src.find('\n', pos);
        if (eol == std::string::npos) eol = src.size();
        std::string line = src.substr(pos, eol - pos);
        std::string t = Trim(line);
        if (t.rfind("//!", 0) == 0) {
            std::string rest = Trim(t.substr(3));
            size_t sp = rest.find_first_of(" \t");
            std::string kw = Upper(sp == std::string::npos ? rest : rest.substr(0, sp));
            if (kw == "PARAMETER" || kw == "TEXTURE" || kw == "SAMPLER" || kw == "COMMON" || kw == "PASS") {
                blocks.push_back({kw, line + "\n"});
                if (eol >= src.size()) break;
                pos = eol + 1;
                continue;
            }
        }
        blocks.back().text += line;
        blocks.back().text += '\n';
        if (eol >= src.size()) break;
        pos = eol + 1;
    }
    return blocks;
}

void SplitMeta(const std::string& block, std::vector<std::pair<std::string, std::string>>& meta, std::string& body) {
    size_t pos = 0;
    while (pos <= block.size()) {
        size_t eol = block.find('\n', pos);
        if (eol == std::string::npos) eol = block.size();
        std::string line = block.substr(pos, eol - pos);
        std::string t = Trim(line);
        if (t.rfind("//!", 0) == 0) {
            std::string rest = Trim(t.substr(3));
            size_t sp = rest.find_first_of(" \t");
            std::string kw = Upper(sp == std::string::npos ? rest : rest.substr(0, sp));
            meta.emplace_back(kw, sp == std::string::npos ? "" : Trim(rest.substr(sp + 1)));
        } else {
            body += line;
            body += '\n';
        }
        if (eol >= block.size()) break;
        pos = eol + 1;
    }
}

static std::string DirName(const std::string& path) {
    size_t p = path.find_last_of("\\/");
    return p == std::string::npos ? "." : path.substr(0, p);
}

static size_t BitsPerPixel(DXGI_FORMAT fmt) {
    switch (fmt) {
        case DXGI_FORMAT_R32G32B32A32_FLOAT: return 128;
        case DXGI_FORMAT_R16G16B16A16_FLOAT:
        case DXGI_FORMAT_R16G16B16A16_UNORM: return 64;
        case DXGI_FORMAT_R8G8B8A8_UNORM:
        case DXGI_FORMAT_R10G10B10A2_UNORM:
        case DXGI_FORMAT_R11G11B10_FLOAT:
        case DXGI_FORMAT_R16G16_FLOAT:
        case DXGI_FORMAT_R32_FLOAT: return 32;
        case DXGI_FORMAT_R16_FLOAT:
        case DXGI_FORMAT_R8G8_UNORM: return 16;
        case DXGI_FORMAT_R8_UNORM: return 8;
        default: return 0;
    }
}

static bool LoadDdsTexture(ID3D11Device* device, const std::string& path, DXGI_FORMAT fallbackFmt,
                           uint32_t& outW, uint32_t& outH, ComPtr<ID3D11Texture2D>& outTex,
                           ComPtr<ID3D11ShaderResourceView>& outSrv, std::string& err) {
    std::string bytes = ReadFile(path);
    if (bytes.size() < 128 || std::memcmp(bytes.data(), "DDS ", 4) != 0) {
        err = "invalid DDS file: " + path;
        return false;
    }
    uint32_t headerSize = 0, height = 0, width = 0, pfFlags = 0, fourCC = 0;
    std::memcpy(&headerSize, bytes.data() + 4, 4);
    std::memcpy(&height, bytes.data() + 12, 4);
    std::memcpy(&width, bytes.data() + 16, 4);
    std::memcpy(&pfFlags, bytes.data() + 80, 4);
    std::memcpy(&fourCC, bytes.data() + 84, 4);
    size_t dataOff = 128;
    DXGI_FORMAT fmt = fallbackFmt;
    if ((pfFlags & 0x4u) && fourCC == 0x30315844u) { // "DX10"
        if (bytes.size() < 148) { err = "truncated DDS DX10 header: " + path; return false; }
        uint32_t dxgi = 0;
        std::memcpy(&dxgi, bytes.data() + 128, 4);
        if (dxgi != 0) fmt = (DXGI_FORMAT)dxgi;
        dataOff = 148;
    }
    size_t bpp = BitsPerPixel(fmt);
    if (!width || !height || !bpp) { err = "unsupported DDS format/size: " + path; return false; }
    size_t rowPitch = (size_t)width * (bpp / 8);
    if (bytes.size() < dataOff + rowPitch * height) { err = "truncated DDS pixel data: " + path; return false; }
    D3D11_TEXTURE2D_DESC td{};
    td.Width = width; td.Height = height; td.MipLevels = 1; td.ArraySize = 1;
    td.Format = fmt; td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_IMMUTABLE; td.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    D3D11_SUBRESOURCE_DATA init{};
    init.pSysMem = bytes.data() + dataOff;
    init.SysMemPitch = (UINT)rowPitch;
    if (FAILED(device->CreateTexture2D(&td, &init, outTex.ReleaseAndGetAddressOf()))) {
        err = "CreateTexture2D failed for DDS: " + path;
        return false;
    }
    if (FAILED(device->CreateShaderResourceView(outTex.Get(), nullptr, outSrv.ReleaseAndGetAddressOf()))) {
        err = "CreateShaderResourceView failed for DDS: " + path;
        return false;
    }
    outW = width; outH = height;
    return true;
}

class LocalInclude : public ID3DInclude {
public:
    explicit LocalInclude(std::string baseDir) : baseDir_(std::move(baseDir)) {}
    HRESULT __stdcall Open(D3D_INCLUDE_TYPE, LPCSTR pFileName, LPCVOID, LPCVOID* ppData, UINT* pBytes) override {
        if (!pFileName || !ppData || !pBytes) return E_INVALIDARG;
        std::string full = baseDir_ + "\\" + pFileName;
        std::string content = ReadFile(full);
        if (content.empty()) return E_FAIL;
        char* buf = (char*)malloc(content.size());
        if (!buf) return E_OUTOFMEMORY;
        std::memcpy(buf, content.data(), content.size());
        *ppData = buf;
        *pBytes = (UINT)content.size();
        return S_OK;
    }
    HRESULT __stdcall Close(LPCVOID pData) override {
        free(const_cast<void*>(pData));
        return S_OK;
    }
private:
    std::string baseDir_;
};

static std::vector<uint32_t> ParseUints(const std::string& s) {
    std::vector<uint32_t> vals;
    for (const auto& part : Split(s, ',')) {
        std::string t = Trim(part);
        if (!t.empty()) vals.push_back((uint32_t)std::strtoul(t.c_str(), nullptr, 10));
    }
    return vals;
}

bool ParseRuntime(const std::string& raw, Runtime& rt) {
    std::string src = StripComments(raw);
    src = RemoveStubIncludes(src);
    // Keep pass bodies but discard includes of everything else outside our control.
    auto blocks = SplitBlocks(src);
    std::string version;
    std::string passBody;
    for (auto& b : blocks) {
        std::vector<std::pair<std::string, std::string>> meta;
        std::string body;
        SplitMeta(b.text, meta, body);
        if (b.keyword == "HEADER") {
            for (auto& kv : meta) if (kv.first == "VERSION") version = kv.second;
        } else if (b.keyword == "PARAMETER") {
            Param p;
            for (auto& kv : meta) {
                if (kv.first == "DEFAULT") p.fDef = (float)atof(kv.second.c_str()), p.iDef = atoi(kv.second.c_str());
            }
            std::string decl;
            {
                size_t start = 0;
                while (start <= body.size()) {
                    size_t nl = body.find('\n', start);
                    if (nl == std::string::npos) nl = body.size();
                    std::string line = Trim(body.substr(start, nl - start));
                    if (!line.empty() && line.back() == ';') { decl = line; break; }
                    if (nl >= body.size()) break;
                    start = nl + 1;
                }
            }
            auto ws = Split(decl, ' ');
            if (ws.size() > 1) {
                std::string name = Trim(ws[1]);
                if (!name.empty() && name.back() == ';') name.pop_back();
                p.name = name;
                p.isInt = decl.rfind("int", 0) == 0;
            }
            if (!p.name.empty()) rt.params.push_back(p);
        } else if (b.keyword == "TEXTURE") {
            TextureDesc td;
            std::string fmtName;
            for (auto& kv : meta) {
                if (kv.first == "SOURCE") td.sourceFile = kv.second;
                else if (kv.first == "WIDTH") td.widthExpr = kv.second;
                else if (kv.first == "HEIGHT") td.heightExpr = kv.second;
                else if (kv.first == "FORMAT") fmtName = kv.second;
            }
            td.format = ParseFormat(fmtName);
            if (td.format == DXGI_FORMAT_UNKNOWN) rt.error = "unsupported texture format: " + fmtName;
            size_t nl = body.find('\n');
            std::string decl = Trim(body.substr(0, nl == std::string::npos ? body.size() : nl));
            auto ws = Split(decl, ' ');
            if (ws.size() > 1) {
                std::string name = ws.back();
                if (!name.empty() && name.back() == ';') name.pop_back();
                td.name = name;
                td.isInput = (name == "INPUT");
                td.isOutput = (name == "OUTPUT");
                rt.texIndex[td.name] = rt.textures.size();
                rt.textures.push_back(std::move(td));
            }
        } else if (b.keyword == "COMMON") {
            rt.commonBlocks.push_back(body);
        } else if (b.keyword == "SAMPLER") {
            SamplerDesc sd;
            for (auto& kv : meta) {
                if (kv.first == "FILTER") sd.linear = Upper(kv.second) != "POINT";
                else if (kv.first == "ADDRESS") sd.clamp = Upper(kv.second) != "WRAP";
            }
            size_t nl = body.find('\n');
            std::string decl = Trim(body.substr(0, nl == std::string::npos ? body.size() : nl));
            auto ws = Split(decl, ' ');
            if (ws.size() > 1) {
                std::string name = ws.back();
                if (!name.empty() && name.back() == ';') name.pop_back();
                sd.name = name;
                rt.samplers.push_back(sd);
            }
        } else if (b.keyword == "PASS") {
            Pass p;
            for (auto& kv : meta) {
                if (kv.first == "PASS") p.idx = atoi(kv.second.c_str());
                else if (kv.first == "STYLE") p.psStyle = Upper(kv.second) == "PS";
                else if (kv.first == "BLOCK_SIZE") {
                    auto v = ParseUints(kv.second);
                    if (v.size() == 1) { p.blockW = p.blockH = v[0]; }
                    else if (v.size() >= 2) { p.blockW = v[0]; p.blockH = v[1]; }
                } else if (kv.first == "NUM_THREADS") {
                    auto v = ParseUints(kv.second);
                    if (v.size() >= 1) p.threadsX = v[0];
                    if (v.size() >= 2) p.threadsY = v[1];
                    if (v.size() >= 3) p.threadsZ = v[2];
                } else if (kv.first == "IN") { for (auto& s : Split(kv.second, ',')) p.inputs.push_back(Trim(s)); }
                else if (kv.first == "OUT") { for (auto& s : Split(kv.second, ',')) p.outputs.push_back(Trim(s)); }
            }
            p.body = body;
            rt.passes.push_back(p);
        }
    }
    std::sort(rt.passes.begin(), rt.passes.end(), [](const Pass& a, const Pass& b) { return a.idx < b.idx; });
    if (rt.error.empty()) {
        if (version.empty()) rt.error = "missing VERSION";
        else if (rt.passes.empty()) rt.error = "effect has no passes";
        else {
            for (const auto& p : rt.passes) {
                if (p.outputs.empty()) { rt.error = "pass has no output texture"; break; }
                if (p.psStyle && p.outputs.size() != 1) { rt.error = "multi-output PS passes need the full runtime"; break; }
                if (!p.psStyle && (!p.blockW || !p.blockH || !p.threadsX)) {
                    rt.error = "compute pass missing BLOCK_SIZE or NUM_THREADS";
                    break;
                }
                for (const auto& inName : p.inputs) {
                    if (!rt.FindTex(inName)) { rt.error = "unknown pass input texture: " + inName; break; }
                }
                if (!rt.error.empty()) break;
                for (const auto& outName : p.outputs) {
                    if (!rt.FindTex(outName)) { rt.error = "unknown pass output texture: " + outName; break; }
                }
                if (!rt.error.empty()) break;
            }
            if (rt.error.empty() && (!rt.FindTex("INPUT") || !rt.FindTex("OUTPUT")))
                rt.error = "effect must declare INPUT and OUTPUT textures";
        }
    }
    return rt.error.empty();
}

const char* kPrelude = R"(
#define MF float
#define MF1 float1
#define MF2 float2
#define MF3 float3
#define MF4 float4
#define MF1x1 float1x1
#define MF1x2 float1x2
#define MF1x3 float1x3
#define MF1x4 float1x4
#define MF2x1 float2x1
#define MF2x2 float2x2
#define MF2x3 float2x3
#define MF2x4 float2x4
#define MF3x1 float3x1
#define MF3x2 float3x2
#define MF3x3 float3x3
#define MF3x4 float3x4
#define MF4x1 float4x1
#define MF4x2 float4x2
#define MF4x3 float4x3
#define MF4x4 float4x4
)";

const char* kHelpers = R"(uint __Bfe(uint src, uint off, uint bits) { uint mask = (1u << bits) - 1; return (src >> off) & mask; }
uint __BfiM(uint src, uint ins, uint bits) { uint mask = (1u << bits) - 1; return (ins & mask) | (src & (~mask)); }
uint2 Rmp8x8(uint a) { return uint2(__Bfe(a, 1u, 3u), __BfiM(__Bfe(a, 3u, 3u), a, 1u)); }
uint2 GetInputSize() { return __inputSize; }
float2 GetInputPt() { return __inputPt; }
uint2 GetOutputSize() { return __outputSize; }
float2 GetOutputPt() { return __outputPt; }
float2 GetScale() { return __scale; }
MF2 MulAdd(MF2 x, MF2x2 y, MF2 a) { return mul(x, y) + a; }
MF3 MulAdd(MF2 x, MF2x3 y, MF3 a) { return mul(x, y) + a; }
MF4 MulAdd(MF2 x, MF2x4 y, MF4 a) { return mul(x, y) + a; }
MF2 MulAdd(MF3 x, MF3x2 y, MF2 a) { return mul(x, y) + a; }
MF3 MulAdd(MF3 x, MF3x3 y, MF3 a) { return mul(x, y) + a; }
MF4 MulAdd(MF3 x, MF3x4 y, MF4 a) { return mul(x, y) + a; }
MF2 MulAdd(MF4 x, MF4x2 y, MF2 a) { return mul(x, y) + a; }
MF3 MulAdd(MF4 x, MF4x3 y, MF3 a) { return mul(x, y) + a; }
MF4 MulAdd(MF4 x, MF4x4 y, MF4 a) { return mul(x, y) + a; }
uint GetFrameCount() { return 0; }
)";

std::string BuildPassSource(Runtime& rt, size_t passIndex) {
    const Pass& pass = rt.passes[passIndex];
    const bool isLast = (passIndex + 1 == rt.passes.size());
    std::string outSizeName = isLast ? "__outputSize" : ("__pass" + std::to_string(pass.idx) + "OutputSize");
    std::string outPtName = isLast ? "__outputPt" : ("__pass" + std::to_string(pass.idx) + "OutputPt");
    std::string outTexName = pass.outputs[0];

    std::string s;
    s += "#define MP_BLOCK_WIDTH " + std::to_string(pass.psStyle ? 16u : pass.blockW) + "\n";
    s += "#define MP_BLOCK_HEIGHT " + std::to_string(pass.psStyle ? 16u : pass.blockH) + "\n";
    s += "#define MP_NUM_THREADS_X " + std::to_string(pass.psStyle ? 64u : pass.threadsX) + "\n";
    s += "#define MP_NUM_THREADS_Y " + std::to_string(pass.psStyle ? 1u : pass.threadsY) + "\n";
    s += "#define MP_NUM_THREADS_Z " + std::to_string(pass.psStyle ? 1u : pass.threadsZ) + "\n";
    s += kPrelude;
    s += "cbuffer __CB1 : register(b0) {\n";
    s += " uint2 __inputSize;\n uint2 __outputSize;\n float2 __inputPt;\n float2 __outputPt;\n float2 __scale;\n";
    if (!isLast) {
        s += " uint2 " + outSizeName + ";\n";
        s += " float2 " + outPtName + ";\n";
    }
    for (auto& p : rt.params) s += std::string(p.isInt ? " int " : " float ") + p.name + ";\n";
    s += "};\n";
    for (size_t i = 0; i < pass.inputs.size(); ++i)
        s += "Texture2D<float4> " + pass.inputs[i] + " : register(t" + std::to_string(i) + ");\n";
    for (size_t i = 0; i < pass.outputs.size(); ++i)
        s += "RWTexture2D<float4> " + pass.outputs[i] + " : register(u" + std::to_string(i) + ");\n";
    for (size_t i = 0; i < rt.samplers.size(); ++i)
        s += "SamplerState " + rt.samplers[i].name + " : register(s" + std::to_string(i) + ");\n";
    s += kHelpers;
    for (const auto& common : rt.commonBlocks) {
        s += common;
        s += "\n";
    }
    s += pass.body;
    if (pass.psStyle) {
        s += "\n[numthreads(64, 1, 1)]\nvoid __M(uint3 tid : SV_GroupThreadID, uint3 gid : SV_GroupID) {\n";
        s += "  uint2 gxy = (gid.xy << 4u) + Rmp8x8(tid.x);\n";
        s += "  if (gxy.x >= " + outSizeName + ".x || gxy.y >= " + outSizeName + ".y) return;\n";
        s += "  float2 pos = (gxy + 0.5f) * " + outPtName + ";\n";
        s += "  float2 step = 8 * " + outPtName + ";\n";
        s += "  " + outTexName + "[gxy] = Pass" + std::to_string(pass.idx) + "(pos);\n";
        s += "  gxy.x += 8u; pos.x += step.x;\n";
        s += "  if (gxy.x < " + outSizeName + ".x && gxy.y < " + outSizeName + ".y) " + outTexName + "[gxy] = Pass" + std::to_string(pass.idx) + "(pos);\n";
        s += "  gxy.y += 8u; pos.y += step.y;\n";
        s += "  if (gxy.x < " + outSizeName + ".x && gxy.y < " + outSizeName + ".y) " + outTexName + "[gxy] = Pass" + std::to_string(pass.idx) + "(pos);\n";
        s += "  gxy.x -= 8u; pos.x -= step.x;\n";
        s += "  if (gxy.x < " + outSizeName + ".x && gxy.y < " + outSizeName + ".y) " + outTexName + "[gxy] = Pass" + std::to_string(pass.idx) + "(pos);\n";
        s += "}\n";
    } else {
        s += "\n[numthreads(" + std::to_string(pass.threadsX) + ", " +
             std::to_string(pass.threadsY) + ", " + std::to_string(pass.threadsZ) + ")]\n";
        s += "void __M(uint3 tid : SV_GroupThreadID, uint3 gid : SV_GroupID) {\n";
        s += "  Pass" + std::to_string(pass.idx) + "(gid.xy * uint2(" +
             std::to_string(pass.blockW) + ", " + std::to_string(pass.blockH) + "), tid);\n";
        s += "}\n";
    }
    return s;
}

} // namespace

extern "C" __declspec(dllexport) void* MagpieFxCreate(ID3D11Device* device, const char* effectFile) {
    if (!device || !effectFile) return nullptr;
    std::string raw = ReadFile(effectFile);
    auto* rt = new Runtime();
    rt->effectDir = DirName(effectFile);
    rt->device = device;
    device->GetImmediateContext(rt->ctx.GetAddressOf());
    rt->error.clear();
    if (raw.empty()) rt->error = "cannot read effect file";
    else if (!ParseRuntime(raw, *rt)) { /* error set */ }
    // keep Error field reachable via helper: store message in a static per-handle map not needed: expose function below
    return rt;
}

extern "C" __declspec(dllexport) const char* MagpieFxError(void* h) {
    if (!h) return "null handle";
    // We stash the message in the first Param's name is ugly; better: reuse runtime.error via accessor below.
    return static_cast<Runtime*>(h)->error.c_str();
}

extern "C" __declspec(dllexport) int MagpieFxCompile(void* h) {
    if (!h) return 1;
    auto* rt = static_cast<Runtime*>(h);
    if (!rt->error.empty()) return 2;
    LocalInclude includeHandler(rt->effectDir);
    for (size_t i = 0; i < rt->passes.size(); ++i) {
        std::string src = BuildPassSource(*rt, i);
        ComPtr<ID3DBlob> err;
        HRESULT hr = D3DCompile(src.data(), src.size(), "magpiefx.hlsl", nullptr, &includeHandler, "__M", "cs_5_0",
            D3DCOMPILE_ENABLE_STRICTNESS | D3DCOMPILE_OPTIMIZATION_LEVEL3, 0,
            rt->passes[i].bytecode.GetAddressOf(), err.GetAddressOf());
        if (FAILED(hr)) {
            rt->error = "pass " + std::to_string(rt->passes[i].idx) + ": " +
                (err ? std::string((const char*)err->GetBufferPointer(), err->GetBufferSize()) : "D3DCompile failed");
            return 3;
        }
        if (FAILED(rt->device->CreateComputeShader(rt->passes[i].bytecode->GetBufferPointer(),
            rt->passes[i].bytecode->GetBufferSize(), nullptr, rt->passes[i].shader.GetAddressOf()))) {
            rt->error = "CreateComputeShader failed on pass " + std::to_string(rt->passes[i].idx);
            return 4;
        }
    }
    rt->samplerStates.clear();
    for (const auto& sdesc : rt->samplers) {
        D3D11_SAMPLER_DESC sd{};
        sd.Filter = sdesc.linear ? D3D11_FILTER_MIN_MAG_MIP_LINEAR : D3D11_FILTER_MIN_MAG_MIP_POINT;
        sd.AddressU = sd.AddressV = sd.AddressW =
            sdesc.clamp ? D3D11_TEXTURE_ADDRESS_CLAMP : D3D11_TEXTURE_ADDRESS_WRAP;
        sd.MaxAnisotropy = 1;
        sd.ComparisonFunc = D3D11_COMPARISON_NEVER;
        sd.MaxLOD = D3D11_FLOAT32_MAX;
        ComPtr<ID3D11SamplerState> state;
        if (FAILED(rt->device->CreateSamplerState(&sd, state.GetAddressOf()))) {
            rt->error = "CreateSamplerState failed";
            return 5;
        }
        rt->samplerStates.push_back(std::move(state));
    }
    D3D11_BUFFER_DESC bd{};
    bd.ByteWidth = 256;
    bd.Usage = D3D11_USAGE_DYNAMIC;
    bd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    bd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    if (FAILED(rt->device->CreateBuffer(&bd, nullptr, rt->cb.GetAddressOf()))) { rt->error = "CreateBuffer failed"; return 6; }
    return 0;
}

extern "C" __declspec(dllexport) int MagpieFxSetParam(void* h, const char* name, float value) {
    if (!h || !name) return 1;
    auto* rt = static_cast<Runtime*>(h);
    for (auto& p : rt->params) if (p.name == name) { if (p.isInt) p.iDef = (int)std::lround(value); else p.fDef = value; return 0; }
    return 2;
}

extern "C" __declspec(dllexport) int MagpieFxResize(void* h, uint32_t inW, uint32_t inH, uint32_t outW, uint32_t outH) {
    if (!h) return 1;
    auto* rt = static_cast<Runtime*>(h);
    if (inW == 0 || inH == 0 || outW == 0 || outH == 0) return 2;
    rt->inW = inW; rt->inH = inH; rt->outW = outW; rt->outH = outH;
    for (auto& t : rt->textures) {
        if (!t.sourceFile.empty()) {
            if (!t.tex) {
                std::string full = rt->effectDir + "\\" + t.sourceFile;
                if (!LoadDdsTexture(rt->device.Get(), full, t.format, t.width, t.height, t.tex, t.srv, rt->error))
                    return 9;
            }
            continue;
        }
        t.tex.Reset(); t.srv.Reset(); t.uav.Reset();
        if (t.isInput) { t.width = inW; t.height = inH; }
        else if (t.isOutput) { t.width = outW; t.height = outH; }
        else {
            if (t.widthExpr.empty()) t.width = outW;
            else if (!EvalDim(t.widthExpr, inW, inH, outW, outH, t.width)) {
                rt->error = "bad WIDTH expression for " + t.name + ": " + t.widthExpr;
                return 7;
            }
            if (t.heightExpr.empty()) t.height = outH;
            else if (!EvalDim(t.heightExpr, inW, inH, outW, outH, t.height)) {
                rt->error = "bad HEIGHT expression for " + t.name + ": " + t.heightExpr;
                return 8;
            }
        }
        D3D11_TEXTURE2D_DESC td{};
        td.MipLevels = 1; td.ArraySize = 1; td.Format = t.format; td.SampleDesc.Count = 1;
        td.Usage = D3D11_USAGE_DEFAULT;
        td.Width = t.width; td.Height = t.height;
        if (t.isInput) {
            td.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
        } else if (t.isOutput) {
            td.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
        } else {
            td.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
        }
        if (FAILED(rt->device->CreateTexture2D(&td, nullptr, t.tex.GetAddressOf()))) return 3;
        if (td.BindFlags & D3D11_BIND_SHADER_RESOURCE) {
            if (FAILED(rt->device->CreateShaderResourceView(t.tex.Get(), nullptr, t.srv.GetAddressOf()))) return 4;
        }
        if (td.BindFlags & D3D11_BIND_UNORDERED_ACCESS) {
            if (FAILED(rt->device->CreateUnorderedAccessView(t.tex.Get(), nullptr, t.uav.GetAddressOf()))) return 6;
        }
    }
    for (auto& p : rt->passes) {
        TextureDesc* outTex = rt->FindTex(p.outputs[0]);
        p.outW = outTex->width;
        p.outH = outTex->height;
    }
    return 0;
}

static int RunPassesGpu(Runtime* rt) {
    TextureDesc* inTex = rt->FindTex("INPUT");
    TextureDesc* outTex = rt->FindTex("OUTPUT");
    if (!inTex || !inTex->tex || !outTex || !outTex->tex) return 2;

    std::vector<ID3D11SamplerState*> samps;
    for (auto& st : rt->samplerStates) samps.push_back(st.Get());

    for (size_t pi = 0; pi < rt->passes.size(); ++pi) {
        const Pass& pass = rt->passes[pi];
        const bool isLast = (pi + 1 == rt->passes.size());
        TextureDesc* firstIn = pass.inputs.empty() ? inTex : rt->FindTex(pass.inputs[0]);
        uint32_t curInW = firstIn->width, curInH = firstIn->height;

        D3D11_MAPPED_SUBRESOURCE cm{};
        if (FAILED(rt->ctx->Map(rt->cb.Get(), 0, D3D11_MAP_WRITE_DISCARD, 0, &cm))) return 6;
        memset(cm.pData, 0, 256);
        char* base = (char*)cm.pData;
        auto putU = [&](size_t off, uint32_t v) { memcpy(base + off, &v, 4); };
        auto putF = [&](size_t off, float v) { memcpy(base + off, &v, 4); };
        putU(0, curInW); putU(4, curInH);
        putU(8, rt->outW); putU(12, rt->outH);
        putF(16, 1.0f / curInW); putF(20, 1.0f / curInH);
        putF(24, 1.0f / rt->outW); putF(28, 1.0f / rt->outH);
        putF(32, (float)rt->outW / curInW); putF(36, (float)rt->outH / curInH);
        size_t off = 40;
        if (!isLast) {
            putU(off, pass.outW); putU(off + 4, pass.outH);
            putF(off + 8, 1.0f / pass.outW); putF(off + 12, 1.0f / pass.outH);
            off += 16;
        }
        for (auto& p : rt->params) {
            if (p.isInt) { int v = p.iDef; memcpy(base + off, &v, 4); }
            else { float v = p.fDef; memcpy(base + off, &v, 4); }
            off += 4;
        }
        rt->ctx->Unmap(rt->cb.Get(), 0);

        std::vector<ID3D11ShaderResourceView*> srvs;
        for (const auto& name : pass.inputs) srvs.push_back(rt->FindTex(name)->srv.Get());
        std::vector<ID3D11UnorderedAccessView*> uavs;
        std::vector<UINT> counts;
        for (const auto& name : pass.outputs) {
            uavs.push_back(rt->FindTex(name)->uav.Get());
            counts.push_back((UINT)-1);
        }
        ID3D11Buffer* cb = rt->cb.Get();
        if (!srvs.empty()) rt->ctx->CSSetShaderResources(0, (UINT)srvs.size(), srvs.data());
        if (!uavs.empty()) rt->ctx->CSSetUnorderedAccessViews(0, (UINT)uavs.size(), uavs.data(), counts.data());
        rt->ctx->CSSetConstantBuffers(0, 1, &cb);
        if (!samps.empty()) rt->ctx->CSSetSamplers(0, (UINT)samps.size(), samps.data());
        rt->ctx->CSSetShader(pass.shader.Get(), nullptr, 0);
        UINT bw = pass.psStyle ? 16u : pass.blockW;
        UINT bh = pass.psStyle ? 16u : pass.blockH;
        UINT bx = (pass.outW + bw - 1) / bw, by = (pass.outH + bh - 1) / bh;
        rt->ctx->Dispatch(bx, by, 1);
        rt->ClearBindings();
    }
    return 0;
}

extern "C" __declspec(dllexport) int MagpieFxRun(void* h, const void* rgbaPixels) {
    if (!h) return 1;
    auto* rt = static_cast<Runtime*>(h);
    TextureDesc* inTex = rt->FindTex("INPUT");
    if (!inTex || !inTex->tex) return 2;
    if (!rgbaPixels) return 3;
    const size_t pitch = (size_t)rt->inW * 4;
    rt->ctx->UpdateSubresource(inTex->tex.Get(), 0, nullptr, rgbaPixels, (UINT)pitch, 0);
    int rc = RunPassesGpu(rt);
    if (rc == 0) rt->ctx->Flush();
    return rc;
}

extern "C" __declspec(dllexport) int MagpieFxReadback(void* h, void* outPixels) {
    if (!h || !outPixels) return 1;
    auto* rt = static_cast<Runtime*>(h);
    TextureDesc* outTex = rt->FindTex("OUTPUT");
    if (!outTex || !outTex->tex) return 2;
    D3D11_TEXTURE2D_DESC sd{};
    sd.Width = rt->outW; sd.Height = rt->outH; sd.MipLevels = 1; sd.ArraySize = 1;
    sd.Format = DXGI_FORMAT_R8G8B8A8_UNORM; sd.SampleDesc.Count = 1;
    sd.Usage = D3D11_USAGE_STAGING; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ComPtr<ID3D11Texture2D> staging;
    if (FAILED(rt->device->CreateTexture2D(&sd, nullptr, staging.GetAddressOf()))) return 3;
    rt->ctx->CopyResource(staging.Get(), outTex->tex.Get());
    D3D11_MAPPED_SUBRESOURCE mr{};
    if (FAILED(rt->ctx->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &mr))) return 4;
    for (uint32_t y = 0; y < rt->outH; ++y)
        memcpy((char*)outPixels + (size_t)y * rt->outW * 4, (char*)mr.pData + (size_t)y * mr.RowPitch, (size_t)rt->outW * 4);
    rt->ctx->Unmap(staging.Get(), 0);
    return 0;
}

extern "C" __declspec(dllexport) void MagpieFxDestroy(void* h) { delete static_cast<Runtime*>(h); }
extern "C" __declspec(dllexport) uint32_t MagpieFxParamCount(void* h) { return h ? (uint32_t)static_cast<Runtime*>(h)->params.size() : 0; }
extern "C" __declspec(dllexport) const char* MagpieFxParamName(void* h, uint32_t i) {
    if (!h) return nullptr;
    auto* rt = static_cast<Runtime*>(h);
    return i < rt->params.size() ? rt->params[i].name.c_str() : nullptr;
}
extern "C" __declspec(dllexport) float MagpieFxParamDefault(void* h, uint32_t i) {
    if (!h) return 0;
    auto* rt = static_cast<Runtime*>(h);
    if (i >= rt->params.size()) return 0;
    return rt->params[i].isInt ? (float)rt->params[i].iDef : rt->params[i].fDef;
}

// --- In-process live window scaler (IDXGIOutputDuplication + overlay swapchain) ---
namespace {

static const char* kLiveClass = "FrameKite.MagpieFx.Overlay";

static LRESULT CALLBACK LiveWndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_NCHITTEST) return HTTRANSPARENT;
    if (msg == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
    return DefWindowProcA(hwnd, msg, wp, lp);
}

static bool RegisterLiveClass() {
    static std::atomic<bool> registered{false};
    if (registered.load()) return true;
    WNDCLASSEXA wc{};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = LiveWndProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.lpszClassName = kLiveClass;
    if (RegisterClassExA(&wc) || GetLastError() == ERROR_CLASS_ALREADY_EXISTS) {
        registered.store(true);
        return true;
    }
    return false;
}

struct LiveSession {
    std::string effectFile;
    HWND target = nullptr;
    uint32_t reqOutW = 0, reqOutH = 0;
    std::atomic<bool> stop{false};
    std::atomic<bool> active{false};
    std::atomic<uint32_t> outW{0}, outH{0};
    std::string error;
    std::thread worker;
};

static void RunLiveThread(LiveSession* s) {
    if (!RegisterLiveClass()) { s->error = "无法注册叠加层窗口类"; return; }
    HMONITOR hmon = MonitorFromWindow(s->target, MONITOR_DEFAULTTOPRIMARY);
    MONITORINFOEXA mi{};
    mi.cbSize = sizeof(mi);
    if (!GetMonitorInfoA(hmon, &mi)) { s->error = "无法读取目标显示器信息"; return; }
    const int monX = mi.rcMonitor.left, monY = mi.rcMonitor.top;
    const uint32_t monW = (uint32_t)(mi.rcMonitor.right - mi.rcMonitor.left);
    const uint32_t monH = (uint32_t)(mi.rcMonitor.bottom - mi.rcMonitor.top);
    const uint32_t dispW = s->reqOutW ? s->reqOutW : monW;
    const uint32_t dispH = s->reqOutH ? s->reqOutH : monH;

    ComPtr<ID3D11Device> dev;
    ComPtr<ID3D11DeviceContext> ctx;
    D3D_FEATURE_LEVEL fl{};
    HRESULT hr = D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
        dev.GetAddressOf(), &fl, ctx.GetAddressOf());
    if (FAILED(hr)) { s->error = "创建 D3D11 设备失败"; return; }

    ComPtr<IDXGIDevice> dxgiDev;
    if (FAILED(dev.As(&dxgiDev))) { s->error = "无法取得 DXGI 设备"; return; }
    ComPtr<IDXGIAdapter> adapter;
    if (FAILED(dxgiDev->GetAdapter(adapter.GetAddressOf()))) { s->error = "无法取得显卡适配器"; return; }
    ComPtr<IDXGIFactory2> factory;
    if (FAILED(adapter->GetParent(IID_PPV_ARGS(factory.GetAddressOf())))) { s->error = "无法取得 DXGI Factory"; return; }

    ComPtr<IDXGIOutput> matchedOutput;
    for (UINT i = 0;; ++i) {
        ComPtr<IDXGIOutput> out;
        if (FAILED(adapter->EnumOutputs(i, out.GetAddressOf()))) break;
        DXGI_OUTPUT_DESC od{};
        if (SUCCEEDED(out->GetDesc(&od)) && od.Monitor == hmon) {
            matchedOutput = out;
            break;
        }
    }
    if (!matchedOutput) { s->error = "未找到目标显示器输出"; return; }
    ComPtr<IDXGIOutput1> output1;
    if (FAILED(matchedOutput.As(&output1))) { s->error = "显卡不支持 DXGI Output1"; return; }
    ComPtr<IDXGIOutputDuplication> dup;
    hr = output1->DuplicateOutput(dev.Get(), dup.GetAddressOf());
    if (FAILED(hr)) { s->error = "启动桌面捕获失败（请确认游戏在窗口模式）"; return; }

    HWND overlay = CreateWindowExA(
        WS_EX_TOPMOST | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
        kLiveClass, "", WS_POPUP,
        monX, monY, (int)dispW, (int)dispH,
        nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    if (!overlay) { s->error = "创建输出叠加窗口失败"; return; }
    SetLayeredWindowAttributes(overlay, 0, 255, LWA_ALPHA);
    // Exclude our own overlay from Desktop Duplication (Windows 10 2004+).
    SetWindowDisplayAffinity(overlay, 0x00000011);

    void* fx = MagpieFxCreate(dev.Get(), s->effectFile.c_str());
    if (!fx) { DestroyWindow(overlay); s->error = "创建 MagpieFX 实例失败"; return; }
    if (MagpieFxCompile(fx) != 0) {
        s->error = MagpieFxError(fx);
        MagpieFxDestroy(fx);
        DestroyWindow(overlay);
        return;
    }
    auto* rt = static_cast<Runtime*>(fx);
    TextureDesc* outTexDesc = rt->FindTex("OUTPUT");
    const bool fixedTwoX = outTexDesc && !outTexDesc->widthExpr.empty() &&
                           Upper(outTexDesc->widthExpr).find("* 2") != std::string::npos;

    ComPtr<ID3D11ComputeShader> blitCs;
    {
        static const char* kBlitHlsl = R"(
Texture2D<float4> Src : register(t0);
RWTexture2D<float4> Dst : register(u0);
[numthreads(16, 16, 1)]
void main(uint3 tid : SV_DispatchThreadID) {
    uint w, h; Dst.GetDimensions(w, h);
    if (tid.x < w && tid.y < h) Dst[tid.xy] = Src[tid.xy];
}
)";
        ComPtr<ID3DBlob> csBlob, csErr;
        if (FAILED(D3DCompile(kBlitHlsl, strlen(kBlitHlsl), "blit.hlsl", nullptr, nullptr, "main", "cs_5_0",
                              D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, csBlob.GetAddressOf(), csErr.GetAddressOf())) ||
            FAILED(dev->CreateComputeShader(csBlob->GetBufferPointer(), csBlob->GetBufferSize(), nullptr, blitCs.GetAddressOf()))) {
            MagpieFxDestroy(fx);
            DestroyWindow(overlay);
            s->error = "编译捕获转换着色器失败";
            return;
        }
    }

    ComPtr<IDXGISwapChain1> swap;
    uint32_t curInW = 0, curInH = 0, curOutW = 0, curOutH = 0;
    ComPtr<ID3D11Texture2D> capTex;
    ComPtr<ID3D11ShaderResourceView> capSrv;
    DXGI_FORMAT capFmt = DXGI_FORMAT_UNKNOWN;
    bool shown = false;

    while (!s->stop.load() && IsWindow(s->target)) {
        MSG msg;
        while (PeekMessageA(&msg, overlay, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageA(&msg);
        }
        if (GetForegroundWindow() != s->target) {
            if (shown) { ShowWindow(overlay, SW_HIDE); shown = false; s->active.store(false); }
            Sleep(25);
            continue;
        }
        RECT rc{};
        if (!GetClientRect(s->target, &rc)) { Sleep(25); continue; }
        POINT tl{rc.left, rc.top};
        ClientToScreen(s->target, &tl);
        uint32_t iw = (uint32_t)std::max(0L, rc.right - rc.left);
        uint32_t ih = (uint32_t)std::max(0L, rc.bottom - rc.top);
        if (iw < 64 || ih < 64) { Sleep(25); continue; }

        uint32_t ow = fixedTwoX ? (iw * 2) : dispW;
        uint32_t oh = fixedTwoX ? (ih * 2) : dispH;
        if (iw != curInW || ih != curInH || ow != curOutW || oh != curOutH) {
            if (MagpieFxResize(fx, iw, ih, ow, oh) != 0) {
                s->error = MagpieFxError(fx);
                break;
            }
            swap.Reset();
            DXGI_SWAP_CHAIN_DESC1 scd{};
            scd.Width = ow; scd.Height = oh;
            scd.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
            scd.SampleDesc.Count = 1;
            scd.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
            scd.BufferCount = 2;
            scd.Scaling = DXGI_SCALING_STRETCH;
            scd.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
            if (FAILED(factory->CreateSwapChainForHwnd(dev.Get(), overlay, &scd, nullptr, nullptr, swap.GetAddressOf()))) {
                s->error = "创建交换链失败";
                break;
            }
            capTex.Reset();
            capSrv.Reset();
            capFmt = DXGI_FORMAT_UNKNOWN;
            curInW = iw; curInH = ih; curOutW = ow; curOutH = oh;
            s->outW.store(ow); s->outH.store(oh);
        }

        if (!shown) {
            SetWindowPos(overlay, HWND_TOPMOST, monX, monY, (int)dispW, (int)dispH,
                         SWP_NOACTIVATE | SWP_SHOWWINDOW);
            shown = true;
        }

        DXGI_OUTDUPL_FRAME_INFO fi{};
        ComPtr<IDXGIResource> res;
        hr = dup->AcquireNextFrame(16, &fi, res.GetAddressOf());
        if (hr == DXGI_ERROR_WAIT_TIMEOUT) continue;
        if (FAILED(hr)) { Sleep(10); continue; }

        ComPtr<ID3D11Texture2D> desktopTex;
        bool captured = false;
        if (SUCCEEDED(res.As(&desktopTex))) {
            D3D11_TEXTURE2D_DESC dd{};
            desktopTex->GetDesc(&dd);
            int sx = std::max(0, (int)tl.x - monX);
            int sy = std::max(0, (int)tl.y - monY);
            UINT copyW = std::min(iw, monW > (UINT)sx ? monW - (UINT)sx : 0u);
            UINT copyH = std::min(ih, monH > (UINT)sy ? monH - (UINT)sy : 0u);
            if (copyW > 0 && copyH > 0) {
                if (!capTex || capFmt != dd.Format) {
                    capTex.Reset();
                    capSrv.Reset();
                    D3D11_TEXTURE2D_DESC cd{};
                    cd.Width = iw; cd.Height = ih; cd.MipLevels = 1; cd.ArraySize = 1;
                    cd.Format = dd.Format; cd.SampleDesc.Count = 1;
                    cd.Usage = D3D11_USAGE_DEFAULT; cd.BindFlags = D3D11_BIND_SHADER_RESOURCE;
                    if (SUCCEEDED(dev->CreateTexture2D(&cd, nullptr, capTex.GetAddressOf())) &&
                        SUCCEEDED(dev->CreateShaderResourceView(capTex.Get(), nullptr, capSrv.GetAddressOf()))) {
                        capFmt = dd.Format;
                    }
                }
                if (capTex && capSrv) {
                    D3D11_BOX box{(UINT)sx, (UINT)sy, 0, (UINT)sx + copyW, (UINT)sy + copyH, 1};
                    ctx->CopySubresourceRegion(capTex.Get(), 0, 0, 0, 0, desktopTex.Get(), 0, &box);
                    ID3D11ShaderResourceView* cSrv = capSrv.Get();
                    ID3D11UnorderedAccessView* inUav = rt->FindTex("INPUT")->uav.Get();
                    UINT uavCount = (UINT)-1;
                    ctx->CSSetShaderResources(0, 1, &cSrv);
                    ctx->CSSetUnorderedAccessViews(0, 1, &inUav, &uavCount);
                    ctx->CSSetShader(blitCs.Get(), nullptr, 0);
                    ctx->Dispatch((iw + 15) / 16, (ih + 15) / 16, 1);
                    rt->ClearBindings();
                    captured = true;
                }
            }
        }
        dup->ReleaseFrame();

        if (captured && RunPassesGpu(rt) == 0) {
            ComPtr<ID3D11Texture2D> back;
            if (SUCCEEDED(swap->GetBuffer(0, IID_PPV_ARGS(back.GetAddressOf())))) {
                ctx->CopyResource(back.Get(), rt->FindTex("OUTPUT")->tex.Get());
                swap->Present(0, 0);
                s->active.store(true);
            }
        }
    }

    s->active.store(false);
    MagpieFxDestroy(fx);
    DestroyWindow(overlay);
}

} // namespace

extern "C" __declspec(dllexport) void* MagpieFxLiveStart(const char* effectFile, uint64_t targetHwnd,
                                                         uint32_t outW, uint32_t outH) {
    if (!effectFile || !targetHwnd) return nullptr;
    auto* s = new LiveSession();
    s->effectFile = effectFile;
    s->target = reinterpret_cast<HWND>(static_cast<uintptr_t>(targetHwnd));
    s->reqOutW = outW;
    s->reqOutH = outH;
    s->worker = std::thread(RunLiveThread, s);
    return s;
}

extern "C" __declspec(dllexport) void MagpieFxLiveStop(void* h) {
    if (!h) return;
    auto* s = static_cast<LiveSession*>(h);
    s->stop.store(true);
    if (s->worker.joinable()) s->worker.join();
    delete s;
}

extern "C" __declspec(dllexport) int MagpieFxLiveStatus(void* h, uint32_t* outActive,
                                                        uint32_t* outWidth, uint32_t* outHeight) {
    if (!h) return 1;
    auto* s = static_cast<LiveSession*>(h);
    if (outActive) *outActive = s->active.load() ? 1u : 0u;
    if (outWidth) *outWidth = s->outW.load();
    if (outHeight) *outHeight = s->outH.load();
    return s->error.empty() ? 0 : 2;
}

extern "C" __declspec(dllexport) const char* MagpieFxLiveError(void* h) {
    if (!h) return "null handle";
    return static_cast<LiveSession*>(h)->error.c_str();
}
