#include <metal_stdlib>
using namespace metal;

// Both branches share the same index. Some compilers select an array base.
using Bank = array<texture2d<float>, 4>;
kernel void shared_index(Bank left [[texture(0)]], Bank right [[texture(4)]],
                         array<sampler, 2> filters [[sampler(0)]],
                         device float4 *out [[buffer(0)]], uint i [[thread_position_in_grid]]) {
    auto img = (i & 4) ? left[i & 3] : right[i & 3];
    out[i] = img.sample(filters[i & 1], float2(0.5f), level(0));
}

kernel void fallback_filter(texture2d<float> image [[texture(0)]],
                            array<sampler, 2> filters [[sampler(0)]],
                            device float4 *out [[buffer(0)]], uint i [[thread_position_in_grid]]) {
    constexpr sampler fallback(filter::nearest);
    auto selected = (i & 2) ? filters[i & 1] : fallback;
    out[i] = image.sample(selected, float2(0.5f), level(0));
}
