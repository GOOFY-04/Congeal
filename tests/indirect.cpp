// Exercise real indirect argument buffers independently of any guest app.
#include <Metal/Metal.hpp>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>

template <class T> NS::SharedPtr<T> own(T *v, NS::Error **e = nullptr) {
    if (!v)
        throw std::runtime_error(e && *e ? (*e)->localizedDescription()->utf8String()
                                         : rm_last_error());
    return NS::TransferPtr(v);
}

#ifdef RM_TEST_RANGES
#include "indirect_ranges.hpp"
#endif

int main(int argc, char **argv) {
    try {
        if (argc != 3) throw std::runtime_error("usage: indirect.exe <file.metallib> <GPU substring>");
        auto pool = own(NS::AutoreleasePool::alloc()->init());
        NS::SharedPtr<MTL::Device> device;
        for (uint32_t i = 0; i < 8; ++i) {
            auto candidate = own(MTL::CreateDeviceAtIndex(i));
            if (std::string(candidate->name()->utf8String()).find(argv[2]) != std::string::npos) {
                device = candidate;
                break;
            }
        }
        if (!device) throw std::runtime_error("Requested Vulkan device unavailable");
        auto queue = own(device->newCommandQueue());
        NS::Error *err = nullptr;
        auto lib = own(device->newLibrary(NS::String::string(argv[1]), &err), &err);
        auto names = lib->functionNames();
        std::set<std::string> entries;
        for (NS::UInteger i = 0; i < names->count(); ++i) {
            auto name = names->object<NS::String>(i);
            entries.insert(name->utf8String());
            auto function = own(lib->newFunction(name));
        }
        if (names->count() != 3 || entries != std::set<std::string>{"commands", "tile", "paint"}
            || lib->newFunction(NS::String::string("absent")))
            throw std::runtime_error("library function list or lookup failed");
        uint8_t guard[2] = {0x54, 0x21};
        if (rm_library_names(lib->native(), guard, 2) != -1 || guard[0] != 0x54 || guard[1] != 0x21
            || rm_library_names(device->native(), nullptr, 0) != -1)
            throw std::runtime_error("invalid name buffer or library accepted");
        auto fn = [&](const char *s) { return own(lib->newFunction(NS::String::string(s))); };
        auto cs = fn("commands"), vs = fn("tile"), fs = fn("paint");
        auto kernel = own(device->newComputePipelineState(cs.get(), &err), &err);
        auto required = kernel->requiredThreadsPerThreadgroup();
        if (kernel->staticThreadgroupMemoryLength() || required.width || required.height || required.depth)
            throw std::runtime_error("unexpected plain kernel limits");
        auto pd = own(MTL::RenderPipelineDescriptor::alloc()->init());
        pd->setVertexFunction(vs.get());
        pd->setFragmentFunction(fs.get());
        pd->colorAttachments()->object(0)->setPixelFormat(MTL::PixelFormatBGRA8Unorm);
        auto pipeline = own(device->newRenderPipelineState(pd.get(), &err), &err);

        constexpr uint32_t w = 1920, h = 1080;
        auto td = MTL::TextureDescriptor::texture2DDescriptor(MTL::PixelFormatBGRA8Unorm, w, h, false);
        td->setStorageMode(MTL::StorageModePrivate);
        td->setUsage(MTL::TextureUsageRenderTarget);
        auto target = own(device->newTexture(td));
        auto result = own(device->newBuffer(w * h * 4, MTL::ResourceStorageModeShared));
        auto args = own(device->newBuffer(64, MTL::ResourceStorageModePrivate));
        const uint16_t index[] = {99, 99, 1, 2, 3, 99};
        auto indices = own(device->newBuffer(index, sizeof index, MTL::ResourceStorageModeShared));

        auto cmd = queue->commandBuffer();
        auto shared = own(device->newSharedEvent());
        auto ordinary = own(device->newEvent());
        uint64_t value = 7;
        if (shared->signaledValue() || shared->waitUntilSignaledValue(1, 0) ||
            rm_shared_event_value(ordinary->native(), &value) || value != 7 ||
            rm_shared_event_signal(ordinary->native(), 1) || rm_shared_event_wait(ordinary->native(), 0, 0) != -1 ||
            rm_shared_event_value(shared->native(), nullptr))
            throw std::runtime_error("invalid shared event initialization or type check");
        constexpr uint64_t start = (uint64_t(1) << 37) + 1;
        shared->setSignaledValue(start);
        shared->setSignaledValue(3);
        if (shared->signaledValue() != start || !shared->waitUntilSignaledValue(start, 0))
            throw std::runtime_error("host shared event signal lost");
        cmd->encodeWait(shared.get(), start);
        auto fence = own(device->newFence());
        auto c = cmd->computeCommandEncoder();
        c->setComputePipelineState(kernel.get());
        c->setBuffer(args.get(), 0, 0);
        c->dispatchThreadgroups({1, 1, 1}, {1, 1, 1});
        c->updateFence(fence.get());
        c->endEncoding();
        auto pass = MTL::RenderPassDescriptor::renderPassDescriptor();
        auto color = pass->colorAttachments()->object(0);
        color->setTexture(target.get());
        color->setLoadAction(MTL::LoadActionClear);
        color->setClearColor({0, 0, 0, 1});
        color->setStoreAction(MTL::StoreActionStore);
        auto draw = cmd->renderCommandEncoder(pass);
        draw->waitForFence(fence.get(), MTL::RenderStageVertex);
        draw->setRenderPipelineState(pipeline.get());
        draw->drawPrimitives(MTL::PrimitiveTypeTriangle, args.get(), 16);
        draw->drawIndexedPrimitives(MTL::PrimitiveTypeTriangle, MTL::IndexTypeUInt16, indices.get(),
                                    2, args.get(), 32);
        draw->updateFence(fence.get(), MTL::RenderStageVertex | MTL::RenderStageFragment);
        draw->endEncoding();
        auto read = cmd->blitCommandEncoder();
        read->waitForFence(fence.get());
        read->copyFromTexture(target.get(), 0, 0, {0, 0, 0}, {w, h, 1}, result.get(), 0, w * 4, 0);
        read->endEncoding();
        cmd->encodeSignal(shared.get(), start + 1);
        if (cmd->kernelStartTime() || cmd->kernelEndTime() || cmd->GPUStartTime() || cmd->GPUEndTime())
            throw std::runtime_error("timestamps before commit");
        auto timed = [](MTL::CommandBuffer *b) {
            return b->kernelStartTime() > 0 && b->kernelEndTime() >= b->kernelStartTime()
                && b->GPUStartTime() > 0 && b->GPUEndTime() >= b->GPUStartTime();
        };
        auto completion = std::make_shared<std::atomic<bool>>(false);
        cmd->addCompletedHandler([completion, timed](MTL::CommandBuffer *b) { *completion = timed(b); });
        cmd->commit();
        if (!shared->waitUntilSignaledValue(start + 1, 30000) || shared->signaledValue() != start + 1)
            throw std::runtime_error("GPU shared event signal missing");
        cmd->waitUntilScheduled();
        if (!(cmd->kernelStartTime() > 0 && cmd->kernelEndTime() >= cmd->kernelStartTime()))
            throw std::runtime_error("missing scheduling times");
        cmd->waitUntilCompleted();
        if (!timed(cmd) || !completion->load())
            throw std::runtime_error("missing completion timestamps");

        const auto *pixels = static_cast<const uint32_t *>(result->contents());
        uint32_t white = 0, errors = 0;
        for (uint32_t y = 0; y < h; ++y) {
            for (uint32_t x = 0; x < w; ++x) {
                bool inside = x >= 460 && x < 1460 && y >= 40 && y < 1040;
                uint32_t pixel = pixels[y * w + x];
                white += pixel == 0xffffffff;
                errors += pixel != (inside ? 0xffffffff : 0xff000000);
            }
        }
        std::printf("%s, 1920x1080, 2 x 500000 indirect instances, white=%u, mismatches=%u\n",
                    device->name()->utf8String(), white, errors);
#ifdef RM_TEST_RANGES
        testRanges(device.get(), queue->native(), pipeline->native(), target->native(), result->native(),
                   indices->native(), RM_TEST_RANGES == 2);
#endif
        return errors || white != 1000000;
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
