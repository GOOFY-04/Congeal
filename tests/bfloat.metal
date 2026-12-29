#include <metal_stdlib>
#include <metal_simdgroup_matrix>
using namespace metal;

kernel void bf16_pack(device const float4 *values [[buffer(0)]],
                      device bfloat4 *result [[buffer(1)]],
                      uint i [[thread_position_in_grid]]) {
    result[i] = bfloat4(values[i]);
}

kernel void bf16_expand(device const bfloat4 *values [[buffer(0)]],
                        device float4 *result [[buffer(1)]],
                        uint i [[thread_position_in_grid]]) {
    result[i] = float4(values[i]);
}

kernel void bf16_product(device const bfloat *left [[buffer(0)]],
                         device const bfloat *right [[buffer(1)]],
                         device float *result [[buffer(2)]],
                         uint id [[threadgroup_position_in_grid]]) {
    simdgroup_bfloat8x8 a, b;
    simdgroup_float8x8 d;
    simdgroup_float8x8 bias = make_filled_simdgroup_matrix<float, 8, 8>(-0.25f);
    simdgroup_load(a, left + id * 96, 12, ulong2(2, 0));
    simdgroup_load(b, right + id * 96, 12, ulong2(1, 0), true);
    simdgroup_multiply_accumulate(d, a, b, bias);
    simdgroup_store(d, result + id * 96, 12, ulong2(3, 0));
}

// The result and the accumulator both use BF16, unlike bf16_product.
kernel void bf16_output(device const float *left [[buffer(0)]],
                        device const bfloat *right [[buffer(1)]],
                        device bfloat *result [[buffer(2)]],
                        uint id [[threadgroup_position_in_grid]]) {
    simdgroup_float8x8 a;
    simdgroup_bfloat8x8 b, c, d;
    simdgroup_load(a, left + id * 96, 12, ulong2(2, 0));
    simdgroup_load(b, right + id * 96, 12, ulong2(1, 0), true);
    simdgroup_load(c, result + id * 96, 12, ulong2(3, 0));
    simdgroup_multiply_accumulate(d, a, b, c);
    simdgroup_store(d, result + id * 96, 12, ulong2(3, 0));
}
