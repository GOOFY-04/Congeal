#pragma once
#include <Foundation/Foundation.hpp>
#include <ReverseMolten/API.hpp>
#include <array>
#include <functional>
#include <initializer_list>
#include <memory>
#include <limits>
#include <type_traits>

namespace MTL {
using NS::Integer;
using NS::UInteger;
struct Size {
    UInteger width{}, height{}, depth{};
    Size() = default;
    constexpr Size(UInteger w, UInteger h, UInteger d) : width(w), height(h), depth(d) {}
    static Size Make(UInteger w, UInteger h, UInteger d) { return {w, h, d}; }
};
struct Origin {
    UInteger x{}, y{}, z{};
    Origin() = default;
    constexpr Origin(UInteger x, UInteger y, UInteger z) : x(x), y(y), z(z) {}
    static Origin Make(UInteger x, UInteger y, UInteger z) { return {x, y, z}; }
};
struct Region {
    Origin origin;
    Size size;
    Region() = default;
    Region(Origin o, Size s) : origin(o), size(s) {}
    Region(UInteger x, UInteger y, UInteger w, UInteger h) : origin{x, y, 0}, size{w, h, 1} {}
    static Region Make2D(UInteger x, UInteger y, UInteger w, UInteger h) { return {x, y, w, h}; }
};
struct ClearColor {
    double red{}, green{}, blue{}, alpha{1};
    ClearColor() = default;
    constexpr ClearColor(double r, double g, double b, double a)
        : red(r), green(g), blue(b), alpha(a) {}
    static ClearColor Make(double r, double g, double b, double a) { return {r, g, b, a}; }
};
struct Viewport {
    double originX, originY, width, height, znear, zfar;
};
struct ScissorRect {
    UInteger x, y, width, height;
};
enum ResourceOptions : UInteger { ResourceStorageModeShared = 0, ResourceStorageModePrivate = 32 };
enum StorageMode : uint32_t { StorageModeShared = 0, StorageModeManaged = 1, StorageModePrivate = 2 };
enum CommandBufferStatus : uint32_t {
    CommandBufferStatusNotEnqueued,
    CommandBufferStatusEnqueued,
    CommandBufferStatusCommitted,
    CommandBufferStatusScheduled,
    CommandBufferStatusCompleted,
    CommandBufferStatusError
};
enum TextureType : uint32_t {
    TextureType2D = 2,
    TextureType2DArray = 3,
    TextureTypeCube = 5,
    TextureTypeCubeArray = 6
};
enum TextureUsage : uint32_t {
    TextureUsageUnknown = 0,
    TextureUsageShaderRead = 1,
    TextureUsageShaderWrite = 2,
    TextureUsageRenderTarget = 4,
    TextureUsagePixelFormatView = 16
};
inline TextureUsage operator|(TextureUsage a, TextureUsage b) {
    return TextureUsage(uint32_t(a) | uint32_t(b));
}
enum PixelFormat : uint32_t {
    PixelFormatInvalid = 0,
    PixelFormatR8Unorm = 10,
    PixelFormatR16Unorm = 20,
    PixelFormatR16Float = 25,
    PixelFormatRG8Unorm = 30,
    PixelFormatR32Float = 55,
    PixelFormatRG16Float = 65,
    PixelFormatRGBA8Unorm = 70,
    PixelFormatRGBA8Unorm_sRGB = 71,
    PixelFormatBGRA8Unorm = 80,
    PixelFormatBGRA8Unorm_sRGB = 81,
    PixelFormatRG32Float = 105,
    PixelFormatRGBA16Float = 115,
    PixelFormatRGBA32Float = 125
};
using RenderStages = UInteger;
constexpr RenderStages RenderStageVertex = 1, RenderStageFragment = 2;
enum PrimitiveType : uint32_t {
    PrimitiveTypePoint,
    PrimitiveTypeLine,
    PrimitiveTypeLineStrip,
    PrimitiveTypeTriangle,
    PrimitiveTypeTriangleStrip
};
enum IndexType : uint32_t { IndexTypeUInt16, IndexTypeUInt32 };
struct DrawPrimitivesIndirectArguments {
    uint32_t vertexCount, instanceCount, vertexStart, baseInstance;
};
struct DrawIndexedPrimitivesIndirectArguments {
    uint32_t indexCount, instanceCount, indexStart;
    int32_t baseVertex;
    uint32_t baseInstance;
};
static_assert(sizeof(DrawPrimitivesIndirectArguments) == 16);
static_assert(sizeof(DrawIndexedPrimitivesIndirectArguments) == 20);
enum LoadAction : uint32_t { LoadActionDontCare, LoadActionLoad, LoadActionClear };
enum StoreAction : uint32_t { StoreActionDontCare, StoreActionStore };
enum ColorWriteMask : uint32_t {
    ColorWriteMaskNone = 0, ColorWriteMaskAlpha = 1, ColorWriteMaskBlue = 2,
    ColorWriteMaskGreen = 4, ColorWriteMaskRed = 8, ColorWriteMaskAll = 15
};
constexpr ColorWriteMask operator|(ColorWriteMask a, ColorWriteMask b) {
    return ColorWriteMask(uint32_t(a) | uint32_t(b));
}
enum CullMode : uint32_t { CullModeNone, CullModeFront, CullModeBack };
enum Winding : uint32_t { WindingClockwise, WindingCounterClockwise };
enum SamplerMinMagFilter : uint32_t { SamplerMinMagFilterNearest, SamplerMinMagFilterLinear };
enum SamplerMipFilter : uint32_t {
    SamplerMipFilterNotMipmapped,
    SamplerMipFilterNearest,
    SamplerMipFilterLinear
};
enum SamplerAddressMode : uint32_t {
    SamplerAddressModeClampToEdge,
    SamplerAddressModeMirrorClampToEdge,
    SamplerAddressModeRepeat,
    SamplerAddressModeMirrorRepeat,
    SamplerAddressModeClampToZero,
    SamplerAddressModeClampToBorderColor
};
enum BlendFactor : uint32_t {
    BlendFactorZero,
    BlendFactorOne,
    BlendFactorSourceColor,
    BlendFactorOneMinusSourceColor,
    BlendFactorSourceAlpha,
    BlendFactorOneMinusSourceAlpha,
    BlendFactorDestinationColor,
    BlendFactorOneMinusDestinationColor,
    BlendFactorDestinationAlpha,
    BlendFactorOneMinusDestinationAlpha
};
enum BlendOperation : uint32_t {
    BlendOperationAdd,
    BlendOperationSubtract,
    BlendOperationReverseSubtract,
    BlendOperationMin,
    BlendOperationMax
};
enum VertexFormat : uint32_t {
    VertexFormatInvalid = 0,
    VertexFormatUChar4Normalized = 9,
    VertexFormatHalf2 = 25,
    VertexFormatHalf3 = 26,
    VertexFormatHalf4 = 27,
    VertexFormatFloat = 28,
    VertexFormatFloat2 = 29,
    VertexFormatFloat3 = 30,
    VertexFormatFloat4 = 31
};
enum VertexStepFunction : uint32_t {
    VertexStepFunctionConstant,
    VertexStepFunctionPerVertex,
    VertexStepFunctionPerInstance
};

namespace detail {
inline uint32_t small(UInteger value) {
    if (value > UINT32_MAX)
        throw std::out_of_range("argument exceeds 32 bits");
    return uint32_t(value);
}
template <class T> struct Descriptor : NS::Object {
    static T *alloc() { return new T; }
    T *init() { return static_cast<T *>(this); }
};
template <class T, size_t N> struct Table {
    std::array<T, N> entries{};
    T *object(UInteger i) { return &entries.at(i); }
};
} // namespace detail
class ResourceObject : public NS::Object {
    RMHandle *raw_;

