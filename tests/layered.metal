#include <metal_stdlib>
using namespace metal;

struct RasterLayer {
    float4 position [[position]];
    uint layer [[render_target_array_index]];
    float4 color;
};

vertex RasterLayer layered_vertex(uint id [[vertex_id]], uint instance [[instance_id]]) {
    const float x = id == 1 ? 3.0f : -1.0f;
    const float y = id == 2 ? 3.0f : -1.0f;
    const float4 color = instance == 0 ? float4(1, 0, 0, 1) : float4(0, 1, 0, 1);
    return {float4(x, y, 0.5f, 1.0f), instance, color};
}

fragment float4 layered_fragment(RasterLayer in [[stage_in]]) {
    return in.color;
}
