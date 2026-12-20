// The same green grid as check_fullscreen.Target, with the title supplied by Qt.
cbuffer Phase : register(b0) {
    float2 shift;
    float scale;
    float reserved;
}
Texture2D<float4> label : register(t0);

float4 vertex(uint id : SV_VertexID) : SV_Position {
    return float4(id == 2 ? 3.0 : -1.0, id == 1 ? 3.0 : -1.0, 0, 1);
}

float4 pixel(float4 pos : SV_Position) : SV_Target {
    float2 p = frac((pos.xy / scale - shift) / 120.0) * 120.0;
    float3 bg = p.y < 6 ? float3(114,235,191) :
                p.x < 32 ? float3(35,98,85) : float3(19,34,34);
    int2 xy = int2(pos.xy) - int2(448,688);
    float alpha = label.Load(int3(xy,0)).a;
    return float4(lerp(bg/255.,float3(1,1,1),alpha),1.);
}