  protected:
    ~ResourceObject() override { rm_destroy(raw_); }

  public:
    explicit ResourceObject(RMHandle *h) : raw_(h) {
        if (!h)
            throw std::runtime_error(rm_last_error());
    }
    RMRef native() const { return raw_; }
};
class Function final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
};
class Library final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
    NS::Array *functionNames() const;
    Function *newFunction(const NS::String *name);
};
class CompileOptions final : public detail::Descriptor<CompileOptions> {
    bool fast_ = true;

  public:
    void setFastMathEnabled(bool v) { fast_ = v; }
    bool fastMathEnabled() const { return fast_; }
};
class Buffer final : public ResourceObject {
    UInteger len_;
    StorageMode mode_;

  public:
    Buffer(RMHandle *h, UInteger n, StorageMode m) : ResourceObject(h), len_(n), mode_(m) {}
    UInteger length() const { return len_; }
    StorageMode storageMode() const { return mode_; }
    void *contents() const { return rm_contents(native()); }
};
class ComputePipelineState final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
    UInteger threadExecutionWidth() const { return rm_compute_limit(native(), 0); }
    UInteger maxTotalThreadsPerThreadgroup() const { return rm_compute_limit(native(), 1); }
    UInteger staticThreadgroupMemoryLength() const { return rm_compute_limit(native(), 2); }
    Size requiredThreadsPerThreadgroup() const {
        return Size(rm_compute_limit(native(), 3), rm_compute_limit(native(), 4), rm_compute_limit(native(), 5));
    }
};
class RenderPipelineState final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
};
class SamplerState final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
};
class Event : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
};
class SharedEvent final : public Event {
  public:
    using Event::Event;
    uint64_t signaledValue() const {
        uint64_t result;
        if (!rm_shared_event_value(native(), &result))
            throw std::runtime_error(rm_last_error());
        return result;
    }
    void setSignaledValue(uint64_t value) {
        if (!rm_shared_event_signal(native(), value))
            throw std::runtime_error(rm_last_error());
    }
    bool waitUntilSignaledValue(uint64_t value, uint64_t timeoutMS) {
        auto reached = rm_shared_event_wait(native(), value, timeoutMS);
        if (reached < 0)
            throw std::runtime_error(rm_last_error());
        return reached == 1;
    }
};
class Fence final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
};
class TextureDescriptor final : public detail::Descriptor<TextureDescriptor> {
    PixelFormat format_ = PixelFormatRGBA8Unorm;
    TextureType type_ = TextureType2D;
    UInteger w_ = 1, h_ = 1, mips_ = 1, layers_ = 1;
    StorageMode mode_ = StorageModeShared;
    TextureUsage usage_ = TextureUsageShaderRead;

