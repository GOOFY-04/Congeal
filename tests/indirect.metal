#include <metal_stdlib>
using namespace metal;

// GPU-written MTLDrawPrimitivesIndirectArguments and
// MTLDrawIndexedPrimitivesIndirectArguments at offsets 16 and 32.
kernel void commands(device uint *args [[buffer(0)]]) {
    // The guest reads this word back to confirm the actual compiler dialect.
    args[0] = __METAL_VERSION__;
    args[4] = 3;
    args[5] = 500000;
    args[6] = 0;
    args[7] = 0;
    args[8] = 3;
    args[9] = 500000;
    args[10] = 1;
    args[11] = uint(-1);
    args[12] = 500000;
}

struct Raster { float4 position [[position]]; };

vertex Raster tile(uint v [[vertex_id]], uint i [[instance_id]]) {
    float2 origin = float2(460 + i % 1000, 40 + i / 1000);
    float2 offset = float2(v == 1 ? 1.25f : 0.f, v == 2 ? 1.25f : 0.f);
    float2 p = (origin + offset) / float2(1920, 1080);
    return {float4(2 * p.x - 1, 1 - 2 * p.y, 0.5f, 1)};
}

fragment float4 paint() { return float4(1); }
