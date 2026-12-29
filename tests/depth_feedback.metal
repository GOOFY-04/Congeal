#include <metal_stdlib>
using namespace metal;

vertex float4 depth_quad(uint index [[vertex_id]]) {
    return float4(index == 1 ? 3.f : -1.f, index == 2 ? 3.f : -1.f, 0.5f, 1.f);
}

fragment float4 sample_depth(float4 pos [[position]], depth2d<float> depth [[texture(0)]]) {
    return float4(depth.read(uint2(pos.xy)), 0.f, 1.f, 1.f);
}
