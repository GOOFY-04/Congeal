#pragma once
#include "Metal.hpp"
namespace MTL {
class ComputeCommandEncoder;
class BlitCommandEncoder;
class RenderCommandEncoder;
class CommandEncoder;
class ComputePassDescriptor final : public detail::Descriptor<ComputePassDescriptor> {
    DispatchType type_ = DispatchTypeSerial;

  public:
    static ComputePassDescriptor *computePassDescriptor() {
        return NS::autorelease(new ComputePassDescriptor);
    }
    DispatchType dispatchType() const { return type_; }
    void setDispatchType(DispatchType type) {
        if (type != DispatchTypeSerial && type != DispatchTypeConcurrent)
            throw std::invalid_argument("invalid compute dispatch type");
        type_ = type;
    }
};
class CommandBuffer final : public NS::Object {
  public:
    using Handler = std::function<void(CommandBuffer *)>;
    ComputeCommandEncoder *computeCommandEncoder();
    ComputeCommandEncoder *computeCommandEncoder(DispatchType);
    ComputeCommandEncoder *computeCommandEncoder(const ComputePassDescriptor *);
    BlitCommandEncoder *blitCommandEncoder();
    RenderCommandEncoder *renderCommandEncoder(RenderPassDescriptor *);
    void encodeWait(Event *, uint64_t);
    void encodeSignal(Event *, uint64_t);
    void addCompletedHandler(Handler);
    void commit();
    void waitUntilCompleted();
    void waitUntilScheduled();
    CommandBufferStatus status() const;
    double kernelStartTime() const;
    double kernelEndTime() const;
    double GPUStartTime() const;
    double GPUEndTime() const;
    NS::Error *error() const;
    size_t recordedCommandCount() const;

  private:
    friend class CommandEncoder;
    friend class CommandQueue;
    explicit CommandBuffer(CommandQueue *);
    ~CommandBuffer() override;
    struct Impl;
    std::unique_ptr<Impl> p;
    uint64_t begin(RMOp, ResourceObject *resource = nullptr, ResourceObject *extra = nullptr);
    RMRecord &append(uint64_t token, RMOp op, ResourceObject *a = nullptr, ResourceObject *b = nullptr,
                     UInteger slot = 0);
    static void complete(void *) noexcept;
};
class CommandEncoder : public NS::Object {
    NS::SharedPtr<CommandBuffer> owner_;
    uint64_t token_;

  protected:
    CommandEncoder(CommandBuffer *cb, uint64_t token) : owner_(NS::RetainPtr(cb)), token_(token) {}
    RMRecord &emit(RMOp op, ResourceObject *a = nullptr, ResourceObject *b = nullptr,
                   UInteger slot = 0) {
        return owner_->append(token_, op, a, b, slot);
    }
    void bytes(RMOp, const void *, UInteger length, UInteger slot);
    void bytes(RMOp, const void *, UInteger length, UInteger slot, UInteger stride);

  public:
    void endEncoding() { emit(RMOp::End); }
};
class ComputeCommandEncoder final : public CommandEncoder {
    friend class CommandBuffer;
    const DispatchType type_;
    ComputeCommandEncoder(CommandBuffer *owner, uint64_t token, DispatchType type)
        : CommandEncoder(owner, token), type_(type) {}
    void dispatch(RMOp op, Size grid, Size local);

