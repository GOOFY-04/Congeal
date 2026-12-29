#include <metal_stdlib>
#include <metal_simdgroup_matrix>
using namespace metal;

// Each 32-lane SIMD group owns a pair of padded 8 x 8 matrices.
// Read the second transposed. Store to an offset, leaving guard
// words on both sides of each row.
kernel void tiled_product(device const float *left [[buffer(0)]],
                          device const float *right [[buffer(1)]],
                          device float *result [[buffer(2)]],
                          uint id [[threadgroup_position_in_grid]]) {
    simdgroup_float8x8 a, b, d;
    simdgroup_float8x8 bias = make_filled_simdgroup_matrix<float, 8, 8>(2.0f);
    simdgroup_load(a, left + id * 96, 12, ulong2(2, 0));
    simdgroup_load(b, right + id * 96, 12, ulong2(1, 0), true);
    simdgroup_multiply_accumulate(d, a, b, bias);
    simdgroup_store(d, result + id * 96, 12, ulong2(3, 0));
}
