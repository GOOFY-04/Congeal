// Same MSL and byte-level oracle for the Windows C++ and Darwin ARM64 paths.
// Six full-color tiles, one line raster and one normalized constant blend.
#pragma once
enum { tile = 64, rasterWidth = tile*4, rasterHeight = tile*2, rasterBytes = rasterWidth*rasterHeight*4 };
static const char rasterSource[] =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "vertex float4 raster_pos(uint id [[vertex_id]]) {\n"
    "  uint i = id % 3;\n"
    "  float x = i == 1 ? 3.f : -1.f, y = i == 2 ? 3.f : -1.f;\n"
    "  if (id >= 6) { x = (i == 1 ? .75f : -.75f); y = (i == 2 ? .75f : -.75f); }\n"
    "  return float4(x,y,id >= 3 && id < 6 ? 1.5f : .5f,1.f); }\n"
    "fragment float4 raster_white() { return float4(1.f); }\n";

enum RasterState { resetState, writeDepth, writeStencil, testStencil };
typedef struct {
    unsigned at, first;
    float r, g, b, a;
    enum RasterState state;
    unsigned front, back;
} RasterAction;

static const RasterAction rasterActions[] = {
    {0, 0, 1,0,0,1, resetState, 0,0},
    {0, 3, 1,1,1,1, resetState, 0,0}, // z > w, clipped
    {1, 3, 0,1,0,1, resetState, 0,0}, // z > w, clamped
    {2, 6, 0,0,1,1, resetState, 0,0}, // wireframe
    {3, 0, .25f,.5f,.75f,.125f, resetState, 0,0},
    {4, 0, 1,0,1,1, writeDepth, 0,0},
    {4, 0, 1,1,1,1, writeDepth, 0,0}, // same depth fails Less
    {5, 0, 0,0,0,1, writeStencil, 5,9}, // front writes low nibble
    {5, 0, 0,1,1,1, testStencil, 0xa5,0xa5},
    {5, 0, 1,1,1,1, testStencil, 5,5}, // high nibble differs
    {6, 0, 0,0,0,1, writeStencil, 5,9}, // back writes low nibble
    {6, 0, 1,1,0,1, testStencil, 0x39,0x39}, // back reads only low nibble
    {6, 0, 1,1,1,1, testStencil, 0x35,0x35},
    {7, 0, 1,1,1,1, resetState, 0,0}
};

static int rasterCheck(const unsigned *pixels) {
    // RGBA8, little endian. An extra draw must fail in each of tiles 0, 4, 5, 6.
    static const unsigned expected[] = {
        0xff0000ffu, 0xff00ff00u, 0xffff0000u, 0x20bf8040u,
        0xffff00ffu, 0xffffff00u, 0xff00ffffu, 0xffffffffu
    };
    unsigned lines = 0;
    for (unsigned y = 0; y != rasterHeight; ++y) {
        for (unsigned x = 0; x != rasterWidth; ++x) {
            unsigned i = x/tile + 4*(y/tile), p = pixels[x + y*rasterWidth];
            if (i == 2) {
                if (p == 0) continue;
                if ((x%tile == 16 && y == 36) || p != expected[i]) return 212;
                ++lines;
            } else if (i == 3) {
                for (unsigned shift = 0; shift < 32; shift += 8) {
                    int delta = (int)((p >> shift) & 255) - (int)((expected[i] >> shift) & 255);
                    if (delta < -1 || delta > 1) return 213;
                }
            } else if (p != expected[i]) {
                return 210 + (int)i;
            }
        }
    }
    // Permit backend-specific diamond-exit rules, reject both no draw and solid fill.
    return lines >= 80 && lines <= 240 ? 0 : 218;
}
