#include <metal_stdlib>
using namespace metal;

kernel void read_tail(texture2d<float> image [[texture(0)]],
                      device float4 *out [[buffer(0)]],
                      uint levelIndex [[thread_position_in_grid]]) {
    constexpr sampler nearest(coord::normalized, filter::nearest, mip_filter::nearest);
    out[levelIndex] = image.sample(nearest, float2(0.5f), level(float(levelIndex)));
}
