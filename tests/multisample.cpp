// Check real MSAA coverage, load/store preservation and a nonzero resolve level and slice.
#include <Metal/Metal.hpp>
#include "multisample_shared.h"
#include <cstdio>
#include <stdexcept>
#include <string>

namespace {
using namespace MTL;

void check(bool ok, const char *message) {
    if (!ok) throw std::runtime_error(message);
}

void depthStencil(Device *dev) {
    auto d = TextureDescriptor::texture2DDescriptor(PixelFormatDepth32Float_Stencil8, msWidth, msWidth, false);
    d->setUsage(TextureUsageRenderTarget);
    d->setStorageMode(StorageModePrivate);
    d->setSampleCount(4);
    d->setTextureType(TextureType2DMultisample);
    auto src = NS::TransferPtr(dev->newTexture(d));
    d->setTextureType(TextureType2D);
    d->setSampleCount(1);
    auto target = NS::TransferPtr(dev->newTexture(d));
    auto buffer = NS::TransferPtr(dev->newBuffer(msBytes*3, ResourceStorageModeShared));
    auto bytes = static_cast<unsigned char *>(buffer->contents());
    for (unsigned i = 0; i < msPixels; ++i)
        bytes[2*msBytes+i] = static_cast<unsigned char>(i*13+7);
    auto q = NS::TransferPtr(dev->newCommandQueue());
    auto cmd = q->commandBuffer();
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    auto z = pass->depthAttachment();
    auto s = pass->stencilAttachment();
    RenderPassAttachmentDescriptor *aspects[]{z, s};
    for (auto a : aspects) {
        a->setTexture(src.get());
        a->setResolveTexture(target.get());
        a->setLoadAction(LoadActionClear);
        a->setStoreAction(StoreActionMultisampleResolve);
    }
    z->setClearDepth(.375);
    s->setClearStencil(0x53);
    z->setDepthResolveFilter(MultisampleDepthResolveFilterSample0);
    s->setStencilResolveFilter(MultisampleStencilResolveFilterSample0);
    cmd->renderCommandEncoder(pass)->endEncoding();
    const Size extent = {msWidth, msWidth, 1};
    auto copy = cmd->blitCommandEncoder();
    copy->copyFromTexture(target.get(), 0, 0, {}, extent, buffer.get(), msBytes, msWidth, 0,
                          BlitOptionStencilFromDepthStencil);
    copy->copyFromBuffer(buffer.get(), 2*msBytes, msWidth, 0, extent, target.get(), 0, 0, {},
                         BlitOptionStencilFromDepthStencil);
    copy->copyFromTexture(target.get(), 0, 0, {}, extent, buffer.get(), msBytes+msPixels, msWidth, 0,
                          BlitOptionStencilFromDepthStencil);
    copy->copyFromTexture(target.get(), 0, 0, {}, extent, buffer.get(), 0, msWidth*4, 0,
                          BlitOptionDepthFromDepthStencil);
    copy->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    auto depths = static_cast<const float *>(buffer->contents());
    for (unsigned i = 0; i < msPixels; ++i)
        check(depths[i] == .375f && bytes[msBytes+i] == 0x53 &&
              bytes[msBytes+msPixels+i] == static_cast<unsigned char>(i*13+7), "depth or stencil plane");
    std::puts("PASS 4096 combined depth/stencil pixels and independent stencil upload");
}

void test(Device *dev) {
    for (auto n : {0u, 1u, 2u, 3u, 4u, 8u, 16u, 64u})
        std::printf("%ux=%d ", n, int(dev->supportsTextureSampleCount(n)));
    std::puts("");
    check(dev->supportsTextureSampleCount(1) && dev->supportsTextureSampleCount(4) &&
          !dev->supportsTextureSampleCount(0) && !dev->supportsTextureSampleCount(3) &&
          !dev->supportsTextureSampleCount((1ull << 32) + 4), "device sample query");
    auto lib = NS::TransferPtr(dev->newLibrary(NS::String::string(msSource), nullptr, nullptr));
    auto vs = NS::TransferPtr(lib->newFunction(NS::String::string("ms_pos")));
    auto fs = NS::TransferPtr(lib->newFunction(NS::String::string("ms_white")));
    auto pd = NS::TransferPtr(RenderPipelineDescriptor::alloc()->init());
    pd->setVertexFunction(vs.get());
    pd->setFragmentFunction(fs.get());
    pd->colorAttachments()->object(0)->setPixelFormat(PixelFormatRGBA8Unorm);
    pd->setRasterSampleCount(2);
    check(pd->sampleCount() == 2, "sampleCount alias");
    pd->setSampleCount(4);
    check(pd->rasterSampleCount() == 4, "rasterSampleCount alias");
    auto pipeline = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), nullptr));

    auto td = TextureDescriptor::texture2DDescriptor(PixelFormatRGBA8Unorm, msWidth, msWidth, false);
    td->setUsage(TextureUsageRenderTarget);
    td->setStorageMode(StorageModePrivate);
    td->setSampleCount(4);
    td->setTextureType(TextureType2DMultisample);
    auto src = NS::TransferPtr(dev->newTexture(td));
    td->setSampleCount(1);
    td->setTextureType(TextureType2DArray);
    td->setWidth(2*msWidth);
    td->setHeight(2*msWidth);
    td->setMipmapLevelCount(2);
    td->setArrayLength(2);
    auto dst = NS::TransferPtr(dev->newTexture(td));
    check(src->sampleCount() == 4 && dst->sampleCount() == 1 &&
          src->textureType() == TextureType2DMultisample, "texture state");
    auto result = NS::TransferPtr(dev->newBuffer(2*msBytes, ResourceStorageModeShared));
    auto queue = NS::TransferPtr(dev->newCommandQueue());
    auto cmd = queue->commandBuffer();
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    auto out = pass->colorAttachments()->object(0);
    out->setTexture(src.get());
    out->setLoadAction(LoadActionClear);
    out->setClearColor({0,0,0,0});
    out->setStoreAction(StoreActionStoreAndMultisampleResolve);
    auto reject = [&] {
        try {
            cmd->renderCommandEncoder(pass);
        } catch (const std::logic_error &) {
            check(!cmd->recordedCommandCount(), "rejected pass retained a prefix");
            return;
        }
        throw std::runtime_error("invalid resolve accepted");
    };
    reject();
    out->setResolveTexture(src.get());
    reject();
    out->setResolveTexture(dst.get());
    reject();
    out->setResolveLevel(1);
    out->setResolveSlice(2);
    reject();
    out->setResolveSlice(1);
    auto enc = cmd->renderCommandEncoder(pass);
    enc->setRenderPipelineState(pipeline.get());
    enc->setViewport({0,0,msWidth,msWidth,0,1});
    enc->drawPrimitives(PrimitiveTypeTriangle, 0, 3);
    enc->endEncoding();
    out->setLoadAction(LoadActionLoad);
    out->setStoreAction(StoreActionMultisampleResolve);
    out->setResolveSlice(0);
    cmd->renderCommandEncoder(pass)->endEncoding();
    auto blit = cmd->blitCommandEncoder();
    for (unsigned i = 0; i < 2; ++i)
        blit->copyFromTexture(dst.get(), 1-i, 1, {0,0,0}, {msWidth,msWidth,1}, result.get(),
                              i*msBytes, msWidth*4, 0);
    blit->endEncoding();
    out->setResolveTexture(nullptr);
    out->setTexture(nullptr);
    src = {};
    dst = {};
    cmd->commit();
    cmd->waitUntilCompleted();
    auto pixels = static_cast<const unsigned *>(result->contents());
    int code = msCheck(pixels);
    if (code) {
        std::fprintf(stderr, "check %d, top-left=%08x upper=%08x lower=%08x second=%08x\n",
                     code, pixels[0], pixels[1], pixels[msWidth], pixels[msPixels]);
        throw std::runtime_error("MSAA coverage or preservation failed");
    }
    std::puts("PASS 4x MSAA, 8192 resolved pixels, 128 half-covered, both store actions");
}
} // namespace

int main(int argc, char **argv) {
    try {
        if (argc != 2) throw std::invalid_argument("usage: multisample.exe <GPU substring>");
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        for (uint32_t i = 0; i != 8; ++i) {
            auto dev = NS::TransferPtr(CreateDeviceAtIndex(i));
            if (dev && std::string(dev->name()->utf8String()).find(argv[1]) != std::string::npos) {
                test(dev.get());
                depthStencil(dev.get());
                return 0;
            }
        }
        throw std::runtime_error("Requested GPU unavailable");
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
