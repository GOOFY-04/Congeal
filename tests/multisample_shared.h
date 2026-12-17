// Shared by a freestanding Darwin client and metal-cpp. The diagonal runs
// through every pixel center. Standard 4x positions fall two on each side.
#pragma once
enum { msWidth = 64, msPixels = msWidth*msWidth, msBytes = 4*msPixels };
static const char msSource[] =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "vertex float4 ms_pos(uint id [[vertex_id]]) {\n"
    "  return float4(id == 2 ? 1.f : -1.f, id == 0 ? 1.f : -1.f, .5f, 1.f); }\n"
    "fragment float4 ms_white() { return float4(1.f); }\n";

static int msCheck(const unsigned *data) {
    for (unsigned y = 0; y < msWidth; y++) {
        for (unsigned x = 0; x < msWidth; x++) {
            unsigned i = y*msWidth + x, v = data[i];
            if (data[i+msPixels] != v) return 193;
            if (x < y && v != 0xffffffffu) return 194;
            if (x > y && v != 0) return 195;
            if (x == y && v != 0x80808080u && v != 0x7f7f7f7fu) return 196;
        }
    }
    return 0;
}
