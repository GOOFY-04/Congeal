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
    TextureType2DMultisample = 4,
    TextureTypeCube = 5,
    TextureTypeCubeArray = 6,
    TextureType2DMultisampleArray = 8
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
    PixelFormatRGB10A2Unorm = 90,
    PixelFormatRG32Float = 105,
    PixelFormatRGBA16Unorm = 110,
    PixelFormatRGBA16Float = 115,
    PixelFormatRGBA32Float = 125,
    PixelFormatBC1_RGBA = 130,
    PixelFormatBC1_RGBA_sRGB = 131,
    PixelFormatBC2_RGBA = 132,
    PixelFormatBC2_RGBA_sRGB = 133,
    PixelFormatBC3_RGBA = 134,
    PixelFormatBC3_RGBA_sRGB = 135,
    PixelFormatBC4_RUnorm = 140,
    PixelFormatBC4_RSnorm = 141,
    PixelFormatBC5_RGUnorm = 142,
    PixelFormatBC5_RGSnorm = 143,
    PixelFormatBC6H_RGBFloat = 150,
    PixelFormatBC6H_RGBUfloat = 151,
    PixelFormatBC7_RGBAUnorm = 152,
    PixelFormatBC7_RGBAUnorm_sRGB = 153,
    PixelFormatDepth32Float = 252,
    PixelFormatDepth32Float_Stencil8 = 260
};
enum DispatchType : UInteger { DispatchTypeSerial = 0, DispatchTypeConcurrent = 1 };
using BarrierScope = UInteger;
constexpr BarrierScope BarrierScopeBuffers = 1, BarrierScopeTextures = 2, BarrierScopeRenderTargets = 4;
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
enum BlitOption : uint32_t {
    BlitOptionNone, BlitOptionDepthFromDepthStencil, BlitOptionStencilFromDepthStencil
};
enum LoadAction : uint32_t { LoadActionDontCare, LoadActionLoad, LoadActionClear };
enum StoreAction : uint32_t {
    StoreActionDontCare, StoreActionStore, StoreActionMultisampleResolve,
    StoreActionStoreAndMultisampleResolve
};
enum MultisampleDepthResolveFilter : uint32_t {
    MultisampleDepthResolveFilterSample0, MultisampleDepthResolveFilterMin, MultisampleDepthResolveFilterMax
};
enum MultisampleStencilResolveFilter : uint32_t { MultisampleStencilResolveFilterSample0 };
enum ColorWriteMask : uint32_t {
    ColorWriteMaskNone = 0, ColorWriteMaskAlpha = 1, ColorWriteMaskBlue = 2,
    ColorWriteMaskGreen = 4, ColorWriteMaskRed = 8, ColorWriteMaskAll = 15
};
constexpr ColorWriteMask operator|(ColorWriteMask a, ColorWriteMask b) {
    return ColorWriteMask(uint32_t(a) | uint32_t(b));
}
enum TriangleFillMode : uint32_t { TriangleFillModeFill, TriangleFillModeLines };
enum DepthClipMode : uint32_t { DepthClipModeClip, DepthClipModeClamp };
enum CompareFunction : uint32_t {
    CompareFunctionNever, CompareFunctionLess, CompareFunctionEqual, CompareFunctionLessEqual,
    CompareFunctionGreater, CompareFunctionNotEqual, CompareFunctionGreaterEqual, CompareFunctionAlways
};
enum StencilOperation : uint32_t {
    StencilOperationKeep, StencilOperationZero, StencilOperationReplace, StencilOperationIncrementClamp,
    StencilOperationDecrementClamp, StencilOperationInvert, StencilOperationIncrementWrap, StencilOperationDecrementWrap
};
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
    BlendFactorOneMinusDestinationAlpha,
    BlendFactorSourceAlphaSaturated,
    BlendFactorBlendColor,
    BlendFactorOneMinusBlendColor,
    BlendFactorBlendAlpha,
    BlendFactorOneMinusBlendAlpha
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
using Resource = ResourceObject;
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
enum PipelineOption : UInteger {
    PipelineOptionNone = 0,
    PipelineOptionBindingInfo = 1,
    PipelineOptionArgumentInfo = PipelineOptionBindingInfo,
    PipelineOptionBufferTypeInfo = 2
};
constexpr PipelineOption operator|(PipelineOption a, PipelineOption b) {
    return PipelineOption(UInteger(a) | UInteger(b));
}
enum BindingAccess : UInteger {
    BindingAccessReadOnly = 0,
    BindingAccessReadWrite = 1,
    BindingAccessWriteOnly = 2
};
enum BindingType : Integer {
    BindingTypeBuffer = 0,
    BindingTypeThreadgroupMemory = 1,
    BindingTypeTexture = 2,
    BindingTypeSampler = 3
};
enum DataType : UInteger {
    DataTypeNone = 0, DataTypeStruct = 1, DataTypeArray = 2,
    DataTypeFloat = 3, DataTypeFloat2, DataTypeFloat3, DataTypeFloat4,
    DataTypeHalf = 16, DataTypeHalf2, DataTypeHalf3, DataTypeHalf4,
    DataTypeInt = 29, DataTypeInt2, DataTypeInt3, DataTypeInt4,
    DataTypeUInt = 33, DataTypeUInt2, DataTypeUInt3, DataTypeUInt4,
    DataTypeShort = 37, DataTypeShort2, DataTypeShort3, DataTypeShort4,
    DataTypeUShort = 41, DataTypeUShort2, DataTypeUShort3, DataTypeUShort4,
    DataTypeChar = 45, DataTypeChar2, DataTypeChar3, DataTypeChar4,
    DataTypeUChar = 49, DataTypeUChar2, DataTypeUChar3, DataTypeUChar4,
    DataTypeBool = 53, DataTypeBool2, DataTypeBool3, DataTypeBool4,
    DataTypeTexture = 58, DataTypeSampler = 59, DataTypePointer = 60
};
namespace detail { struct StageBindings; }
class Binding : public NS::Object {
    friend struct detail::StageBindings;
    static Binding *fromRow(const RMBinding &row);

