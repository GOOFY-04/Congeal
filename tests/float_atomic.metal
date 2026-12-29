#include <metal_stdlib>
using namespace metal;

// Each lane owns a separate word. Observe the returned expected value
// even when the operands differ only in bit representation.
kernel void float_compare(device atomic_float *words [[buffer(0)]],
                          device uint4 *cases [[buffer(1)]],
                          uint id [[thread_position_in_grid]]) {
    float expected = as_type<float>(cases[id].x);
    float desired = as_type<float>(cases[id].y);
    atomic_compare_exchange_weak_explicit(words + id, &expected, desired,
                                          memory_order_relaxed, memory_order_relaxed);
    cases[id].z = as_type<uint>(expected);
}

// All lanes race on a single word. After a failed compare the API
// returns the observed value in expected. Each successful lane obtains
// one distinct ticket. Bound the loop to catch a broken lowering.
kernel void float_tickets(device atomic_float *counter [[buffer(0)]],
                          device uint *tickets [[buffer(1)]],
                          uint id [[thread_position_in_grid]]) {
    float expected = 0.0f;
    for (uint i = 0; i < 2048; ++i) {
        if (atomic_compare_exchange_weak_explicit(counter, &expected, expected + 1.0f,
                                                 memory_order_relaxed, memory_order_relaxed)) {
            tickets[id] = uint(expected);
            return;
        }
    }
    tickets[id] = 0xffffffffu;
}
