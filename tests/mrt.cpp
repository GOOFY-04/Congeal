// Run the same shader as the Objective-C bridge through the C++ entry points.
#include <Metal/Metal.hpp>
#include <cstdio>
#include <stdexcept>
#include <string>

int main(int argc, char **argv) {
    using namespace MTL;
    try {
        if (argc != 3) throw std::invalid_argument("usage: mrt.exe <file.metallib> <GPU substring>");
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        NS::SharedPtr<Device> dev;
        for (uint32_t i = 0; i < 8; ++i) {
            auto candidate = NS::TransferPtr(CreateDeviceAtIndex(i));
            if (candidate && std::string(candidate->name()->utf8String()).find(argv[2]) != std::string::npos) {
                dev = candidate;
                break;
            }
        }
        if (!dev) throw std::runtime_error("Requested GPU unavailable");
        auto queue = NS::TransferPtr(dev->newCommandQueue());
        auto lib = NS::TransferPtr(dev->newLibrary(NS::String::string(argv[1]), nullptr));
        auto vs = NS::TransferPtr(lib->newFunction(NS::String::string("mrt_vertex")));
        auto fs = NS::TransferPtr(lib->newFunction(NS::String::string("mrt_fragment")));
        if (!vs || !fs) throw std::runtime_error("Missing MRT function");
        auto pd = NS::TransferPtr(RenderPipelineDescriptor::alloc()->init());
        pd->setVertexFunction(vs.get());
        pd->setFragmentFunction(fs.get());
        auto pass = RenderPassDescriptor::renderPassDescriptor();
        constexpr uint32_t n = 64, bytes = n * n * 4;
        auto td = TextureDescriptor::texture2DDescriptor(PixelFormatBGRA8Unorm, n, n, false);
        td->setUsage(TextureUsageRenderTarget);
        td->setStorageMode(StorageModePrivate);
        auto result = NS::TransferPtr(dev->newBuffer(2 * bytes, ResourceStorageModeShared));
        for (uint32_t i = 0; i < 2; ++i) {
            auto color = pd->colorAttachments()->object(i);
            color->setPixelFormat(PixelFormatBGRA8Unorm);
            color->setWriteMask(i ? ColorWriteMaskBlue | ColorWriteMaskAlpha : ColorWriteMaskRed);
            auto dest = pass->colorAttachments()->object(i);
            auto texture = NS::TransferPtr(dev->newTexture(td));
            dest->setTexture(texture.get());
            dest->setLoadAction(LoadActionClear);
            dest->setClearColor(i ? ClearColor{1,0,0,0} : ClearColor{0,0,1,0});
            dest->setStoreAction(StoreActionStore);
        }
        auto pipeline = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), nullptr));
        auto cmd = queue->commandBuffer();
        auto draw = cmd->renderCommandEncoder(pass);
        draw->setRenderPipelineState(pipeline.get());
        draw->setViewport({0, 0, n, n, 0, 1});
        draw->drawPrimitives(PrimitiveTypeTriangle, 0, 3);
        draw->endEncoding();
        auto blit = cmd->blitCommandEncoder();
        for (uint32_t i = 0; i < 2; ++i) {
            auto dest = pass->colorAttachments()->object(i);
            blit->copyFromTexture(dest->texture(), 0, 0, {0,0,0}, {n,n,1}, result.get(), i * bytes, n * 4, 0);
            dest->setTexture(nullptr);
        }
        blit->endEncoding();
        cmd->commit();
        cmd->waitUntilCompleted();
        const auto *pixels = static_cast<const uint32_t *>(result->contents());
        for (uint32_t i = 0; i < 2 * n * n; ++i)
            if (pixels[i] != (i < n * n ? 0x00ff00ffu : 0xffff00ffu))
                throw std::runtime_error("MRT clear/mask readback mismatch at pixel " + std::to_string(i));
        std::printf("%s PASS C++ MRT, 2 x %u BGRA pixels\n", dev->name()->utf8String(), n*n);
        return 0;
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
