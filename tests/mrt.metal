#include <metal_stdlib>
using namespace metal;

struct Raster {
    float4 position [[position]];
};

vertex Raster mrt_vertex(uint id [[vertex_id]]) {
    // One oversized triangle covers every sample, independent of the viewport.
    float x = id == 1 ? 3.0f : -1.0f;
    float y = id == 2 ? 3.0f : -1.0f;
    return {float4(x, y, 0.5f, 1.0f)};
}

struct Targets {
    float4 yellow [[color(0)]];
    float4 cyan [[color(1)]];
};

fragment Targets mrt_fragment() {
    return {float4(1, 1, 0, 1), float4(0, 1, 1, 1)};
}