  public:
    static TextureDescriptor *texture2DDescriptor(PixelFormat format, UInteger w, UInteger h,
                                                  bool mipmapped);
    static TextureDescriptor *textureCubeDescriptor(PixelFormat format, UInteger size, bool mipmapped);
    void setPixelFormat(PixelFormat p) { format_ = p; }
    void setTextureType(TextureType type) { type_ = type; }
    void setArrayLength(UInteger count) { layers_ = count; }
    void setWidth(UInteger w) { w_ = w; }
    void setHeight(UInteger h) { h_ = h; }
    void setMipmapLevelCount(UInteger count) { mips_ = count; }
    void setStorageMode(StorageMode m) { mode_ = m; }
    void setUsage(TextureUsage u) { usage_ = u; }
    PixelFormat pixelFormat() const { return format_; }
    TextureType textureType() const { return type_; }
    UInteger arrayLength() const { return layers_; }
    UInteger width() const { return w_; }
    UInteger height() const { return h_; }
    UInteger depth() const { return 1; }
    UInteger sampleCount() const { return 1; }
    UInteger mipmapLevelCount() const { return mips_; }
    StorageMode storageMode() const { return mode_; }
    TextureUsage usage() const { return usage_; }
};
class Texture final : public ResourceObject {
    PixelFormat format_;
    TextureType type_;
    UInteger w_, h_, levels_, layers_;
    StorageMode mode_;
    TextureUsage usage_;
    NS::SharedPtr<Texture> parent_;
    UInteger parentLevel_{}, parentSlice_{};
    void transfer(bool, void *, UInteger, Region, UInteger, UInteger, UInteger);

