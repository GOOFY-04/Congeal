#include <metal_stdlib>
using namespace metal;

// Four workgroups of 96 threads. Check multiple subgroups per workgroup,
// cross-lane exchange, arithmetic and vote operations in one invocation.
kernel void probe_simd32(device uint4 *out [[buffer(0)]],
                         uint gid [[thread_position_in_grid]],
                         uint lane [[thread_index_in_simdgroup]],
                         uint width [[threads_per_simdgroup]]) {
    float value = float(gid + 1);
    out[2 * gid] = uint4(width, lane, uint(simd_sum(value)), uint(simd_max(value)));
    out[2 * gid + 1] = uint4(simd_shuffle_xor(gid, ushort(17)),
                             simd_broadcast(gid, ushort(7)),
                             uint(simd_any(lane == 7)), uint(simd_all(lane < 31)));
}