  protected:
    NS::SharedPtr<NS::String> name_;
    RMBinding row_;
    explicit Binding(const RMBinding &row) : name_(new NS::String(row.base.name)), row_(row) {}

  public:
    NS::String *name() const { return name_.get(); }
    UInteger index() const { return row_.base.index; }
    BindingType type() const { return BindingType(row_.base.type); }
    BindingAccess access() const { return BindingAccess(row_.base.access); }
    bool isUsed() const { return row_.base.flags & 1; }
    bool isArgument() const { return row_.base.flags & 2; }
    bool isActive() const { return isUsed(); }
    bool argument() const { return isArgument(); }
    bool used() const { return isUsed(); }
};
class BufferBinding final : public Binding {
    friend class Binding;
    using Binding::Binding;

  public:
    UInteger bufferAlignment() const { return row_.alignment; }
    UInteger bufferDataSize() const { return row_.dataSize; }
    DataType bufferDataType() const { return DataType(row_.dataType); }
};
class ThreadgroupBinding final : public Binding {
    friend class Binding;
    using Binding::Binding;

  public:
    UInteger threadgroupMemoryAlignment() const { return row_.alignment; }
    UInteger threadgroupMemoryDataSize() const { return row_.dataSize; }
};
class TextureBinding final : public Binding {
    friend class Binding;
    using Binding::Binding;

  public:
    TextureType textureType() const { return TextureType(row_.textureType); }
    DataType textureDataType() const { return DataType(row_.dataType); }
    bool isDepthTexture() const { return row_.depthTexture != 0; }
    UInteger arrayLength() const { return row_.arrayLength; }
};
namespace detail {
struct StageBindings {
    NS::SharedPtr<NS::Array> bindings;
    NS::SharedPtr<NS::Array> arguments;
    StageBindings(const RMBinding *rows, size_t count);
};
} // namespace detail
class ComputePipelineReflection final : public NS::Object {
    friend class Device;
    detail::StageBindings compute_;
    ComputePipelineReflection(const RMBinding *rows, size_t count) : compute_(rows, count) {}

