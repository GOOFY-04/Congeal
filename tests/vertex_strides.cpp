// Exercise the public C++ API with a single pipeline and padded vertex streams.
#include <Metal/Metal.hpp>
#include <algorithm>
#include <cstdio>
#include <stdexcept>
#include <string>

namespace {
using namespace MTL;

constexpr auto source = R"(
#include <metal_stdlib>
using namespace metal;
struct In { float2 p [[attribute(2)]]; };
struct Out { float4 p [[position]]; float k [[user(locn0)]]; };
vertex Out tile(In v [[stage_in]], uint j [[instance_id]]) {
    return {float4(v.p.x * .5 - .5 + float(j), v.p.y, 0, 1), float(j)};
}
fragment float4 shade(Out in [[stage_in]]) {
    return float4(1, in.k, 1, float(in.p.y < 16));
}
)";

void strip(float *p, unsigned pitch, unsigned index) {
    for (unsigned i = 0; i < 4; ++i) {
        p[i*pitch] = (i & 1) ? 1.f : -1.f;
        p[i*pitch+1] = 1.f - index * .5f - ((i & 2) ? .375f : 0.f);
    }
}

template <class T> NS::SharedPtr<T> take(T *p) {
    if (!p) throw std::runtime_error("missing Metal object");
    return NS::TransferPtr(p);
}

void check(Device *dev) {
    auto lib = take(dev->newLibrary(NS::String::string(source), nullptr, nullptr));
    auto vs = take(lib->newFunction(NS::String::string("tile")));
    auto fs = take(lib->newFunction(NS::String::string("shade")));
    auto vd = VertexDescriptor::vertexDescriptor();
    vd->attributes()->object(2)->setFormat(VertexFormatFloat2);
    vd->attributes()->object(2)->setBufferIndex(1);
    auto layout = vd->layouts()->object(1);
    layout->setStride(BufferLayoutStrideDynamic);
    try {
        layout->setStride(UINT32_MAX);
        throw std::runtime_error("reserved stride accepted");
    } catch (const std::out_of_range &) {}
    if (layout->stride() != BufferLayoutStrideDynamic) throw std::runtime_error("lost stride sentinel");

    auto pd = take(RenderPipelineDescriptor::alloc()->init());
    pd->setVertexDescriptor(vd);
    pd->setVertexFunction(vs.get());
    pd->setFragmentFunction(fs.get());
    pd->colorAttachments()->object(0)->setPixelFormat(PixelFormatBGRA8Unorm);
    auto pipeline = take(dev->newRenderPipelineState(pd.get(), nullptr));
    layout->setStride(8);

    auto td = TextureDescriptor::texture2DDescriptor(PixelFormatBGRA8Unorm, 64, 32, false);
    td->setUsage(TextureUsageRenderTarget);
    td->setStorageMode(StorageModePrivate);
    auto color = take(dev->newTexture(td));
    auto result = take(dev->newBuffer(8192, ResourceStorageModeShared));
    auto queue = take(dev->newCommandQueue());
    auto cb = queue->commandBuffer();
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    auto attachment = pass->colorAttachments()->object(0);
    attachment->setTexture(color.get());
    attachment->setLoadAction(LoadActionClear);
    attachment->setClearColor({1, 1, 0, 1});
    attachment->setStoreAction(StoreActionStore);
    auto enc = cb->renderCommandEncoder(pass);
    enc->setRenderPipelineState(pipeline.get());
    auto draw = [&] { enc->drawPrimitives(PrimitiveTypeTriangleStrip, 0, 4, 2); };
    {
        float data[64], xy[20];
        std::fill_n(data, 64, 9.f);
        std::fill_n(xy, 20, 9.f);
        strip(data+4, 3, 0);
        strip(data+16, 4, 1);
        strip(xy, 5, 2);
        strip(data+32, 6, 3);
        auto b = take(dev->newBuffer(data, sizeof(data), ResourceStorageModeShared));
        enc->setVertexBuffer(b.get(), 16, 12, 1);
        draw();
        enc->setVertexBufferOffset(64, 16, 1);
        draw();
        enc->setVertexBytes(xy, sizeof(xy), 20, 1);
        std::fill_n(xy, 20, -7.f);
        draw();
        Buffer *buffers[] = {nullptr, b.get()};
        const UInteger offsets[] = {0, 128}, strides[] = {AttributeStrideStatic, 24};
        const auto before = cb->recordedCommandCount();
        enc->setVertexBuffers(nullptr, nullptr, nullptr, {31, 0});
        for (NS::Range r : {NS::Range(30, 2), NS::Range(UINT64_MAX, 2), NS::Range(1, UINT64_MAX)}) {
            try {
                enc->setVertexBuffers(buffers, offsets, strides, r);
                throw std::runtime_error("invalid range accepted");
            } catch (const std::invalid_argument &) {}
        }
        if (before != cb->recordedCommandCount()) throw std::runtime_error("partial range recorded");
        enc->setVertexBuffers(buffers, offsets, strides, {0, 2});
        draw();
    }
    enc->endEncoding();
    auto blit = cb->blitCommandEncoder();
    blit->copyFromTexture(color.get(), 0, 0, {0,0,0}, {64,32,1}, result.get(), 0, 256, 0);
    blit->endEncoding();
    cb->commit();
    cb->waitUntilCompleted();
    auto pixels = static_cast<const uint8_t *>(result->contents());
    for (unsigned i = 0; i < 2048; ++i) {
        const bool clear = (i / 64) % 8 >= 6;
        auto p = pixels + i*4;
        if (p[0] != (clear ? 0 : 255) || p[1] != (clear || i % 64 >= 32 ? 255 : 0)
            || p[2] != 255 || p[3] != (clear || i < 1024 ? 255 : 0))
            throw std::runtime_error("incorrect vertex fetch at pixel " + std::to_string(i));
    }
}
} // namespace

int main(int argc, char **argv) {
    try {
        if (argc != 2) throw std::invalid_argument("usage: vertex_strides.exe <GPU substring>");
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        for (unsigned i = 0; i < 8; ++i) {
            auto dev = NS::TransferPtr(MTL::CreateDeviceAtIndex(i));
            if (dev && std::string(dev->name()->utf8String()).find(argv[1]) != std::string::npos) {
                check(dev.get());
                std::printf("PASS %s four dynamic stride commands, 2048 pixels\n", dev->name()->utf8String());
                return 0;
            }
        }
        throw std::runtime_error("requested Vulkan device unavailable");
    } catch (const std::exception &e) {
        std::fprintf(stderr, "FAIL %s\n", e.what());
        return 1;
    }
}
