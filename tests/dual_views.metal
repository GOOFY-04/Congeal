#include <metal_stdlib>
using namespace metal;

kernel void paint_view(texture2d<float, access::write> dst [[texture(0)]],
                       uint2 px [[thread_position_in_grid]]) {
    dst.write(float4(1 + px.x + 2 * px.y, px.x, px.y, 1), px);
}

kernel void read_view(texture2d<float, access::read> src [[texture(0)]],
                      device float4 *out [[buffer(0)]],
                      uint2 px [[thread_position_in_grid]]) {
    out[px.x + 2 * px.y] = src.read(px);
}
