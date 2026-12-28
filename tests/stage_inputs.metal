#include <metal_stdlib>
using namespace metal;

struct Inputs {
    float2 position [[attribute(3)]];
    float4 tint [[attribute(1)]];
};

vertex float4 with_attributes(Inputs in [[stage_in]]) {
    return float4(in.position, 0, 1) * in.tint;
}

vertex float4 position_only(uint id [[vertex_id]]) {
    return float4(id == 1 ? 3.0f : -1.0f, id == 2 ? 3.0f : -1.0f, 0, 1);
}

struct ViewportOut {
    float4 position [[position]];
    uint view [[viewport_array_index]];
};

vertex ViewportOut viewport_vertex(uint id [[vertex_id]], uint index [[instance_id]]) {
    float x = id == 1 ? 3.0f : -1.0f;
    float y = id == 2 ? 3.0f : -1.0f;
    return {float4(x, y, 0, 1), index};
}

fragment void buffer_fragment(float4 pixel [[position]], device uint *values [[buffer(0)]]) {
    uint index = uint(pixel.y) * 11u + uint(pixel.x);
    values[index] = 0x12340000u + index;
}