  public:
    Texture(RMHandle *h, const TextureDescriptor &d)
        : ResourceObject(h), format_(d.pixelFormat()), type_(d.textureType()), w_(d.width()),
          h_(d.height()), levels_(d.mipmapLevelCount()), layers_(d.arrayLength()),
          mode_(d.storageMode()), usage_(d.usage()) {}
    PixelFormat pixelFormat() const { return format_; }
    TextureType textureType() const { return type_; }
    UInteger arrayLength() const { return layers_; }
    UInteger width() const { return w_; }
    UInteger height() const { return h_; }
    UInteger depth() const { return 1; }
    UInteger sampleCount() const { return 1; }
    UInteger mipmapLevelCount() const { return levels_; }
    StorageMode storageMode() const { return mode_; }
    TextureUsage usage() const { return usage_; }
    Texture *parentTexture() const { return parent_.get(); }
    UInteger parentRelativeLevel() const { return parentLevel_; }
    UInteger parentRelativeSlice() const { return parentSlice_; }
    Texture *newTextureView(PixelFormat);
    Texture *newTextureView(PixelFormat, TextureType, NS::Range levels, NS::Range slices);
    void replaceRegion(Region r, UInteger level, const void *data, UInteger row) {
        replaceRegion(r, level, 0, data, row, 0);
    }
    void replaceRegion(Region r, UInteger level, UInteger slice, const void *data, UInteger row,
                       UInteger image) {
        transfer(true, const_cast<void *>(data), row, r, level, slice, image);
    }
    void getBytes(void *data, UInteger row, Region r, UInteger level) {
        getBytes(data, row, 0, r, level, 0);
    }
    void getBytes(void *data, UInteger row, UInteger image, Region r, UInteger level, UInteger slice) {
        transfer(false, data, row, r, level, slice, image);
    }
};
class SamplerDescriptor final : public detail::Descriptor<SamplerDescriptor> {
    friend class Device;
    SamplerMinMagFilter min_ = SamplerMinMagFilterNearest, mag_ = SamplerMinMagFilterNearest;
    SamplerMipFilter mip_ = SamplerMipFilterNotMipmapped;
    SamplerAddressMode s_ = SamplerAddressModeClampToEdge, t_ = SamplerAddressModeClampToEdge;
    SamplerAddressMode r_ = SamplerAddressModeClampToEdge;
    uint32_t anisotropy_ = 1;
    float lodMin_ = 0, lodMax_ = 3.402823466e+38F;
    bool normalized_ = true;

  public:
    void setMinFilter(SamplerMinMagFilter v) { min_ = v; }
    void setMagFilter(SamplerMinMagFilter v) { mag_ = v; }
    void setMipFilter(SamplerMipFilter v) { mip_ = v; }
    void setSAddressMode(SamplerAddressMode v) { s_ = v; }
    void setTAddressMode(SamplerAddressMode v) { t_ = v; }
    void setRAddressMode(SamplerAddressMode v) { r_ = v; }
    void setMaxAnisotropy(UInteger v) { anisotropy_ = v > 16 ? 0 : uint32_t(v); }
    void setNormalizedCoordinates(bool v) { normalized_ = v; }
    void setLodMinClamp(float v) { lodMin_ = v; }
    void setLodMaxClamp(float v) { lodMax_ = v; }
};
class VertexAttributeDescriptor {
    friend class Device;
    uint32_t format_{}, off_{}, binding_{};

  public:
    void setFormat(VertexFormat v) { format_ = v; }
    void setOffset(UInteger v) { off_ = detail::small(v); }
    void setBufferIndex(UInteger v) { binding_ = detail::small(v); }
};
class VertexBufferLayoutDescriptor {
    friend class Device;
    uint32_t stride_{}, step_{1}, rate_{1};

  public:
    void setStride(UInteger v) { stride_ = detail::small(v); }
    void setStepFunction(VertexStepFunction v) { step_ = v; }
    void setStepRate(UInteger v) { rate_ = detail::small(v); }
};
class VertexDescriptor final : public detail::Descriptor<VertexDescriptor> {
    detail::Table<VertexAttributeDescriptor, 31> attrs_;
    detail::Table<VertexBufferLayoutDescriptor, 31> layouts_;

  public:
    static VertexDescriptor *vertexDescriptor() { return NS::autorelease(new VertexDescriptor); }
    auto *attributes() { return &attrs_; }
    auto *layouts() { return &layouts_; }
};
class RenderPipelineColorAttachmentDescriptor {
    friend class Device;
    RMColorAttachment state_;