  public:
    DispatchType dispatchType() const { return type_; }
    void setComputePipelineState(ComputePipelineState *p) { emit(RMOp::UseCompute, p); }
    void setBuffer(Buffer *b, UInteger off, UInteger index) {
        emit(RMOp::ComputeBuffer, b, nullptr, index).args[0] = off;
    }
    void setBufferOffset(UInteger off, UInteger index) {
        emit(RMOp::ComputeOffset, nullptr, nullptr, index).args[0] = off;
    }
    void setTexture(Texture *t, UInteger index) { emit(RMOp::ComputeTexture, t, nullptr, index); }
    void setSamplerState(SamplerState *s, UInteger index) {
        emit(RMOp::ComputeSampler, s, nullptr, index);
    }
    void setBytes(const void *src, UInteger n, UInteger index) {
        bytes(RMOp::ComputeBytes, src, n, index);
    }
    void setThreadgroupMemoryLength(UInteger n, UInteger index) {
        emit(RMOp::ThreadgroupBytes, nullptr, nullptr, index).args[0] = n;
    }
    void dispatchThreads(Size grid, Size local) { dispatch(RMOp::Threads, grid, local); }
    void dispatchThreadgroups(Size groups, Size local) { dispatch(RMOp::Groups, groups, local); }
    void dispatchThreadgroups(Buffer *indirect, UInteger offset, Size local);
    void memoryBarrier() { emit(RMOp::MemoryBarrier); }
    void memoryBarrier(BarrierScope scope) {
        if (!scope || (scope & ~(BarrierScopeBuffers | BarrierScopeTextures)))
            throw std::invalid_argument("invalid compute barrier scope");
        memoryBarrier();
    }
    void memoryBarrier(const Resource *const *resources, UInteger count) {
        if (!resources || !count || count > 4096)
            throw std::invalid_argument("invalid compute barrier list");
        for (UInteger i = 0; i < count; ++i)
            if (!dynamic_cast<const Buffer *>(resources[i]) && !dynamic_cast<const Texture *>(resources[i]))
                throw std::invalid_argument("invalid compute barrier resource");
        // The backend currently synchronizes the entire encoder, including these resources.
        memoryBarrier();
    }
    void waitForFence(Fence *f) { emit(RMOp::WaitFence, f); }
    void updateFence(Fence *f) { emit(RMOp::SignalFence, f); }
};
class BlitCommandEncoder final : public CommandEncoder {
    friend class CommandBuffer;
    using CommandEncoder::CommandEncoder;

  public:
    void copyFromBuffer(Buffer *, UInteger, Buffer *, UInteger, UInteger);
    void copyFromBuffer(Buffer *, UInteger, UInteger, UInteger, Size, Texture *, UInteger, UInteger,
                        Origin);
    void copyFromBuffer(Buffer *, UInteger, UInteger, UInteger, Size, Texture *, UInteger, UInteger,
                        Origin, BlitOption);
    void copyFromTexture(Texture *, UInteger, UInteger, Origin, Size, Buffer *, UInteger, UInteger,
                         UInteger);
    void copyFromTexture(Texture *, UInteger, UInteger, Origin, Size, Buffer *, UInteger, UInteger,
                         UInteger, BlitOption);
    void copyFromTexture(Texture *, UInteger, UInteger, Origin, Size, Texture *, UInteger, UInteger,
                         Origin);
    void copyFromTexture(Texture *src, Texture *dst);
    void copyFromTexture(Texture *src, UInteger srcSlice, UInteger srcLevel, Texture *dst,
                         UInteger dstSlice, UInteger dstLevel, UInteger sliceCount, UInteger levelCount);
    void fillBuffer(Buffer *, NS::Range, uint8_t);
    void generateMipmaps(Texture *t) { emit(RMOp::GenerateMipmaps, t); }
    void synchronizeResource(Texture *);
    void synchronizeTexture(Texture *, UInteger slice, UInteger level);
    void waitForFence(Fence *f) { emit(RMOp::WaitFence, f); }
    void updateFence(Fence *f) { emit(RMOp::SignalFence, f); }
};
class RenderCommandEncoder final : public CommandEncoder {
    friend class CommandBuffer;
    using CommandEncoder::CommandEncoder;

