// One low-resolution luminance image of the already selected window.
// Sample across each cell to suppress thin moving edges and subpixel shimmer.
Texture2D<float4> source : register(t0);
SamplerState sampleLinear : register(s0);
RWTexture2D<uint> thumbnail : register(u0);

[numthreads(8, 8, 1)]
void main(uint3 tid : SV_DispatchThreadID) {
    uint width, height;
    thumbnail.GetDimensions(width, height);
    if (tid.x >= width || tid.y >= height) return;
    float2 cell = rcp(float2(width,height));
    float3 sum = 0.0;
    [unroll] for (int y=0; y<8; ++y)
        [unroll] for (int x=0; x<8; ++x)
            sum += source.SampleLevel(sampleLinear,
                    (float2(tid.xy)+(float2(x,y)+0.5)*0.125)*cell, 0).rgb;
    thumbnail[tid.xy] = (uint)round(saturate(dot(sum, float3(.2126,.7152,.0722))/64.0)*255.0);
}