  public:
    void setPixelFormat(PixelFormat v) { state_.pixel = v; }
    void setWriteMask(ColorWriteMask mask) { state_.writeMask = mask; }
    ColorWriteMask writeMask() const { return ColorWriteMask(state_.writeMask); }
    void setBlendingEnabled(bool v) { state_.blend = v; }
    void setSourceRGBBlendFactor(BlendFactor v) { state_.srcRGB = v; }
    void setSourceAlphaBlendFactor(BlendFactor v) { state_.srcAlpha = v; }
    void setDestinationRGBBlendFactor(BlendFactor v) { state_.dstRGB = v; }
    void setDestinationAlphaBlendFactor(BlendFactor v) { state_.dstAlpha = v; }
    void setRgbBlendOperation(BlendOperation v) { state_.opRGB = v; }
    void setRGBBlendOperation(BlendOperation v) { setRgbBlendOperation(v); }
    void setAlphaBlendOperation(BlendOperation v) { state_.opAlpha = v; }
};
class RenderPipelineDescriptor final : public detail::Descriptor<RenderPipelineDescriptor> {
    friend class Device;
    NS::SharedPtr<Function> vs_, fs_;
    NS::SharedPtr<VertexDescriptor> vd_;
    detail::Table<RenderPipelineColorAttachmentDescriptor, 8> colors_;

  public:
    void setVertexFunction(Function *f) { vs_ = NS::RetainPtr(f); }
    void setFragmentFunction(Function *f) { fs_ = NS::RetainPtr(f); }
    void setVertexDescriptor(VertexDescriptor *v) { vd_ = NS::RetainPtr(v); }
    auto *colorAttachments() { return &colors_; }
};
class RenderPassColorAttachmentDescriptor {
    friend class CommandBuffer;
    NS::SharedPtr<Texture> texture_;
    LoadAction load_ = LoadActionDontCare;
    StoreAction store_ = StoreActionStore;
    ClearColor clear_;
    UInteger level_{}, slice_{};

  public:
    void setTexture(Texture *t) { texture_ = NS::RetainPtr(t); }
    Texture *texture() const { return texture_.get(); }
    void setLevel(UInteger level) { level_ = level; }
    UInteger level() const { return level_; }
    void setSlice(UInteger slice) { slice_ = slice; }
    UInteger slice() const { return slice_; }
    void setDepthPlane(UInteger plane) {
        if (plane) throw std::out_of_range("3D render attachments unsupported");
    }
    UInteger depthPlane() const { return 0; }
    void setLoadAction(LoadAction a) { load_ = a; }
    void setStoreAction(StoreAction a) { store_ = a; }
    void setClearColor(ClearColor c) { clear_ = c; }
};
class RenderPassDescriptor final : public detail::Descriptor<RenderPassDescriptor> {
    detail::Table<RenderPassColorAttachmentDescriptor, 8> colors_;

  public:
    static RenderPassDescriptor *renderPassDescriptor() {
        return NS::autorelease(new RenderPassDescriptor);
    }
    auto *colorAttachments() { return &colors_; }
};
class CommandBuffer;
class CommandQueue final : public ResourceObject {
  public:
    using ResourceObject::ResourceObject;
    CommandBuffer *commandBuffer();
};
class Device final : public ResourceObject {
    NS::SharedPtr<NS::String> name_;

  public:
    explicit Device(RMHandle *h) : ResourceObject(h), name_(new NS::String(rm_name(h))) {}
    NS::String *name() const { return name_.get(); }
    Library *newLibrary(const NS::String *path, NS::Error **error);
    Library *newLibrary(const NS::String *source, const CompileOptions *options, NS::Error **error);
    Library *newLibraryFromBytes(const void *data, size_t size, NS::Error **error);
    ComputePipelineState *newComputePipelineState(const Function *, NS::Error **error);
    RenderPipelineState *newRenderPipelineState(const RenderPipelineDescriptor *, NS::Error **error);
    Buffer *newBuffer(UInteger length, ResourceOptions opts);
    Buffer *newBuffer(const void *data, UInteger length, ResourceOptions opts);
    Texture *newTexture(const TextureDescriptor *);
    SamplerState *newSamplerState(const SamplerDescriptor *);
    CommandQueue *newCommandQueue(UInteger maxCount = 64) {
        return new CommandQueue(rm_object(native(), 1, detail::small(maxCount)));
    }
    Fence *newFence() { return new Fence(rm_object(native(), 2, 0)); }
    Event *newEvent() { return new Event(rm_object(native(), 3, 0)); }
    SharedEvent *newSharedEvent() { return new SharedEvent(rm_object(native(), 4, 0)); }
};
Device *CreateSystemDefaultDevice();
Device *CreateDeviceAtIndex(uint32_t);
} // namespace MTL
#include "Command.hpp"
