#pragma once
// Identical shader source and integer oracle for the C++ and ARM64 Objective-C entry points.
static const char concurrentSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "kernel void generate_values(device uint *dst [[buffer(0)]], constant uint &seed [[buffer(1)]], "
    "uint i [[thread_position_in_grid]]) { dst[i] = (i + seed) * (seed + 3u); }\n"
    "kernel void join_values(device const uint *a [[buffer(0)]], device const uint *b [[buffer(1)]], "
    "device uint *dst [[buffer(2)]], uint i [[thread_position_in_grid]]) "
    "{ dst[i] = a[i] + 7u * b[255u - i]; }\n";

static int concurrentCheck(const unsigned *out) {
    for (unsigned pass = 0; pass < 3; ++pass) {
        unsigned x = 2 * pass + 1, y = x + 1;
        for (unsigned i = 0; i < 256; ++i) {
            unsigned expected = (i + x) * (x + 3) + 7 * (255 - i + y) * (y + 3);
            if (out[256 * pass + i] != expected) return 171 + (int)pass;
        }
    }
    return 0;
}
