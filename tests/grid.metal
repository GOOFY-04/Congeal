// SPDX-License-Identifier: MIT
#include <metal_stdlib>
using namespace metal;

// The logical dimensions are visible to Metal. The workgroup partition is not.
kernel void grid_positions(device uint *out [[buffer(0)]],
                           uint3 pos [[thread_position_in_grid]],
                           uint3 grid [[threads_per_grid]]) {
    uint i = (pos.z * grid.y + pos.y) * grid.x + pos.x;
    out[i] = pos.x | (pos.y << 12) | (pos.z << 24);
}

// Observable partitioning must always keep the caller's group dimensions.
kernel void grid_groups(device uint *out [[buffer(0)]],
                        uint3 pos [[thread_position_in_grid]],
                        uint3 grid [[threads_per_grid]],
                        uint3 tid [[thread_position_in_threadgroup]],
                        uint3 group [[threadgroup_position_in_grid]],
                        uint3 size [[threads_per_threadgroup]]) {
    uint i = (pos.z * grid.y + pos.y) * grid.x + pos.x;
    out[i] = tid.x | (tid.y << 6) | (group.x << 12) | (group.y << 19)
           | (size.x << 24) | (size.y << 28);
}
