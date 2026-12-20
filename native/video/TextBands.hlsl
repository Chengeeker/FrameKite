// X/Y contain the top/bottom boundaries of the processed middle and Z is
// the interpolation time. Use the nearest real frame from *this pair* for
// protected pixels. It is on the same timeline as the middle of the frame.
// The 1.25% shoulder only affects the middle side of each boundary.
float sourceWeight(float y)
{
    if (Protection.y > 1.0) return 0.0;
    float distance = min(y - Protection.x, Protection.y - y);
    return 1.0 - smoothstep(0.0, 0.0125, distance);
}
float4 sourceText(float2 pixel)
{
    int3 p = int3(pixel, 0);
    float3 color = Protection.z <= 0.5 ? FrameA.Load(p).rgb : FrameB.Load(p).rgb;
    return float4(color, 1.0);
}
