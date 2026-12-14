#include <metal_stdlib>
using namespace metal;
using T = texture2d<float>;

// An array element or one of two individually bound textures.
kernel void nested(array<T, 4> ts [[texture(0)]], T a [[texture(4)]], T b [[texture(5)]],
                   sampler s [[sampler(0)]], device float4 *out [[buffer(0)]],
                   uint i [[thread_position_in_grid]]) {
    auto img = (i & 4) ? ((i & 8) ? ts[i & 3] : a) : b;
    out[i] = img.sample(s, float2(0.5f), level(0));
}

// Index bits 0..1 and 3..4 are independent of the branch bit 2.
kernel void two_arrays(array<T, 4> ts [[texture(0)]], array<T, 4> tw [[texture(4)]],
                       sampler s [[sampler(0)]], device float4 *out [[buffer(0)]],
                       uint i [[thread_position_in_grid]]) {
    auto img = (i & 4) ? ts[i & 3] : tw[(i >> 3) & 3];
    out[i] = img.sample(s, float2(0.5f), level(0));
}

// Keep a runtime-indexed array and fixed resources in the same private object.
using Image = texture2d<float>;
struct Resources {
    Image color;
    sampler filter;
    Image atlas[4];
    Image spare;
};
kernel void local_table(Image a [[texture(0)]], Image b [[texture(1)]],
                        Image c [[texture(2)]], Image d [[texture(3)]],
                        sampler s [[sampler(0)]], device float4 *out [[buffer(0)]],
                        uint i [[thread_position_in_grid]]) {
    Resources table{a, s, {c, a, d, b}, b};
    auto img = table.atlas[i & 3];
    auto uv = float2(0.5f);
    auto value = img.sample(table.filter, uv, level(0));
    auto a0 = table.color.sample(table.filter, uv, level(0));
    auto b0 = table.spare.sample(table.filter, uv, level(0));
    out[i] = (i & 4) ? value : ((i & 8) ? a0 : b0);
}