  public:
    void setRenderPipelineState(RenderPipelineState *p) { emit(RMOp::UseRender, p); }
    void waitForFence(Fence *f, RenderStages beforeStages) {
        emit(RMOp::WaitFence, f).args[0] = beforeStages;
    }
    void updateFence(Fence *f, RenderStages afterStages) {
        emit(RMOp::SignalFence, f).args[0] = afterStages;
    }
    void setVertexBuffer(Buffer *b, UInteger off, UInteger i) {
        emit(RMOp::VertexBuffer, b, nullptr, i).args[0] = off;
    }
    void setVertexBuffer(Buffer *b, UInteger off, UInteger stride, UInteger i) {
        auto &r = emit(RMOp::VertexBufferStride, b, nullptr, i);
        r.args[0] = off;
        r.args[1] = stride;
    }
    void setVertexBuffers(Buffer *const *buffers, const UInteger *offsets, const UInteger *strides,
                          NS::Range range);
    void setFragmentBuffer(Buffer *b, UInteger off, UInteger i) {
        emit(RMOp::FragmentBuffer, b, nullptr, i).args[0] = off;
    }
    void setVertexBufferOffset(UInteger off, UInteger i) {
        emit(RMOp::VertexOffset, nullptr, nullptr, i).args[0] = off;
    }
    void setVertexBufferOffset(UInteger off, UInteger stride, UInteger i) {
        auto &r = emit(RMOp::VertexOffsetStride, nullptr, nullptr, i);
        r.args[0] = off;
        r.args[1] = stride;
    }
    void setFragmentBufferOffset(UInteger off, UInteger i) {
        emit(RMOp::FragmentOffset, nullptr, nullptr, i).args[0] = off;
    }
    void setVertexBytes(const void *src, UInteger n, UInteger i) {
        bytes(RMOp::VertexBytes, src, n, i);
    }
    void setVertexBytes(const void *src, UInteger n, UInteger stride, UInteger i) {
        bytes(RMOp::VertexBytesStride, src, n, i, stride);
    }
    void setFragmentBytes(const void *src, UInteger n, UInteger i) {
        bytes(RMOp::FragmentBytes, src, n, i);
    }
    void setVertexTexture(Texture *t, UInteger i) { emit(RMOp::VertexTexture, t, nullptr, i); }
    void setFragmentTexture(Texture *t, UInteger i) { emit(RMOp::FragmentTexture, t, nullptr, i); }
    void setVertexSamplerState(SamplerState *s, UInteger i) {
        emit(RMOp::VertexSampler, s, nullptr, i);
    }
    void setFragmentSamplerState(SamplerState *s, UInteger i) {
        emit(RMOp::FragmentSampler, s, nullptr, i);
    }
    void setDepthStencilState(const DepthStencilState *);
    void setDepthBias(float depthBias, float slopeScale, float clamp) {
        auto &r = emit(RMOp::DepthBias);
        r.floats[0] = depthBias;
        r.floats[1] = slopeScale;
        r.floats[2] = clamp;
    }
    void setBlendColorRed(float red, float green, float blue, float alpha) {
        auto &r = emit(RMOp::BlendColor);
        r.floats[0] = red;
        r.floats[1] = green;
        r.floats[2] = blue;
        r.floats[3] = alpha;
    }
    void setTriangleFillMode(TriangleFillMode mode) { emit(RMOp::TriangleFill, nullptr, nullptr, mode); }
    void setDepthClipMode(DepthClipMode mode) { emit(RMOp::DepthClip, nullptr, nullptr, mode); }
    void setStencilReferenceValue(uint32_t value) { setStencilFrontReferenceValue(value, value); }
    void setStencilFrontReferenceValue(uint32_t front, uint32_t back) {
        auto &r = emit(RMOp::StencilReference);
        r.args[0] = front;
        r.args[1] = back;
    }
    void memoryBarrier(BarrierScope scope, RenderStages after, RenderStages before) {
        auto &r = emit(RMOp::RenderBarrier);
        r.args[0] = scope;
        r.args[1] = after;
        r.args[2] = before;
    }
    void setViewport(Viewport);
    void setViewports(const Viewport *, UInteger count);
    void setScissorRects(const ScissorRect *, UInteger count);
    void setScissorRect(ScissorRect);
    void setCullMode(CullMode c) { emit(RMOp::Cull, nullptr, nullptr, c); }
    void setFrontFacingWinding(Winding w) { emit(RMOp::Winding, nullptr, nullptr, w); }
    void drawPrimitives(PrimitiveType, UInteger vertexStart, UInteger vertexCount,
                        UInteger instanceCount = 1, UInteger baseInstance = 0);
    // Keep drawPrimitives(type, 0, count) unambiguous for integer zero.
    template <typename B, std::enable_if_t<std::is_same_v<B, Buffer>, int> = 0>
    void drawPrimitives(PrimitiveType t, B *indirect, UInteger offset) {
        emit(RMOp::DrawIndirect, indirect, nullptr, t).args[0] = offset;
    }
    void drawIndexedPrimitives(PrimitiveType, IndexType, Buffer *indices, UInteger indexOffset,
                               Buffer *indirect, UInteger offset);
    void drawIndexedPrimitives(PrimitiveType, UInteger indexCount, IndexType, Buffer *, UInteger offset,
                               UInteger instanceCount = 1, Integer baseVertex = 0,
                               UInteger baseInstance = 0);
};
} // namespace MTL
