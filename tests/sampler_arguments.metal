#include <metal_stdlib>
using namespace metal;

struct BufferTable {
    device uint *words [[id(0)]];
    device uint *result [[id(1)]];
};

kernel void pointer_table(constant BufferTable &table [[buffer(0)]],
                          uint lane [[thread_position_in_grid]]) {
    table.result[lane] = table.words[lane] * 17u + lane;
}

struct FilterTable {
    array<sampler, 2> filters [[id(3)]];
};

kernel void sample_table(texture2d<float> input [[texture(2)]],
                         constant FilterTable &table [[buffer(1)]],
                         device float4 *output [[buffer(0)]],
                         uint lane [[thread_position_in_grid]]) {
    output[lane] = input.sample(table.filters[lane & 1], float2(0.5), level(0));
}
