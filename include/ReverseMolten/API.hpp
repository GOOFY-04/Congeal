#pragma once
#include <cstddef>
#include <cstdint>

struct RMHandle;
using RMRef = const RMHandle *;
enum class RMOp : uint32_t {
#define RM_OP(op, val) op = val,
#include "Ops.inc"
#undef RM_OP
};
struct RMRecord {
    RMOp op;
    uint32_t slot{};
    RMRef a{}, b{};
    uint64_t args[12]{};
    double floats[6]{};
    const uint8_t *data{};
    size_t len{};
};
struct RMGraphics {
    uint32_t pixel{}, blend{}, srcRGB{1}, dstRGB{}, opRGB{}, srcAlpha{1}, dstAlpha{}, opAlpha{};
    uint32_t attributes[31][3]{}, layouts[31][3]{};
};
static_assert(sizeof(void *) == 8 && sizeof(RMRecord) == 184 && sizeof(RMGraphics) == 776,
              "ReverseMolten requires the native 64-bit ABI");

extern "C" {
const char *rm_last_error();
RMHandle *rm_device(int32_t);
const char *rm_name(RMRef);
void rm_destroy(RMHandle *);
RMHandle *rm_object(RMRef, uint32_t, uint32_t);
RMHandle *rm_buffer(RMRef, uint64_t, uint32_t, const void *);
void *rm_contents(RMRef);
RMHandle *rm_library(RMRef, const void *, size_t, uint32_t);
RMHandle *rm_function(RMRef, const char *);
RMHandle *rm_pipeline(RMRef, RMRef, RMRef, const RMGraphics *);
// With RMGraphics.pixel == 0, supply a depth format for depth-only rendering.
// RMRecord.a is the optional color texture, b is the optional depth texture.
// At least one attachment is required. args[3..6] are depth load, store,
// compare, write. floats[4] is clear depth. Zero depthFormat disables depth.
RMHandle *rm_pipeline_depth(RMRef, RMRef, RMRef, const RMGraphics *, uint32_t depthFormat);
uint32_t rm_compute_limit(RMRef, uint32_t);
RMHandle *rm_texture(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
bool rm_region(RMRef, bool, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint64_t, void *, size_t);
RMHandle *rm_sampler(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
// Zero layers selects a plain 2D texture, positive selects 2D array (including one layer).
RMHandle *rm_texture_layers(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t layers);
bool rm_region_slice(RMRef, bool, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint64_t, void *, size_t, uint32_t slice);
RMHandle *rm_sampler_compare(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t compare);
RMHandle *rm_record(RMRef, const RMRecord *, size_t);
bool rm_commit(RMRef, void (*)(void *), void *);
uint32_t rm_status(RMRef);
bool rm_wait(RMRef, bool);
}
