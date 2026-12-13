#include <metal_stdlib>
using namespace metal;

// Independent compiler probes. No application assets or shader code.
using Images = array<texture2d<float>, 4>;
using Cubes = array<texturecube<float>, 2>;
using Filters = array<sampler, 2>;

kernel void single(texture2d<float> img [[texture(0)]],
                   sampler s [[sampler(0)]], device float4 *out [[buffer(0)]]) {
    out[0] = img.sample(s, float2(0.5f), level(0));
}

kernel void indexed(Images img [[texture(0)]], sampler s [[sampler(0)]],
                    device float4 *out [[buffer(0)]], uint i [[thread_position_in_grid]]) {
    out[i] = img[i & 3].sample(s, float2(0.5f), level(0));
}

kernel void combined(Images img [[texture(0)]], Cubes env [[texture(4)]],
                     Filters s [[sampler(0)]], device float4 *out [[buffer(0)]],
                     uint i [[thread_position_in_grid]]) {
    auto filter = s[i & 1];
    auto light = env[(i >> 1) & 1].sample(filter, float3(1,0,0), level(0));
    out[i] = img[i & 3].sample(filter, float2(0.5f), level(0)) + light;
}

kernel void selected(Images img [[texture(0)]], texture2d<float> other [[texture(4)]],
                     Filters s [[sampler(0)]], device float4 *out [[buffer(0)]],
                     uint i [[thread_position_in_grid]]) {
    auto source = (i & 4) ? img[i & 3] : other;
    out[i] = source.sample(s[i & 1], float2(0.5f), level(0));
}

kernel void selected_color(Images img [[texture(0)]], texture2d<float> other [[texture(4)]],
                           Filters s [[sampler(0)]], device float4 *out [[buffer(0)]],
                           uint i [[thread_position_in_grid]]) {
    auto filter = s[i & 1];
    if (i & 4)
        out[i] = img[i & 3].sample(filter, float2(0.5f), level(0));
    else
        out[i] = other.sample(filter, float2(0.5f), level(0));
}

kernel void selected_index(Images img [[texture(0)]], Filters s [[sampler(0)]],
                           device float4 *out [[buffer(0)]], uint i [[thread_position_in_grid]]) {
    auto source = (i & 4) ? img[i & 3] : img[0];
    out[i] = source.sample(s[i & 1], float2(0.5f), level(0));
}

kernel void shadows(array<depth2d<float>, 2> maps [[texture(0)]], sampler s [[sampler(0)]],
                    device float *out [[buffer(0)]], uint i [[thread_position_in_grid]]) {
    out[i] = maps[i & 1].sample_compare(s, float2(0.5f), 0.25f, level(0));
}

struct Resources {
    array<texture2d<float>, 4> img [[id(0)]];
    sampler s [[id(4)]];
};

kernel void argument_buffer(constant Resources &table [[buffer(1)]],
                            device float4 *out [[buffer(0)]], uint i [[thread_position_in_grid]]) {
    out[i] = table.img[i & 3].sample(table.s, float2(0.5f), level(0));
}
