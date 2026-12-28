#include <metal_stdlib>
using namespace metal;

kernel void probe_swizzle(texture2d<float, access::read> source [[texture(0)]],
                          device uchar4 *result [[buffer(0)]],
                          uint i [[thread_position_in_grid]]) {
    result[i] = uchar4(round(source.read(uint2(i, 0)) * 255.0f));
}