  public:
    NS::Array *bindings() const { return compute_.bindings.get(); }
    NS::Array *arguments() const { return compute_.arguments.get(); }
};
class RenderPipelineReflection final : public NS::Object {
    friend class Device;
    detail::StageBindings vertex_, fragment_;
    RenderPipelineReflection(const RMBinding *vs, size_t n, const RMBinding *fs, size_t m)
        : vertex_(vs, n), fragment_(fs, m) {}

  public:
    NS::Array *vertexBindings() const { return vertex_.bindings.get(); }
    NS::Array *fragmentBindings() const { return fragment_.bindings.get(); }
    NS::Array *vertexArguments() const { return vertex_.arguments.get(); }
    NS::Array *fragmentArguments() const { return fragment_.arguments.get(); }
};
using AutoreleasedComputePipelineReflection = ComputePipelineReflection *;
using AutoreleasedRenderPipelineReflection = RenderPipelineReflection *;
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
    UInteger w_ = 1, h_ = 1, mips_ = 1, layers_ = 1, samples_ = 1;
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
    void setSampleCount(UInteger n) { samples_ = n; }
    UInteger sampleCount() const { return samples_; }
    UInteger mipmapLevelCount() const { return mips_; }
    StorageMode storageMode() const { return mode_; }
    TextureUsage usage() const { return usage_; }
};
class Texture final : public ResourceObject {
    PixelFormat format_;
    TextureType type_;
    UInteger w_, h_, levels_, layers_, samples_;
    StorageMode mode_;
    TextureUsage usage_;
    NS::SharedPtr<Texture> parent_;
    UInteger parentLevel_{}, parentSlice_{};
    void transfer(bool, void *, UInteger, Region, UInteger, UInteger, UInteger);

  public:
    Texture(RMHandle *h, const TextureDescriptor &d)
        : ResourceObject(h), format_(d.pixelFormat()), type_(d.textureType()), w_(d.width()),
          h_(d.height()), levels_(d.mipmapLevelCount()), layers_(d.arrayLength()),
          samples_(d.sampleCount()), mode_(d.storageMode()), usage_(d.usage()) {}
    PixelFormat pixelFormat() const { return format_; }
    TextureType textureType() const { return type_; }
    UInteger arrayLength() const { return layers_; }
    UInteger width() const { return w_; }
    UInteger height() const { return h_; }
    UInteger depth() const { return 1; }
    UInteger sampleCount() const { return samples_; }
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
inline constexpr UInteger BufferLayoutStrideDynamic = std::numeric_limits<UInteger>::max();
inline constexpr UInteger AttributeStrideStatic = std::numeric_limits<UInteger>::max();
class VertexBufferLayoutDescriptor {
    friend class Device;
    uint32_t stride_{}, step_{1}, rate_{1};

  public:
    void setStride(UInteger v) {
        if (v == UINT32_MAX)
            throw std::out_of_range("reserved vertex stride");
        stride_ = v == BufferLayoutStrideDynamic ? UINT32_MAX : detail::small(v);
    }
    UInteger stride() const { return stride_ == UINT32_MAX ? BufferLayoutStrideDynamic : stride_; }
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
class StencilDescriptor final : public detail::Descriptor<StencilDescriptor> {
    friend class DepthStencilDescriptor;
    friend class DepthStencilState;
    struct Fields {
        CompareFunction compare = CompareFunctionAlways;
        StencilOperation fail{}, depthFail{}, pass{};
        uint32_t read = UINT32_MAX, write = UINT32_MAX;
    } fields_;

