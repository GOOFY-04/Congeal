// Windows C++ integration test. The freestanding ARM64 fixture uses the same inputs.
#include <Metal/Metal.hpp>
#include "raster_shared.h"
#include <cstdio>
#include <stdexcept>
#include <string>

namespace {
using namespace MTL;

NS::SharedPtr<Device> choose(const std::string &name) {
    for (uint32_t i = 0; i != 8; ++i) {
        auto dev = NS::TransferPtr(CreateDeviceAtIndex(i));
        if (dev && std::string(dev->name()->utf8String()).find(name) != std::string::npos)
            return dev;
    }
    throw std::runtime_error("Requested GPU unavailable");
}

int test(Device *dev) {
    auto lib = NS::TransferPtr(dev->newLibrary(NS::String::string(rasterSource), nullptr, nullptr));
    auto vs = NS::TransferPtr(lib->newFunction(NS::String::string("raster_pos")));
    auto fs = NS::TransferPtr(lib->newFunction(NS::String::string("raster_white")));
    auto pd = NS::TransferPtr(RenderPipelineDescriptor::alloc()->init());
    pd->setVertexFunction(vs.get());
    pd->setFragmentFunction(fs.get());
    auto c = pd->colorAttachments()->object(0);
    c->setPixelFormat(PixelFormatRGBA8Unorm);
    c->setBlendingEnabled(true);
    c->setSourceRGBBlendFactor(BlendFactorBlendColor);
    c->setSourceAlphaBlendFactor(BlendFactorBlendAlpha);
    constexpr auto format = PixelFormatDepth32Float_Stencil8;
    pd->setDepthAttachmentPixelFormat(format);
    pd->setStencilAttachmentPixelFormat(format);
    auto pipeline = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), nullptr));
    auto td = TextureDescriptor::texture2DDescriptor(PixelFormatRGBA8Unorm, rasterWidth, rasterHeight, false);
    td->setUsage(TextureUsageRenderTarget);
    td->setStorageMode(StorageModePrivate);
    auto color = NS::TransferPtr(dev->newTexture(td));
    td->setPixelFormat(format);
    auto z = NS::TransferPtr(dev->newTexture(td));
    auto result = NS::TransferPtr(dev->newBuffer(rasterBytes, ResourceStorageModeShared));
    auto queue = NS::TransferPtr(dev->newCommandQueue());
    auto cmd = queue->commandBuffer();
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    auto out = pass->colorAttachments()->object(0);
    out->setTexture(color.get());
    out->setLoadAction(LoadActionClear);
    out->setClearColor({0,0,0,0});
    out->setStoreAction(StoreActionStore);
    auto depth = pass->depthAttachment();
    depth->setTexture(z.get());
    depth->setLoadAction(LoadActionClear);
    depth->setClearDepth(1);
    auto stencil = pass->stencilAttachment();
    stencil->setTexture(z.get());
    stencil->setLoadAction(LoadActionClear);
    stencil->setClearStencil(0xa0);
    stencil->setLevel(1);
    try {
        cmd->renderCommandEncoder(pass);
        throw std::runtime_error("Mismatched depth-stencil subresources accepted");
    } catch (const std::invalid_argument &) {
        if (cmd->recordedCommandCount()) throw std::runtime_error("Partial pass after rejection");
    }
    stencil->setLevel(0);
    auto enc = cmd->renderCommandEncoder(pass);
    enc->setRenderPipelineState(pipeline.get());
    {
        NS::SharedPtr<DepthStencilState> states[4];
        auto d = NS::TransferPtr(DepthStencilDescriptor::alloc()->init());
        d->setDepthWriteEnabled(true);
        d->setDepthCompareFunction(CompareFunctionLess);
        states[writeDepth] = NS::TransferPtr(dev->newDepthStencilState(d.get()));
        d->setDepthWriteEnabled(false);
        d->setDepthCompareFunction(CompareFunctionAlways);
        auto f = NS::TransferPtr(StencilDescriptor::alloc()->init());
        f->setDepthStencilPassOperation(StencilOperationReplace);
        f->setWriteMask(15);
        d->setFrontFaceStencil(f.get());
        d->setBackFaceStencil(f.get());
        f->setDepthStencilPassOperation(StencilOperationKeep);
        f->setStencilCompareFunction(CompareFunctionEqual);
        if (d->frontFaceStencil() == f.get() || d->frontFaceStencil() == d->backFaceStencil())
            throw std::runtime_error("Stencil descriptor not copied");
        states[writeStencil] = NS::TransferPtr(dev->newDepthStencilState(d.get()));
        d->setFrontFaceStencil(f.get());
        f->setReadMask(15);
        d->setBackFaceStencil(f.get());
        states[testStencil] = NS::TransferPtr(dev->newDepthStencilState(d.get()));
        d->frontFaceStencil()->setStencilCompareFunction(CompareFunctionNever);
        d->setBackFaceStencil(nullptr);
        for (const auto &a : rasterActions) {
            unsigned x = a.at % 4 * tile, y = a.at / 4 * tile;
            enc->setViewport({double(x), double(y), tile, tile, 0, 1});
            enc->setScissorRect({x,y,tile,tile});
            enc->setBlendColorRed(a.r,a.g,a.b,a.a);
            enc->setTriangleFillMode(a.at == 2 ? TriangleFillModeLines : TriangleFillModeFill);
            enc->setDepthClipMode(a.at == 1 ? DepthClipModeClamp : DepthClipModeClip);
            enc->setDepthBias(0,0,0);
            enc->setFrontFacingWinding(a.at == 6 ? WindingClockwise : WindingCounterClockwise);
            enc->setDepthStencilState(states[a.state].get());
            if (a.front == a.back) enc->setStencilReferenceValue(a.front);
            else enc->setStencilFrontReferenceValue(a.front,a.back);
            enc->drawPrimitives(PrimitiveTypeTriangle, a.first, 3);
            if (a.state == writeStencil)
                enc->memoryBarrier(BarrierScopeRenderTargets, RenderStageFragment, RenderStageFragment);
        }
    }
    enc->endEncoding();
    auto blit = cmd->blitCommandEncoder();
    blit->copyFromTexture(color.get(), 0, 0, {0,0,0}, {rasterWidth,rasterHeight,1},
                          result.get(), 0, rasterWidth*4, 0);
    blit->endEncoding();
    out->setTexture(nullptr);
    depth->setTexture(nullptr);
    stencil->setTexture(nullptr);
    z = {};
    color = {};
    cmd->commit();
    cmd->waitUntilCompleted();
    const auto *pixels = static_cast<const unsigned *>(result->contents());
    int code = rasterCheck(pixels);
    if (code) {
        for (unsigned i=0; i!=8; ++i)
            std::fprintf(stderr, "tile %u = %08x\n", i, pixels[(i/4*tile + 24)*rasterWidth + i%4*tile + 24]);
    } else {
        std::printf("PASS %s raster states, %u pixels\n", dev->name()->utf8String(), rasterBytes/4);
    }
    return code;
}
} // namespace

int main(int argc, char **argv) {
    try {
        if (argc != 2) throw std::invalid_argument("usage: raster.exe <GPU substring>");
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        auto dev = choose(argv[1]);
        return test(dev.get());
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
