#pragma once
#include <cstddef>
#include <cstdint>

struct RMHandle;
struct RMReflection {
    char name[256];
    uint32_t index, type, access, flags;
};
struct RMBinding {
    RMReflection base;
    uint64_t alignment, dataSize;
    uint32_t dataType, textureType, arrayLength, depthTexture;
};
static_assert(sizeof(RMBinding) == 304);
struct RMConstant {
    const char *name;
    uint32_t index, type;
    const uint8_t *bytes;
    size_t size;
};
static_assert(sizeof(RMReflection) == 272 && sizeof(RMConstant) == 32);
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
    // layouts[i][0] uses UINT32_MAX for Metal's dynamic vertex stride.
    uint32_t attributes[31][3]{}, layouts[31][3]{};
};
struct RMColorAttachment {
    uint32_t pixel{}, blend{}, srcRGB{1}, dstRGB{}, opRGB{}, srcAlpha{1}, dstAlpha{}, opAlpha{}, writeMask{15};
};
static_assert(sizeof(RMColorAttachment) == 36);
static_assert(sizeof(void *) == 8 && sizeof(RMRecord) == 184 && sizeof(RMGraphics) == 776,
              "ReverseMolten requires the native 64-bit ABI");

extern "C" {
const char *rm_last_error();
RMHandle *rm_device(int32_t);
const char *rm_name(RMRef);
// VkPhysicalDeviceType, e.g. 1 for integrated, 2 for discrete.
uint32_t rm_device_type(RMRef);
bool rm_supports_texture_sample_count(RMRef device, uint32_t count);
// Workgroup size X, Y, Z, shared memory bytes, maximum invocations.
uint32_t rm_device_compute_limit(RMRef, uint32_t);
bool rm_device_bc_textures(RMRef);
bool rm_device_cube_and_quad(RMRef);
bool rm_device_mac_graphics(RMRef);
bool rm_device_simd32_compute(RMRef);
bool rm_device_unified_memory(RMRef);
void rm_destroy(RMHandle *);
RMHandle *rm_object(RMRef, uint32_t, uint32_t);
bool rm_shared_event_value(RMRef, uint64_t *out);
bool rm_shared_event_signal(RMRef, uint64_t);
// 1 reached, 0 timeout or loss, -1 error.
int32_t rm_shared_event_wait(RMRef, uint64_t, uint64_t timeoutMS);
RMHandle *rm_buffer(RMRef, uint64_t, uint32_t, const void *);
bool rm_buffer_device_local(RMRef);
void *rm_contents(RMRef);
RMHandle *rm_library(RMRef, const void *, size_t, uint32_t);
// Concatenated UTF-8 function names, each NUL-terminated. Returns the byte
// count (also with a null output), or -1 without writing on failure.
int32_t rm_library_names(RMRef, uint8_t *output, size_t capacity);
RMHandle *rm_function(RMRef, const char *);
// Query 0 returns MTLFunctionType. Queries 1 and 2 write function constants
// and compute bindings, respectively. Return a count, or -1 on failure.
// Queries 3 and 4 return vertex and stage input attributes. Attribute flag
// bits 0, 1 and 2 mean active, patch data and patch control point data.
// Constant flags bit 0 means required. Binding bits 0 and 1 mean used and argument.
int32_t rm_reflect_function(RMRef, uint32_t query, RMReflection *, size_t capacity);
struct RMSamplerMember {
    uint32_t index, count;
    uint64_t offset, stride;
};
// For a sampler-only argument buffer return its number of ranges, or -1.
// sizeAlign receives encoded length and alignment. Null output queries size.
int32_t rm_sampler_layout(RMRef function, uint32_t index, uint64_t sizeAlign[2],
                          RMSamplerMember *output, size_t capacity);
uint64_t rm_sampler_gpu_id(RMRef sampler);
uint64_t rm_buffer_gpu_address(RMRef buffer);
uint64_t rm_texture_gpu_id(RMRef texture);
// Query compute bindings including layout information. Null output queries size.
int32_t rm_reflect_compute(RMRef function, RMBinding *output, size_t capacity);
// Return the vertex binding count and write the fragment count, or -1 with
// no writes on failure. Capacity applies to each non-null stage array.
// Pass null arrays to query counts, or a null fragment for vertex-only pipelines.
int32_t rm_reflect_render(RMRef device, RMRef vertex, RMRef fragment, const RMGraphics *,
                          RMBinding *vs, RMBinding *fs, size_t capacity, uint32_t *fragmentCount);
RMHandle *rm_specialize_function(RMRef, const RMConstant *, size_t count);
RMHandle *rm_pipeline(RMRef, RMRef, RMRef, const RMGraphics *);
// With RMGraphics.pixel == 0, supply a depth format for depth-only rendering.
// RMRecord.a is the optional color texture, b is the optional depth texture.
// At least one attachment is required. args[3..6] are depth load, store,
// compare, write. floats[4] is clear depth. Zero depthFormat disables depth.
RMHandle *rm_pipeline_depth(RMRef, RMRef, RMRef, const RMGraphics *, uint32_t depthFormat);
RMHandle *rm_pipeline_attachments(RMRef, RMRef, RMRef, const RMGraphics *, uint32_t depthFormat,
                                  uint32_t stencilFormat);
enum RMRasterFlags : uint32_t {
    RMDisableRasterization = 1, RMAlphaToCoverage = 2, RMAlphaToOne = 4, RMSupportICB = 8
};
RMHandle *rm_pipeline_raster(RMRef, RMRef, RMRef, const RMGraphics *, uint32_t depthFormat,
                             uint32_t stencilFormat, uint32_t samples, uint32_t flags);
// Metal color write mask for attachment zero. R=8, G=4, B=2, A=1.
RMHandle *rm_pipeline_color_mask(RMRef, RMRef, RMRef, const RMGraphics *, uint32_t depthFormat,
                                 uint32_t stencilFormat, uint32_t samples, uint32_t flags, uint32_t mask);
// Upload and Download use args[11] for the blit option (0 none, 1 depth, 2 stencil).
// All eight color slots come from colors (pixel 0 means unused). RMGraphics supplies the vertex layout.
// Precede Render with one RenderColor record per extra attachment, slot 1..7.
// For each resolving store action (2 or 3), also precede Render with one RenderResolve.
// Its slot is color 0..7, depth 8 or stencil 9. a is the single-sample destination.
// args[0..2] are destination mip level, slice and depth/stencil filter (0 for color).
// Both opcodes use a for texture, args[0..2] for load/store/level, args[11] for slice,
// and floats[0..3] for clear RGBA. Render's color slot is always zero. For Render only,
// b is depth/stencil, with level in slot bits 0..15 and slice in bits 16..31.
RMHandle *rm_pipeline_mrt(RMRef, RMRef, RMRef, const RMGraphics *, uint32_t depthFormat,
                          uint32_t stencilFormat, uint32_t samples, uint32_t flags,
                          const RMColorAttachment colors[8]);
RMHandle *rm_pipeline_compute(RMRef device, RMRef kernel, uint32_t maximum, bool multiple,
                              uint32_t x, uint32_t y, uint32_t z);
// 0 = execution width, 1 = maximum threads, 2 = static bytes, 3..5 = required dimensions.
uint32_t rm_compute_limit(RMRef, uint32_t);
RMHandle *rm_texture(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
bool rm_buffer_requirements(RMRef, uint64_t length, uint64_t options, uint64_t out[2]);
RMHandle *rm_private_heap(RMRef, uint64_t size);
RMHandle *rm_heap_buffer(RMRef heap, uint64_t offset, uint64_t length);
RMHandle *rm_heap_texture(RMRef heap, uint64_t offset, uint32_t pixel, uint32_t width,
                          uint32_t height, uint32_t usage, uint32_t levels, uint32_t layers, uint32_t kind);
RMHandle *rm_texture_swizzle(RMRef device, uint32_t pixel, uint32_t width, uint32_t height,
                            uint32_t usage, uint32_t storage, uint32_t levels, uint32_t layers,
                            uint32_t kind, uint32_t samples, uint32_t depth, uint32_t channels);
RMHandle *rm_texture_with_depth(RMRef device, uint32_t pixel, uint32_t width, uint32_t height,
                                uint32_t usage, uint32_t storage, uint32_t levels, uint32_t layers,
                                uint32_t kind, uint32_t samples, uint32_t depth);
RMHandle *rm_texture_typed(RMRef device, uint32_t pixel, uint32_t width, uint32_t height,
                           uint32_t usage, uint32_t storage, uint32_t levels, uint32_t layers, uint32_t kind);
uint64_t rm_linear_texture_alignment(RMRef device, uint32_t pixel);
RMHandle *rm_buffer_texture(RMRef buffer, uint32_t pixel, uint32_t width, uint32_t height,
                            uint32_t usage, uint64_t offset, uint64_t pitch);
// Ranges are relative to the immediate parent. Cube slices count individual faces.
// Component sources packed from least to most significant byte in R,G,B,A order.
RMHandle *rm_texture_view_swizzle(RMRef texture, uint32_t pixel, uint32_t kind,
                                  uint32_t base_level, uint32_t level_count,
                                  uint32_t base_slice, uint32_t slice_count, uint32_t channels);
RMHandle *rm_texture_view(RMRef texture, uint32_t pixel, uint32_t kind,
                          uint32_t base_level, uint32_t level_count,
                          uint32_t base_slice, uint32_t slice_count);
// Existing entry points use one sample. Types 4 and 8 need explicit sample counts.
RMHandle *rm_texture_with_samples(RMRef device, uint32_t pixel, uint32_t width, uint32_t height,
                                  uint32_t usage, uint32_t storage, uint32_t levels,
                                  uint32_t layers, uint32_t kind, uint32_t samples);
RMHandle *rm_heap_texture_with_samples(RMRef heap, uint64_t offset, uint32_t pixel, uint32_t width,
                                       uint32_t height, uint32_t usage, uint32_t levels,
                                       uint32_t layers, uint32_t kind, uint32_t samples);
bool rm_texture_requirements_with_samples(RMRef device, uint32_t pixel, uint32_t width, uint32_t height,
                                         uint32_t usage, uint32_t storage, uint32_t levels,
                                         uint32_t layers, uint32_t kind, uint32_t samples, uint64_t out[2]);
bool rm_texture_requirements(RMRef, uint32_t pixel, uint32_t width, uint32_t height,
                             uint32_t usage, uint32_t storage, uint32_t levels,
                             uint32_t layers, uint32_t kind, uint64_t out[2]);
bool rm_region(RMRef, bool, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint64_t, void *, size_t);
RMHandle *rm_sampler(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
// Zero layers selects a plain 2D texture, positive selects 2D array (including one layer).
RMHandle *rm_texture_layers(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t layers);
bool rm_region_slice(RMRef, bool, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint64_t, void *, size_t, uint32_t slice);
bool rm_region_volume(RMRef, bool, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint64_t,
                      void *, size_t, uint32_t slice, uint32_t z, uint32_t depth, uint64_t imagePitch);
RMHandle *rm_sampler_compare(RMRef, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t compare);
RMHandle *rm_sampler_ex(RMRef, uint32_t min, uint32_t mag, uint32_t mip, uint32_t s,
                        uint32_t t, uint32_t r, uint32_t compare, uint32_t anisotropy,
                        uint32_t normalized, float lodMin, float lodMax, uint32_t border);
RMHandle *rm_record(RMRef, const RMRecord *, size_t);
// Optional per-recording counts on success: draws in multi-draw calls, then those calls.
RMHandle *rm_record_profiled(RMRef, const RMRecord *, size_t, uint64_t out[2]);
// Each run length includes its head. Only DrawIndirect and DrawIndexedIndirect
// may repeat, advancing their argument offset by 16 and 20 bytes respectively.
// At most 65,536 logical records. Counts and error ordinals refer to the
// expanded stream. The caller owns both arrays for the duration of the call.
RMHandle *rm_record_runs(RMRef, const RMRecord *, size_t, const uint32_t *lengths, uint64_t out[2]);
bool rm_commit(RMRef, void (*)(void *), void *);
// Same asynchronous commit without a host callback. Still wait before reuse.
bool rm_commit_unobserved(RMRef);
uint32_t rm_status(RMRef);
// Nanoseconds on the host clock. Kernel start/end, then GPU start/end.
bool rm_command_times(RMRef, uint64_t out[4]);
bool rm_wait(RMRef, bool);
}