  public:
    void setStencilCompareFunction(CompareFunction f) { fields_.compare = f; }
    CompareFunction stencilCompareFunction() const { return fields_.compare; }
    void setStencilFailureOperation(StencilOperation op) { fields_.fail = op; }
    StencilOperation stencilFailureOperation() const { return fields_.fail; }
    void setDepthFailureOperation(StencilOperation op) { fields_.depthFail = op; }
    StencilOperation depthFailureOperation() const { return fields_.depthFail; }
    void setDepthStencilPassOperation(StencilOperation op) { fields_.pass = op; }
    StencilOperation depthStencilPassOperation() const { return fields_.pass; }
    void setReadMask(uint32_t mask) { fields_.read = mask; }
    uint32_t readMask() const { return fields_.read; }
    void setWriteMask(uint32_t mask) { fields_.write = mask; }
    uint32_t writeMask() const { return fields_.write; }
};
class DepthStencilDescriptor final : public detail::Descriptor<DepthStencilDescriptor> {
    NS::SharedPtr<StencilDescriptor> front_, back_;
    CompareFunction compare_ = CompareFunctionAlways;
    bool write_ = false;
    static NS::SharedPtr<StencilDescriptor> copyFace(const StencilDescriptor *f) {
        if (!f) return {};
        auto result = NS::TransferPtr(new StencilDescriptor);
        result->fields_ = f->fields_;
        return result;
    }

  public:
    void setDepthCompareFunction(CompareFunction f) { compare_ = f; }
    CompareFunction depthCompareFunction() const { return compare_; }
    void setDepthWriteEnabled(bool b) { write_ = b; }
    bool isDepthWriteEnabled() const { return write_; }
    void setFrontFaceStencil(const StencilDescriptor *f) { front_ = copyFace(f); }
    void setBackFaceStencil(const StencilDescriptor *f) { back_ = copyFace(f); }
    StencilDescriptor *frontFaceStencil() const { return front_.get(); }
    StencilDescriptor *backFaceStencil() const { return back_.get(); }
};
class Device;
class DepthStencilState final : public NS::Object {
    friend class Device;
    friend class RenderCommandEncoder;
    NS::SharedPtr<Device> device_;
    std::array<uint32_t, 8> words_{};
    DepthStencilState(Device *, const DepthStencilDescriptor *);

  public:
    Device *device() const { return device_.get(); }
};
class RenderPipelineDescriptor final : public detail::Descriptor<RenderPipelineDescriptor> {
    friend class Device;
    NS::SharedPtr<Function> vs_, fs_;
    PixelFormat depth_ = PixelFormatInvalid, stencil_ = PixelFormatInvalid;
    NS::SharedPtr<VertexDescriptor> vd_;
    UInteger samples_ = 1;
    bool alphaCoverage_{}, alphaOne_{};
    detail::Table<RenderPipelineColorAttachmentDescriptor, 8> colors_;

  public:
    void setRasterSampleCount(UInteger n) { samples_ = n; }
    UInteger rasterSampleCount() const { return samples_; }
    void setSampleCount(UInteger n) { setRasterSampleCount(n); }
    UInteger sampleCount() const { return rasterSampleCount(); }
    void setAlphaToCoverageEnabled(bool value) { alphaCoverage_ = value; }
    bool isAlphaToCoverageEnabled() const { return alphaCoverage_; }
    void setAlphaToOneEnabled(bool value) { alphaOne_ = value; }
    bool isAlphaToOneEnabled() const { return alphaOne_; }
    void setDepthAttachmentPixelFormat(PixelFormat f) { depth_ = f; }
    void setStencilAttachmentPixelFormat(PixelFormat f) { stencil_ = f; }
    PixelFormat depthAttachmentPixelFormat() const { return depth_; }
    PixelFormat stencilAttachmentPixelFormat() const { return stencil_; }
    void setVertexFunction(Function *f) { vs_ = NS::RetainPtr(f); }
    void setFragmentFunction(Function *f) { fs_ = NS::RetainPtr(f); }
    void setVertexDescriptor(VertexDescriptor *v) { vd_ = NS::RetainPtr(v); }
    auto *colorAttachments() { return &colors_; }
};
class RenderPassAttachmentDescriptor {
    friend class CommandBuffer;
    NS::SharedPtr<Texture> texture_, resolve_;
    UInteger resolveLevel_{}, resolveSlice_{};
    LoadAction load_ = LoadActionDontCare;
    StoreAction store_ = StoreActionStore;
    UInteger level_{}, slice_{};

