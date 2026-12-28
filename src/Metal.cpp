#include <Metal/Metal.hpp>
#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <climits>
#include <cstring>

namespace MTL {
namespace {
template <class T, class Fn> T *attempt(NS::Error **error, Fn create) {
    if (error)
        *error = nullptr;
    try {
        return create();
    } catch (const std::exception &e) {
        if (!error)
            throw;
        *error = NS::autorelease(new NS::Error(e.what()));
        return nullptr;
    }
}
RMRef raw(ResourceObject *obj) { return obj ? obj->native() : nullptr; }
// A cube's arrayLength counts cubes, while Metal's slice indices count faces.
UInteger faces(TextureType type) {
    switch (type) {
    case TextureType2D:
    case TextureType2DArray:
    case TextureType2DMultisample:
    case TextureType2DMultisampleArray:
        return 1;
    case TextureTypeCube:
    case TextureTypeCubeArray:
        return 6;
    default:
        throw std::invalid_argument("unsupported texture type");
    }
}
void checkShape(TextureType type, UInteger layers, UInteger width, UInteger height) {
    if (!layers || ((type == TextureType2D || type == TextureType2DMultisample ||
                     type == TextureTypeCube) && layers != 1))
        throw std::invalid_argument("invalid texture array length");
    if (faces(type) == 6 && width != height)
        throw std::invalid_argument("cube faces must be square");
    detail::small(layers);
    detail::small(layers * faces(type));
}
void checkRange(NS::Range range, UInteger total) {
    if (!range.length || range.location >= total || range.length > total - range.location)
        throw std::out_of_range("texture view subresource range");
}
// One texel in a linear pixel format or one 4x4 block in a BC format.
uint64_t unitBytes(PixelFormat format) {
    switch (format) {
    case PixelFormatR8Unorm:
        return 1;
    case PixelFormatR16Unorm:
    case PixelFormatR16Float:
    case PixelFormatRG8Unorm:
        return 2;
    case PixelFormatR32Float:
    case PixelFormatRG16Float:
    case PixelFormatRGBA8Unorm:
    case PixelFormatRGBA8Unorm_sRGB:
    case PixelFormatBGRA8Unorm:
    case PixelFormatBGRA8Unorm_sRGB:
    case PixelFormatRGB10A2Unorm:
        return 4;
    case PixelFormatBC1_RGBA:
    case PixelFormatBC1_RGBA_sRGB:
    case PixelFormatBC4_RUnorm:
    case PixelFormatBC4_RSnorm:
    case PixelFormatRG32Float:
    case PixelFormatRGBA16Unorm:
    case PixelFormatRGBA16Float:
        return 8;
    case PixelFormatBC2_RGBA:
    case PixelFormatBC2_RGBA_sRGB:
    case PixelFormatBC3_RGBA:
    case PixelFormatBC3_RGBA_sRGB:
    case PixelFormatBC5_RGUnorm:
    case PixelFormatBC5_RGSnorm:
    case PixelFormatBC6H_RGBFloat:
    case PixelFormatBC6H_RGBUfloat:
    case PixelFormatBC7_RGBAUnorm:
    case PixelFormatBC7_RGBAUnorm_sRGB:
    case PixelFormatRGBA32Float:
        return 16;
    default:
        throw std::invalid_argument("texture host layout unsupported");
    }
}
void checkTextureFormat(PixelFormat f) {
    if (f != PixelFormatDepth32Float && f != PixelFormatDepth32Float_Stencil8)
        unitBytes(f);
}
void args(RMRecord &r, std::initializer_list<uint64_t> values) {
    std::copy(values.begin(), values.end(), r.args);
}
} // namespace
Device *CreateSystemDefaultDevice() { return new Device(rm_device(-1)); }
Device *CreateDeviceAtIndex(uint32_t i) {
    if (i > INT32_MAX)
        throw std::out_of_range("device index");
    return new Device(rm_device(int32_t(i)));
}
Library *Device::newLibrary(const NS::String *path, NS::Error **error) {
    return attempt<Library>(error, [&]() {
        if (!path)
            throw std::invalid_argument("library path missing");
        std::ifstream in(std::filesystem::u8path(path->utf8String()), std::ios::binary | std::ios::ate);
        if (!in)
            throw std::runtime_error(std::string("Cannot open ") + path->utf8String());
        auto n = in.tellg();
        if (n <= 0)
            throw std::runtime_error("Metal library empty or unreadable");
        std::vector<uint8_t> bytes(static_cast<size_t>(n));
        in.seekg(0);
        if (!in.read(reinterpret_cast<char *>(bytes.data()),
                     static_cast<std::streamsize>(bytes.size())))
            throw std::runtime_error("short library read");
        return new Library(rm_library(native(), bytes.data(), bytes.size(), 0));
    });
}
Library *Device::newLibrary(const NS::String *source, const CompileOptions *options,
                            NS::Error **error) {
    return attempt<Library>(error, [&]() {
        if (!source)
            throw std::invalid_argument("source missing");
        return new Library(rm_library(native(), source->utf8String(),
                                      source->lengthOfBytes(NS::UTF8StringEncoding),
                                      options && !options->fastMathEnabled() ? 2 : 1));
    });
}
Library *Device::newLibraryFromBytes(const void *bytes, size_t n, NS::Error **error) {
    return attempt<Library>(error, [&]() { return new Library(rm_library(native(), bytes, n, 0)); });
}
NS::Array *Library::functionNames() const {
    const int32_t size = rm_library_names(native(), nullptr, 0);
    if (size < 0)
        throw std::runtime_error(rm_last_error());
    std::vector<uint8_t> bytes(size);
    if (rm_library_names(native(), bytes.data(), bytes.size()) != size)
        throw std::runtime_error("inconsistent library function names");
    std::vector<NS::SharedPtr<NS::Object>> items;
    for (auto start = bytes.begin(); start != bytes.end();) {
        auto end = std::find(start, bytes.end(), 0);
        if (end == bytes.end() || end == start)
            throw std::runtime_error("invalid library function name");
        items.emplace_back(NS::TransferPtr<NS::Object>(new NS::String(std::string(start, end))));
        start = end + 1;
    }
    return NS::autorelease(new NS::Array(std::move(items)));
}
Function *Library::newFunction(const NS::String *name) {
    if (!name)
        return nullptr;
    auto h = rm_function(native(), name->utf8String());
    return h ? new Function(h) : nullptr;
}
Binding *Binding::fromRow(const RMBinding &row) {
    switch (row.base.type) {
    case BindingTypeBuffer:
        return new BufferBinding(row);
    case BindingTypeThreadgroupMemory:
        return new ThreadgroupBinding(row);
    case BindingTypeTexture:
        return new TextureBinding(row);
    default:
        return new Binding(row);
    }
}

detail::StageBindings::StageBindings(const RMBinding *rows, size_t count) {
    std::vector<NS::SharedPtr<NS::Object>> all, args;
    all.reserve(count);
    for (size_t i = 0; i < count; ++i) {
        all.emplace_back(Binding::fromRow(rows[i]));
        if (rows[i].base.flags & 2)
            args.push_back(all.back());
    }
    bindings = NS::TransferPtr(new NS::Array(std::move(all)));
    arguments = args.size() == count ? bindings : NS::TransferPtr(new NS::Array(std::move(args)));
}

namespace {
void validateOptions(PipelineOption options) {
    if (UInteger(options) & ~UInteger(PipelineOptionBindingInfo | PipelineOptionBufferTypeInfo))
        throw std::invalid_argument("unsupported pipeline options");
}
constexpr size_t maxBindings = 1024;
} // namespace

ComputePipelineState *Device::newComputePipelineState(const Function *kernel, NS::Error **error) {
    return newComputePipelineState(kernel, PipelineOptionNone, nullptr, error);
}
ComputePipelineState *Device::newComputePipelineState(const Function *kernel, PipelineOption options,
                                                      ComputePipelineReflection **reflection, NS::Error **error) {
    if (reflection)
        *reflection = nullptr;
    return attempt<ComputePipelineState>(error, [&]() {
        validateOptions(options);
        if (!kernel)
            throw std::invalid_argument("compute entry missing");
        auto state = NS::TransferPtr(new ComputePipelineState(rm_pipeline(native(), kernel->native(), nullptr, nullptr)));
        if (reflection && options) {
            std::vector<RMBinding> rows(maxBindings);
            auto count = rm_reflect_compute(kernel->native(), rows.data(), rows.size());
            if (count < 0)
                throw std::runtime_error(rm_last_error());
            *reflection = NS::autorelease(new ComputePipelineReflection(rows.data(), count));
        }
        state->retain();
        return state.get();
    });
}
RenderPipelineState *Device::newRenderPipelineState(const RenderPipelineDescriptor *d,
                                                    NS::Error **error) {
    return newRenderPipelineState(d, PipelineOptionNone, nullptr, error);
}
RenderPipelineState *Device::newRenderPipelineState(const RenderPipelineDescriptor *d, PipelineOption options,
                                                    RenderPipelineReflection **reflection, NS::Error **error) {
    if (reflection)
        *reflection = nullptr;
    return attempt<RenderPipelineState>(error, [&]() {
        validateOptions(options);
        if (!d || !d->vs_)
            throw std::invalid_argument("vertex entry missing");
        RMGraphics g{};
        std::array<RMColorAttachment, 8> colors{};
        for (size_t i = 0; i < colors.size(); ++i)
            colors[i] = d->colors_.entries[i].state_;
        if (d->vd_) {
            for (unsigned i = 0; i < 31; ++i) {
                const auto &a = *d->vd_->attributes()->object(i);
                const auto &l = *d->vd_->layouts()->object(i);
                g.attributes[i][0] = a.format_;
                g.attributes[i][1] = a.off_;
                g.attributes[i][2] = a.binding_;
                g.layouts[i][0] = l.stride_;
                g.layouts[i][1] = l.step_;
                g.layouts[i][2] = l.rate_;
            }
        }
        auto vertex = raw(d->vs_.get()), fragment = raw(d->fs_.get());
        auto state = NS::TransferPtr(new RenderPipelineState(
            rm_pipeline_mrt(native(), vertex, fragment, &g, d->depth_, d->stencil_,
                            detail::small(d->samples_), (d->alphaCoverage_ ? 2u : 0u) |
                            (d->alphaOne_ ? 4u : 0u), colors.data())));
        if (reflection && options) {
            std::vector<RMBinding> v(maxBindings), f(maxBindings);
            uint32_t m = 0;
            auto n = rm_reflect_render(native(), vertex, fragment, &g, v.data(), f.data(), maxBindings, &m);
            if (n < 0)
                throw std::runtime_error(rm_last_error());
            *reflection = NS::autorelease(new RenderPipelineReflection(v.data(), n, f.data(), m));
        }
        state->retain();
        return state.get();
    });
}
Buffer *Device::newBuffer(UInteger length, ResourceOptions opts) {
    return newBuffer(nullptr, length, opts);
}
Buffer *Device::newBuffer(const void *data, UInteger length, ResourceOptions opts) {
    if (opts != ResourceStorageModeShared && opts != ResourceStorageModePrivate)
        throw std::invalid_argument("unsupported buffer options");
    auto mode = opts == ResourceStorageModeShared ? StorageModeShared : StorageModePrivate;
    return new Buffer(rm_buffer(native(), length, mode, data), length, mode);
}
TextureDescriptor *TextureDescriptor::texture2DDescriptor(PixelFormat fmt, UInteger w, UInteger h,
                                                          bool mipmapped) {
    auto d = NS::autorelease(new TextureDescriptor);
    d->format_ = fmt;
    d->w_ = w;
    d->h_ = h;
    if (mipmapped)
        for (auto n = std::max(w, h); n > 1; n >>= 1)
            ++d->mips_;
    return d;
}
TextureDescriptor *TextureDescriptor::textureCubeDescriptor(PixelFormat fmt, UInteger size, bool mipmapped) {
    if (!size)
        throw std::invalid_argument("empty cube texture");
    auto d = texture2DDescriptor(fmt, size, size, mipmapped);
    d->setTextureType(TextureTypeCube);
    return d;
}
Texture *Device::newTexture(const TextureDescriptor *d) {
    if (!d)
        throw std::invalid_argument("missing texture descriptor");
    checkTextureFormat(d->pixelFormat());
    checkShape(d->textureType(), d->arrayLength(), d->width(), d->height());
    return new Texture(rm_texture_with_samples(native(), d->pixelFormat(), detail::small(d->width()),
                                               detail::small(d->height()), d->usage(), d->storageMode(),
                                               detail::small(d->mipmapLevelCount()), detail::small(d->arrayLength()),
                                               d->textureType(), detail::small(d->sampleCount())),
                       *d);
}
Texture *Texture::newTextureView(PixelFormat format) {
    return newTextureView(format, type_, {0, levels_}, {0, layers_ * faces(type_)});
}
Texture *Texture::newTextureView(PixelFormat format, TextureType type, NS::Range levels,
                                 NS::Range slices) {
    checkTextureFormat(format);
    checkRange(levels, levels_);
    checkRange(slices, layers_ * faces(type_));
    if (levels.location >= 32)
        throw std::out_of_range("texture view mip level");
    if (slices.length % faces(type))
        throw std::invalid_argument("cube view needs six faces per cube");
    auto layers = slices.length / faces(type);
    auto width = std::max<UInteger>(1, w_ >> levels.location);
    auto height = std::max<UInteger>(1, h_ >> levels.location);
    checkShape(type, layers, width, height);
    if ((type == TextureType2DMultisample || type == TextureType2DMultisampleArray) != (samples_ > 1))
        throw std::invalid_argument("texture view sample count must match its parent");
    TextureDescriptor desc;
    desc.setSampleCount(samples_);
    desc.setPixelFormat(format);
    desc.setTextureType(type);
    desc.setArrayLength(layers);
    desc.setWidth(width);
    desc.setHeight(height);
    desc.setMipmapLevelCount(levels.length);
    desc.setStorageMode(mode_);
    desc.setUsage(usage_);
    auto view = new Texture(rm_texture_view(native(), format, type, detail::small(levels.location),
                                             detail::small(levels.length), detail::small(slices.location),
                                             detail::small(slices.length)), desc);
    view->parent_ = NS::RetainPtr(this);
    view->parentLevel_ = levels.location;
    view->parentSlice_ = slices.location;
    return view;
}
void Texture::transfer(bool write, void *data, UInteger pitch, Region r, UInteger level,
                       UInteger slice, UInteger image) {
    if (mode_ != StorageModeShared && mode_ != StorageModeManaged)
        throw std::invalid_argument("use a blit encoder for private textures");
    auto w = detail::small(r.size.width), h = detail::small(r.size.height);
    const auto unit = unitBytes(format_);
    const bool bc = format_ >= PixelFormatBC1_RGBA && format_ <= PixelFormatBC7_RGBAUnorm_sRGB;
    const uint64_t row = unit * (bc ? (uint64_t(w) + 3) / 4 : w);
    const uint32_t rows = bc ? h / 4 + (h % 4 != 0) : h;
    if (level >= levels_ || level >= 32)
        throw std::out_of_range("texture mip level");
    if (slice >= layers_ * faces(type_))
        throw std::out_of_range("texture slice");
    auto width = std::max<UInteger>(1, w_ >> level), height = std::max<UInteger>(1, h_ >> level);
    if (r.origin.x > width || r.origin.y > height || w > width - r.origin.x || h > height - r.origin.y)
        throw std::out_of_range("texture region outside mip level");
    if (bc && (r.origin.x % 4 || r.origin.y % 4 || (w % 4 && r.origin.x + w != width) ||
               (h % 4 && r.origin.y + h != height)))
        throw std::invalid_argument("unaligned compressed texture region");
    if (!data || !w || !h || level >= levels_ || r.size.depth != 1 || r.origin.z != 0 || pitch < row ||
        pitch > (SIZE_MAX - row) / std::max(1u, rows - 1))
        throw std::invalid_argument("invalid 2D texture transfer");
    auto n = pitch * (rows - 1) + row;
    if (image && image < n)
        throw std::invalid_argument("texture image stride too small");
    // Rust's writable slice requires initialized bytes. Preserve caller-owned
    // padding between rows by reading into a tightly packed scratch image.
    std::vector<uint8_t> scratch;
    if (!write) {
        scratch.resize(row * rows);
        n = scratch.size();
    }
    if (!rm_region_slice(native(), write, detail::small(level), detail::small(r.origin.x),
                         detail::small(r.origin.y), w, h, write ? pitch : row, write ? data : scratch.data(),
                         n, detail::small(slice)))
        throw std::runtime_error(rm_last_error());
    if (!write)
        for (uint32_t y = 0; y < rows; ++y)
            std::memcpy(static_cast<uint8_t *>(data) + y * pitch, scratch.data() + y * row, row);
}
SamplerState *Device::newSamplerState(const SamplerDescriptor *d) {
    if (!d)
        throw std::invalid_argument("missing sampler descriptor");
    return new SamplerState(rm_sampler_ex(native(), d->min_, d->mag_, d->mip_, d->s_, d->t_,
                                          d->r_, 0, d->anisotropy_, d->normalized_,
                                          d->lodMin_, d->lodMax_, 0));
}

struct CommandBuffer::Impl {
    explicit Impl(CommandQueue *q) : queue(NS::RetainPtr(q)) {}
    NS::SharedPtr<CommandQueue> queue;
    std::unique_ptr<RMHandle, decltype(&rm_destroy)> cmd{nullptr, rm_destroy};
    std::vector<RMRecord> records;
    std::vector<std::unique_ptr<uint8_t[]>> inlineData;
    std::vector<NS::SharedPtr<ResourceObject>> resources;
    std::vector<Handler> handlers;
    NS::SharedPtr<NS::Error> refusal;
    uint64_t current{}, sequence{};
    bool sealed{};
    void idle() const {
        if (sealed || current)
            throw std::logic_error("command buffer already committed or encoder still open");
    }
};
CommandBuffer *CommandQueue::commandBuffer() { return NS::autorelease(new CommandBuffer(this)); }
CommandBuffer::CommandBuffer(CommandQueue *q) : p(new Impl(q)) {}
CommandBuffer::~CommandBuffer() = default;
size_t CommandBuffer::recordedCommandCount() const { return p->records.size(); }
RMRecord &CommandBuffer::append(uint64_t token, RMOp op, ResourceObject *a, ResourceObject *b,
                                UInteger slot) {
    if (p->sealed || token != p->current)
        throw std::logic_error("inactive encoder or sealed command buffer");
    auto index = detail::small(slot);
    if (a)
        p->resources.push_back(NS::RetainPtr(a));
    if (b)
        p->resources.push_back(NS::RetainPtr(b));
    RMRecord record{};
    record.op = op;
    record.slot = index;
    record.a = raw(a);
    record.b = raw(b);
    p->records.push_back(record);
    if (op == RMOp::End)
        p->current = 0;
    return p->records.back();
}
uint64_t CommandBuffer::begin(RMOp op, ResourceObject *resource, ResourceObject *extra) {
    p->idle();
    append(0, op, resource, extra);
    return p->current = ++p->sequence;
}
BlitCommandEncoder *CommandBuffer::blitCommandEncoder() {
    return NS::autorelease(new BlitCommandEncoder(this, begin(RMOp::Blit)));
}
ComputeCommandEncoder *CommandBuffer::computeCommandEncoder() {
    return computeCommandEncoder(DispatchTypeSerial);
}
ComputeCommandEncoder *CommandBuffer::computeCommandEncoder(DispatchType type) {
    if (type != DispatchTypeSerial && type != DispatchTypeConcurrent)
        throw std::invalid_argument("invalid compute dispatch type");
    auto op = type == DispatchTypeSerial ? RMOp::Compute : RMOp::ComputeConcurrent;
    return NS::autorelease(new ComputeCommandEncoder(this, begin(op), type));
}
ComputeCommandEncoder *CommandBuffer::computeCommandEncoder(const ComputePassDescriptor *pass) {
    if (!pass)
        throw std::invalid_argument("missing compute pass descriptor");
    return computeCommandEncoder(pass->dispatchType());
}
RenderCommandEncoder *CommandBuffer::renderCommandEncoder(RenderPassDescriptor *d) {
    if (!d)
        throw std::invalid_argument("missing render pass");
    p->idle();
    auto &colors = d->colorAttachments()->entries;
    // Validate the complete pass before appending any continuation records.
    UInteger width = 0, height = 0, samples = 0;
    const auto layers = std::max<UInteger>(1, d->renderTargetArrayLength());
    auto inRange = [layers](const Texture *texture, UInteger first) {
        auto count = texture->arrayLength() * faces(texture->textureType());
        return first < count && layers <= count - first;
    };
    auto resolves = [](const RenderPassAttachmentDescriptor &c) {
        return c.storeAction() == StoreActionMultisampleResolve ||
               c.storeAction() == StoreActionStoreAndMultisampleResolve;
    };
    auto validate = [&](const RenderPassAttachmentDescriptor &c) {
        if (const auto *t = c.texture()) {
            if (samples && samples != t->sampleCount())
                throw std::invalid_argument("render attachment sample counts differ");
            samples = t->sampleCount();
            if (c.level() >= t->mipmapLevelCount() || c.level() >= 32 ||
                !inRange(t, c.slice()))
                throw std::out_of_range("render attachment subresource");
            auto w = std::max<UInteger>(1, t->width() >> c.level());
            auto h = std::max<UInteger>(1, t->height() >> c.level());
            if (width && (width != w || height != h))
                throw std::invalid_argument("render attachment dimensions differ");
            width = w;
            height = h;
            if (resolves(c)) {
                const auto *dst = c.resolveTexture();
                if (!dst || samples <= 1 || dst->sampleCount() != 1 || dst->pixelFormat() != t->pixelFormat())
                    throw std::invalid_argument("invalid multisample resolve target");
                auto level = c.resolveLevel();
                if (level >= dst->mipmapLevelCount() || level >= 32 ||
                    !inRange(dst, c.resolveSlice()))
                    throw std::out_of_range("resolve attachment subresource");
                if (std::max<UInteger>(1, dst->width() >> level) != w ||
                    std::max<UInteger>(1, dst->height() >> level) != h)
                    throw std::invalid_argument("resolve dimensions differ");
            }
        } else if (resolves(c)) {
            throw std::invalid_argument("missing multisample attachment");
        }
    };
    for (const auto &c : colors)
        validate(c);
    const auto &depth = *d->depthAttachment();
    const auto &stencil = *d->stencilAttachment();
    auto *z = depth.texture();
    validate(depth);
    if (z && (depth.level() > UINT16_MAX || depth.slice() > UINT16_MAX ||
              (z->pixelFormat() != PixelFormatDepth32Float &&
               z->pixelFormat() != PixelFormatDepth32Float_Stencil8)))
        throw std::invalid_argument("unsupported depth attachment");
    if (stencil.texture() && (stencil.texture() != z ||
        z->pixelFormat() != PixelFormatDepth32Float_Stencil8 ||
        stencil.slice() != depth.slice() || stencil.level() != depth.level()))
        throw std::invalid_argument("stencil requires the same depth-stencil subresource");
    validate(stencil);
    if (!width)
        throw std::invalid_argument("missing color or depth attachment");
    if (layers > 1)
        args(append(0, RMOp::RenderLayeredExtent, nullptr, nullptr, 0), {width, height, layers});
    auto encode = [](RMRecord &r, const RenderPassColorAttachmentDescriptor &c) {
        args(r, {c.load_, c.store_, c.level_});
        r.args[11] = c.slice_;
        r.floats[0] = c.clear_.red;
        r.floats[1] = c.clear_.green;
        r.floats[2] = c.clear_.blue;
        r.floats[3] = c.clear_.alpha;
    };
    auto resolve = [&](const RenderPassAttachmentDescriptor &c, UInteger slot, uint32_t filter) {
        if (resolves(c))
            args(append(0, RMOp::RenderResolve, c.resolveTexture(), nullptr, slot),
                 {c.resolveLevel(), c.resolveSlice(), filter});
    };
    for (size_t i = 0; i < colors.size(); ++i)
        resolve(colors[i], i, 0);
    resolve(depth, 8, depth.depthResolveFilter());
    resolve(stencil, 9, stencil.stencilResolveFilter());
    for (size_t i = 1; i < colors.size(); ++i) {
        if (auto *texture = colors[i].texture_.get()) {
            encode(append(0, RMOp::RenderColor, texture, nullptr, i), colors[i]);
        }
    }
    auto token = begin(RMOp::Render, colors[0].texture_.get(), z);
    auto &r = p->records.back();
    encode(r, colors[0]);
    if (z) {
        r.slot = uint32_t(depth.level() | (depth.slice() << 16));
        r.args[3] = depth.loadAction();
        r.args[4] = depth.storeAction();
        r.args[5] = CompareFunctionAlways;
        r.floats[4] = depth.clearDepth();
        if (stencil.texture()) {
            r.args[7] = 1;
            r.args[8] = stencil.loadAction();
            r.args[9] = stencil.storeAction();
            r.args[10] = stencil.clearStencil();
        }
    }
    return NS::autorelease(new RenderCommandEncoder(this, token));
}
void CommandBuffer::encodeWait(Event *e, uint64_t value) {
    append(0, RMOp::WaitEvent, e).args[0] = value;
}
void CommandBuffer::encodeSignal(Event *e, uint64_t value) {
    append(0, RMOp::SignalEvent, e).args[0] = value;
}
void CommandBuffer::addCompletedHandler(Handler h) {
    if (!h || p->sealed)
        throw std::logic_error("handler required before commit");
    p->handlers.push_back(std::move(h));
}
void CommandBuffer::complete(void *user) noexcept {
    auto *self = static_cast<CommandBuffer *>(user);
    // All callbacks run on the device completion thread. Never unwind across Rust.
    auto pool = NS::AutoreleasePool::alloc()->init();
    for (auto &h : self->p->handlers) {
        try {
            h(self);
        } catch (...) { /* isolate callback exceptions */
        }
    }
    self->p->handlers.clear();
    self->p->resources.clear();
    pool->release();
    self->release();
}
void CommandBuffer::commit() {
    p->idle();
    p->sealed = true;
    auto keep = NS::RetainPtr(this);
    p->cmd.reset(rm_record(p->queue->native(), p->records.data(), p->records.size()));
    p->inlineData.clear();
    if (p->cmd) {
        retain(); // Transferred to the completion callback only if accepted.
        if (rm_commit(p->cmd.get(), &CommandBuffer::complete, this))
            return;
        release();
    }
    std::string why = rm_last_error();
    p->cmd.reset();
    p->refusal = NS::TransferPtr(new NS::Error(why));
    p->resources.clear();
    p->handlers.clear();
    throw std::runtime_error(why);
}
CommandBufferStatus CommandBuffer::status() const {
    if (p->refusal)
        return CommandBufferStatusError;
    if (!p->cmd)
        return CommandBufferStatusNotEnqueued;
    return CommandBufferStatus(rm_status(p->cmd.get()));
}
static double commandTime(RMRef cmd, unsigned field) {
    uint64_t times[4]{};
    if (cmd && !rm_command_times(cmd, times))
        throw std::runtime_error(rm_last_error());
    return double(times[field]) * 1e-9;
}
double CommandBuffer::kernelStartTime() const { return commandTime(p->cmd.get(), 0); }
double CommandBuffer::kernelEndTime() const { return commandTime(p->cmd.get(), 1); }
double CommandBuffer::GPUStartTime() const { return commandTime(p->cmd.get(), 2); }
double CommandBuffer::GPUEndTime() const { return commandTime(p->cmd.get(), 3); }
NS::Error *CommandBuffer::error() const {
    if (p->refusal)
        return p->refusal.get();
    if (status() != CommandBufferStatusError)
        return nullptr;
    if (!rm_wait(p->cmd.get(), false))
        return NS::autorelease(new NS::Error(rm_last_error()));
    return nullptr;
}
void CommandBuffer::waitUntilCompleted() {
    if (!p->cmd)
        throw std::logic_error("no committed command buffer");
    if (!rm_wait(p->cmd.get(), false))
        throw std::runtime_error(rm_last_error());
}
void CommandBuffer::waitUntilScheduled() {
    if (!p->cmd)
        throw std::logic_error("no committed command buffer");
    if (!rm_wait(p->cmd.get(), true))
        throw std::runtime_error(rm_last_error());
}
void RenderCommandEncoder::setVertexBuffers(Buffer *const *buffers, const UInteger *offsets,
                                            const UInteger *strides, NS::Range range) {
    if (range.location > 31 || range.length > 31 - range.location ||
        (range.length && (!buffers || !offsets || !strides)))
        throw std::invalid_argument("invalid vertex buffer range");
    for (UInteger j = 0; j < range.length; ++j) {
        const UInteger i = range.location + j;
        const UInteger offset = buffers[j] ? offsets[j] : 0;
        if (strides[j] == AttributeStrideStatic)
            setVertexBuffer(buffers[j], offset, i);
        else
            setVertexBuffer(buffers[j], offset, strides[j], i);
    }
}
void CommandEncoder::bytes(RMOp op, const void *src, UInteger n, UInteger slot) {
    bytes(op, src, n, slot, 0);
}
void CommandEncoder::bytes(RMOp op, const void *src, UInteger n, UInteger slot, UInteger stride) {
    if (!src || !n || n > 4096)
        throw std::invalid_argument("setBytes accepts 1..4096 bytes");
    auto copy = std::make_unique<uint8_t[]>(n);
    std::memcpy(copy.get(), src, n);
    owner_->p->inlineData.push_back(std::move(copy));
    auto &r = emit(op, nullptr, nullptr, slot);
    r.args[1] = stride;
    r.data = owner_->p->inlineData.back().get();
    r.len = n;
}
void ComputeCommandEncoder::dispatch(RMOp op, Size g, Size t) {
    args(emit(op), {g.width, g.height, g.depth, t.width, t.height, t.depth});
}
void ComputeCommandEncoder::dispatchThreadgroups(Buffer *b, UInteger off, Size t) {
    args(emit(RMOp::Indirect, b), {off, t.width, t.height, t.depth});
}
void BlitCommandEncoder::copyFromBuffer(Buffer *src, UInteger from, Buffer *dst, UInteger to,
                                        UInteger n) {
    args(emit(RMOp::CopyBuffer, src, dst), {from, to, n});
}
void BlitCommandEncoder::fillBuffer(Buffer *dst, NS::Range r, uint8_t value) {
    args(emit(RMOp::Fill, dst, nullptr, value), {r.location, r.length});
}
void BlitCommandEncoder::copyFromBuffer(Buffer *src, UInteger off, UInteger row, UInteger image,
                                        Size size, Texture *dst, UInteger slice, UInteger level,
                                        Origin o) {
    copyFromBuffer(src, off, row, image, size, dst, slice, level, o, BlitOptionNone);
}
void BlitCommandEncoder::copyFromBuffer(Buffer *src, UInteger off, UInteger row, UInteger image,
                                        Size size, Texture *dst, UInteger slice, UInteger level,
                                        Origin o, BlitOption option) {
    args(emit(RMOp::Upload, src, dst),
         {off, row, image, size.width, size.height, size.depth, o.x, o.y, o.z, level, slice, option});
}
void BlitCommandEncoder::copyFromTexture(Texture *src, UInteger slice, UInteger level, Origin o,
                                         Size size, Buffer *dst, UInteger off, UInteger row,
                                         UInteger image) {
    copyFromTexture(src, slice, level, o, size, dst, off, row, image, BlitOptionNone);
}
void BlitCommandEncoder::copyFromTexture(Texture *src, UInteger slice, UInteger level, Origin o,
                                         Size size, Buffer *dst, UInteger off, UInteger row,
                                         UInteger image, BlitOption option) {
    args(emit(RMOp::Download, src, dst),
         {off, row, image, size.width, size.height, size.depth, o.x, o.y, o.z, level, slice, option});
}
void BlitCommandEncoder::copyFromTexture(Texture *src, UInteger slice, UInteger level, Origin o,
                                         Size size, Texture *dst, UInteger otherSlice,
                                         UInteger otherLevel, Origin d) {
    if (size.depth != 1)
        throw std::invalid_argument("only 2D texture copies supported");
    args(emit(RMOp::CopyTexture, src, dst),
         {o.x, o.y, o.z, level, slice, d.x, d.y, d.z, otherLevel, otherSlice, size.width, size.height});
}
namespace {
bool sameMipSize(Texture *a, UInteger i, Texture *b, UInteger j) {
    return std::max<UInteger>(1, a->width() >> i) == std::max<UInteger>(1, b->width() >> j) &&
           std::max<UInteger>(1, a->height() >> i) == std::max<UInteger>(1, b->height() >> j);
}
struct Subresource {
    Texture *root;
    UInteger slice, level;
    Subresource(Texture *tex, UInteger s, UInteger m) : root(tex), slice(s), level(m) {
        while (root->parentTexture()) {
            slice += root->parentRelativeSlice();
            level += root->parentRelativeLevel();
            root = root->parentTexture();
        }
    }
};
}
void BlitCommandEncoder::copyFromTexture(Texture *src, Texture *dst) {
    if (!src || !dst)
        throw std::invalid_argument("missing blit texture");
    UInteger m = 0, n = 0;
    if (!sameMipSize(src, 0, dst, 0)) {
        while (++m < src->mipmapLevelCount() && !sameMipSize(src, m, dst, 0)) {}
        if (m == src->mipmapLevelCount()) {
            m = 0;
            while (++n < dst->mipmapLevelCount() && !sameMipSize(src, 0, dst, n)) {}
            if (n == dst->mipmapLevelCount())
                throw std::invalid_argument("incompatible blit mip dimensions");
        }
    }
    copyFromTexture(src, 0, m, dst, 0, n,
                    std::min(src->arrayLength() * faces(src->textureType()),
                             dst->arrayLength() * faces(dst->textureType())),
                    std::min(src->mipmapLevelCount() - m, dst->mipmapLevelCount() - n));
}
void BlitCommandEncoder::copyFromTexture(Texture *src, UInteger srcSlice, UInteger srcLevel,
                                         Texture *dst, UInteger dstSlice, UInteger dstLevel,
                                         UInteger sliceCount, UInteger levelCount) {
    if (!src || !dst || src->pixelFormat() != dst->pixelFormat())
        throw std::invalid_argument("incompatible blit textures");
    checkRange({srcLevel, levelCount}, src->mipmapLevelCount());
    checkRange({dstLevel, levelCount}, dst->mipmapLevelCount());
    checkRange({srcSlice, sliceCount}, src->arrayLength() * faces(src->textureType()));
    checkRange({dstSlice, sliceCount}, dst->arrayLength() * faces(dst->textureType()));
    if (!sameMipSize(src, srcLevel, dst, dstLevel))
        throw std::invalid_argument("incompatible blit mip dimensions");
    Subresource a(src, srcSlice, srcLevel), b(dst, dstSlice, dstLevel);
    if (a.root == b.root && a.slice < b.slice + sliceCount && b.slice < a.slice + sliceCount &&
        a.level < b.level + levelCount && b.level < a.level + levelCount)
        throw std::invalid_argument("overlapping blit subresources");
    for (UInteger i = 0; i < levelCount; ++i) {
        Size extent{std::max<UInteger>(1, src->width() >> (srcLevel+i)),
                    std::max<UInteger>(1, src->height() >> (srcLevel+i)), 1};
        for (UInteger j = 0; j < sliceCount; ++j)
            copyFromTexture(src, srcSlice+j, srcLevel+i, {}, extent, dst, dstSlice+j, dstLevel+i, {});
    }
}
void BlitCommandEncoder::synchronizeResource(Texture *t) {
    if (!t || t->storageMode() != StorageModeManaged)
        throw std::invalid_argument("synchronization requires a managed texture");
    emit(RMOp::SynchronizeResource, t);
}
void BlitCommandEncoder::synchronizeTexture(Texture *t, UInteger slice, UInteger level) {
    if (!t || t->storageMode() != StorageModeManaged)
        throw std::invalid_argument("synchronization requires a managed texture");
    if (slice >= t->arrayLength() * faces(t->textureType()) || level >= t->mipmapLevelCount())
        throw std::out_of_range("managed texture slice or level");
    args(emit(RMOp::SynchronizeTexture, t), {slice, level});
}
DepthStencilState::DepthStencilState(Device *device, const DepthStencilDescriptor *d)
    : device_(NS::RetainPtr(device)) {
    if (!d || d->depthCompareFunction() > CompareFunctionAlways)
        throw std::invalid_argument("invalid depth descriptor");
    words_[0] = d->depthCompareFunction();
    words_[1] = d->isDepthWriteEnabled();
    auto face = [&](size_t at, const StencilDescriptor *s) {
        auto f = s ? s->fields_ : StencilDescriptor::Fields{};
        if (f.compare > CompareFunctionAlways || f.fail > StencilOperationDecrementWrap ||
            f.depthFail > StencilOperationDecrementWrap || f.pass > StencilOperationDecrementWrap)
            throw std::invalid_argument("invalid stencil compare or operation");
        words_[at] = uint32_t(f.compare) | (uint32_t(f.fail) << 8) |
                     (uint32_t(f.depthFail) << 16) | (uint32_t(f.pass) << 24);
        words_[at + 1] = f.read;
        words_[at + 2] = f.write;
    };
    face(2, d->frontFaceStencil());
    face(5, d->backFaceStencil());
}
void RenderCommandEncoder::setDepthStencilState(const DepthStencilState *state) {
    if (!state) {
        args(emit(RMOp::DepthState), {CompareFunctionAlways, 0});
        return;
    }
    auto &r = emit(RMOp::DepthStencil, state->device());
    std::copy(state->words_.begin(), state->words_.end(), r.args);
}
void RenderCommandEncoder::setViewports(const Viewport *views, UInteger count) {
    static_assert(sizeof(Viewport) == 48);
    if (!count || count > 16) throw std::invalid_argument("invalid viewport count");
    bytes(RMOp::Viewports, views, sizeof(Viewport) * count, 0);
}
void RenderCommandEncoder::setScissorRects(const ScissorRect *rects, UInteger count) {
    static_assert(sizeof(ScissorRect) == 32);
    if (!count || count > 16) throw std::invalid_argument("invalid scissor count");
    bytes(RMOp::Scissors, rects, sizeof(ScissorRect) * count, 0);
}
void RenderCommandEncoder::setViewport(Viewport v) {
    auto &r = emit(RMOp::Viewport);
    r.floats[0] = v.originX;
    r.floats[1] = v.originY;
    r.floats[2] = v.width;
    r.floats[3] = v.height;
    r.floats[4] = v.znear;
    r.floats[5] = v.zfar;
}
void RenderCommandEncoder::setScissorRect(ScissorRect r) {
    args(emit(RMOp::Scissor), {r.x, r.y, r.width, r.height});
}
void RenderCommandEncoder::drawPrimitives(PrimitiveType t, UInteger start, UInteger n,
                                          UInteger instances, UInteger base) {
    args(emit(RMOp::Draw, nullptr, nullptr, t), {start, n, instances, base});
}
void RenderCommandEncoder::drawIndexedPrimitives(PrimitiveType t, IndexType type, Buffer *indices,
                                                 UInteger indexOffset, Buffer *indirect, UInteger offset) {
    args(emit(RMOp::DrawIndexedIndirect, indices, indirect, t), {type, indexOffset, offset});
}
void RenderCommandEncoder::drawIndexedPrimitives(PrimitiveType t, UInteger n, IndexType type,
                                                 Buffer *indices, UInteger offset, UInteger instances,
                                                 Integer baseVertex, UInteger baseInstance) {
    if (baseVertex < INT32_MIN || baseVertex > INT32_MAX)
        throw std::out_of_range("base vertex");
    args(emit(RMOp::DrawIndexed, indices, nullptr, t),
         {n, type, offset, instances, uint32_t(baseVertex), baseInstance});
}
} // namespace MTL
