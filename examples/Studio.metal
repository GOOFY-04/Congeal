#include <metal_stdlib>
using namespace metal;

// GPU-only intermediate. The palette comes from an earlier blit in this command buffer.
kernel void shade(device const float4 *palette [[buffer(0)]],
                  texture2d<float, access::write> image [[texture(0)]],
                  uint2 xy [[thread_position_in_grid]]) {
    const float2 uv = float2(xy) / float2(image.get_width(), image.get_height());
    float arc = 0.5f + 0.19f * sin(uv.x * 5.0f + 0.35f);
    float band = smoothstep(arc - 0.28f, arc + 0.02f, uv.y);
    float3 color = mix(palette[0].rgb, palette[1].rgb, band);
    float glow = 1.0f - smoothstep(0.0f, 0.11f, abs(uv.y - arc));
    color = mix(color, palette[2].rgb, glow * glow);
    image.write(float4(color, 1.0f), xy);
}

struct Raster { float4 position [[position]]; };
vertex Raster fullscreen(uint index [[vertex_id]]) {
    Raster v;
    float2 p = float2(float((index << 1u) & 2u), float(index & 2u));
    v.position = float4(2.0f * p - 1.0f, 0.0f, 1.0f);
    return v;
}
fragment float4 composite(Raster in [[stage_in]],
                           texture2d<float, access::read> image [[texture(0)]]) {
    float3 c = image.read(uint2(in.position.xy)).rgb;
    return float4(sqrt(clamp(c, 0.0f, 1.0f)), 1.0f);
}