  public:
    void setResolveTexture(Texture *t) { resolve_ = NS::RetainPtr(t); }
    Texture *resolveTexture() const { return resolve_.get(); }
    void setResolveLevel(UInteger value) { resolveLevel_ = value; }
    UInteger resolveLevel() const { return resolveLevel_; }
    void setResolveSlice(UInteger value) { resolveSlice_ = value; }
    UInteger resolveSlice() const { return resolveSlice_; }
    void setResolveDepthPlane(UInteger plane) {
        if (plane) throw std::out_of_range("3D resolve attachments unsupported");
    }
    UInteger resolveDepthPlane() const { return 0; }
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
    LoadAction loadAction() const { return load_; }
    StoreAction storeAction() const { return store_; }
};
class RenderPassColorAttachmentDescriptor : public RenderPassAttachmentDescriptor {
    friend class CommandBuffer;
    ClearColor clear_;

  public:
    void setClearColor(ClearColor c) { clear_ = c; }
    ClearColor clearColor() const { return clear_; }
};
class RenderPassDepthAttachmentDescriptor : public RenderPassAttachmentDescriptor {
    double clear_ = 1.0;
    MultisampleDepthResolveFilter filter_{};

  public:
    void setDepthResolveFilter(MultisampleDepthResolveFilter mode) { filter_ = mode; }
    MultisampleDepthResolveFilter depthResolveFilter() const { return filter_; }
    void setClearDepth(double value) { clear_ = value; }
    double clearDepth() const { return clear_; }
};
class RenderPassStencilAttachmentDescriptor : public RenderPassAttachmentDescriptor {
    uint32_t clear_{};

  public:
    void setStencilResolveFilter(MultisampleStencilResolveFilter mode) {
        if (mode != MultisampleStencilResolveFilterSample0)
            throw std::invalid_argument("only sample zero stencil resolve is available");
    }
    MultisampleStencilResolveFilter stencilResolveFilter() const { return MultisampleStencilResolveFilterSample0; }
    void setClearStencil(uint32_t value) { clear_ = value; }
    uint32_t clearStencil() const { return clear_; }
};
class RenderPassDescriptor final : public detail::Descriptor<RenderPassDescriptor> {
    detail::Table<RenderPassColorAttachmentDescriptor, 8> colors_;
    RenderPassDepthAttachmentDescriptor depth_;
    RenderPassStencilAttachmentDescriptor stencil_;
    UInteger layers_ = 1;

  public:
    auto *depthAttachment() { return &depth_; }
    auto *stencilAttachment() { return &stencil_; }
    UInteger renderTargetArrayLength() const { return layers_; }
    void setRenderTargetArrayLength(UInteger layers) { layers_ = layers; }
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
    bool supportsBCTextureCompression() const { return rm_device_bc_textures(native()); }
    bool supportsTextureSampleCount(UInteger count) const {
        return count <= UINT32_MAX && rm_supports_texture_sample_count(native(), uint32_t(count));
    }
    Library *newLibrary(const NS::String *path, NS::Error **error);
    Library *newLibrary(const NS::String *source, const CompileOptions *options, NS::Error **error);
    Library *newLibraryFromBytes(const void *data, size_t size, NS::Error **error);
    ComputePipelineState *newComputePipelineState(const Function *, NS::Error **error);
    ComputePipelineState *newComputePipelineState(const Function *, PipelineOption,
                                                   AutoreleasedComputePipelineReflection *, NS::Error **);
    RenderPipelineState *newRenderPipelineState(const RenderPipelineDescriptor *, NS::Error **error);
    RenderPipelineState *newRenderPipelineState(const RenderPipelineDescriptor *, PipelineOption,
                                                 AutoreleasedRenderPipelineReflection *, NS::Error **);
    Buffer *newBuffer(UInteger length, ResourceOptions opts);
    Buffer *newBuffer(const void *data, UInteger length, ResourceOptions opts);
    Texture *newTexture(const TextureDescriptor *);
    SamplerState *newSamplerState(const SamplerDescriptor *);
    DepthStencilState *newDepthStencilState(const DepthStencilDescriptor *d) {
        return new DepthStencilState(this, d);
    }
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
