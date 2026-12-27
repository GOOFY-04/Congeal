// SPDX-License-Identifier: MIT
// CPU verification of an immutable, tightly packed BGRA8 readback.
// Match Pillow's RGB conversion and integer luma threshold on every pixel.
#include <stdint.h>
#include <stddef.h>

enum { BINS = 8192, CAP = 4096 };

__declspec(dllexport) int bgra_stats(const uint8_t *pixels, size_t size, unsigned width,
    unsigned height, unsigned left, unsigned top, unsigned right, unsigned bottom, uint32_t *out)
{
    if (!pixels || !out || !width || !height || width > 16384 || height > 16384 ||
        (size_t)width * height * 4 != size ||
        left >= right || right > width || top >= bottom || bottom > height)
        return 0;
    uint32_t lit = 0, count = 0, table[BINS] = {0};
    for (unsigned y = top; y < bottom; ++y) {
        const uint8_t *row = pixels + (size_t)y * width * 4;
        // 0.299 R + 0.587 G + 0.114 B rounded to the nearest 8-bit code.
        // Separating this loop lets the compiler vectorize the weighted sum
        // even while the distinct-color table is still filling.
        for (unsigned x = left; x < right; ++x) {
            const uint8_t *p = row + 4*x;
            uint32_t luma = 19595u*p[2] + 38470u*p[1] + 7471u*p[0] + 32768u;
            lit += luma >= (4u << 16);
        }
        if (count > CAP)
            continue;
        for (unsigned x = left; x < right; ++x) {
            const uint8_t *p = row + 4*x;
            uint32_t key = 1 + (p[0] | p[1] << 8 | p[2] << 16);
            unsigned slot = (key * UINT32_C(2654435761)) >> 19;
            while (table[slot] && table[slot] != key)
                slot = (slot + 1) & (BINS - 1);
            if (!table[slot]) {
                table[slot] = key;
                if (++count > CAP)
                    break;
            }
        }
    }
    out[0] = count;
    out[1] = lit;
    return 1;
}
