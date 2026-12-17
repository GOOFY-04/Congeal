// Windows C++ integration test. The freestanding ARM64 fixture uses the same inputs.
#include <Metal/Metal.hpp>
#include "concurrent_shared.h"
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

template <typename F> void rejected(F f) {
    try {
        f();
    } catch (const std::invalid_argument &) {
        return;
    }
    throw std::runtime_error("invalid compute argument accepted");
}

int test(Device *dev) {
    auto lib = NS::TransferPtr(dev->newLibrary(NS::String::string(concurrentSource), nullptr, nullptr));
    auto generate = NS::TransferPtr(lib->newFunction(NS::String::string("generate_values")));
    auto join = NS::TransferPtr(lib->newFunction(NS::String::string("join_values")));
    auto genPSO = NS::TransferPtr(dev->newComputePipelineState(generate.get(), nullptr));
    auto joinPSO = NS::TransferPtr(dev->newComputePipelineState(join.get(), nullptr));
    auto a = NS::TransferPtr(dev->newBuffer(1024, ResourceStorageModePrivate));
    auto b = NS::TransferPtr(dev->newBuffer(1024, ResourceStorageModePrivate));
    auto out = NS::TransferPtr(dev->newBuffer(3072, ResourceStorageModeShared));
    auto queue = NS::TransferPtr(dev->newCommandQueue());
    auto cmd = queue->commandBuffer();
    auto pass = ComputePassDescriptor::computePassDescriptor();
    auto other = NS::TransferPtr(ComputePassDescriptor::alloc()->init());
    if (pass->dispatchType() != DispatchTypeSerial || other->dispatchType() != DispatchTypeSerial)
        return 2;
    auto invalid = static_cast<DispatchType>((UInteger(1) << 32) + 1);
    rejected([&] { pass->setDispatchType(invalid); });
    rejected([&] { cmd->computeCommandEncoder(invalid); });
    rejected([&] { cmd->computeCommandEncoder(nullptr); });
    if (cmd->recordedCommandCount() || pass->dispatchType() != DispatchTypeSerial)
        return 3;
    pass->setDispatchType(DispatchTypeConcurrent);
    for (unsigned k = 0; k < 3; ++k) {
        auto enc = k == 0 ? cmd->computeCommandEncoder()
                          : k == 1 ? cmd->computeCommandEncoder(DispatchTypeConcurrent)
                                   : cmd->computeCommandEncoder(pass);
        if (k == 2)
            pass->setDispatchType(DispatchTypeSerial);
        auto mode = k == 0 ? DispatchTypeSerial : DispatchTypeConcurrent;
        if (enc->dispatchType() != mode)
            return 4;
        auto before = cmd->recordedCommandCount();
        const Resource *bad[] = {a.get(), nullptr};
        rejected([&] { enc->memoryBarrier(BarrierScopeRenderTargets); });
        rejected([&] { enc->memoryBarrier(bad, 2); });
        if (before != cmd->recordedCommandCount())
            return 5;
        enc->setComputePipelineState(genPSO.get());
        for (unsigned j = 0; j < 2; ++j) {
            unsigned seed = 2 * k + 1 + j;
            enc->setBuffer(j ? b.get() : a.get(), 0, 0);
            enc->setBytes(&seed, sizeof seed, 1);
            enc->dispatchThreads({256, 1, 1}, {32, 1, 1});
        }
        const Resource *resources[] = {a.get(), b.get()};
        if (k == 1)
            enc->memoryBarrier(BarrierScopeBuffers);
        if (k == 2)
            enc->memoryBarrier(resources, 2);
        enc->setComputePipelineState(joinPSO.get());
        enc->setBuffer(a.get(), 0, 0);
        enc->setBuffer(b.get(), 0, 1);
        enc->setBuffer(out.get(), 1024 * k, 2);
        enc->dispatchThreadgroups({8, 1, 1}, {32, 1, 1});
        enc->endEncoding();
        if (enc->dispatchType() != mode)
            return 6;
    }
    cmd->commit();
    cmd->waitUntilCompleted();
    if (cmd->error())
        return 7;
    int code = concurrentCheck(static_cast<const unsigned *>(out->contents()));
    if (!code)
        std::puts("serial and concurrent compute: 9 dispatches, 2 barriers, 768 integers verified");
    return code;
}
} // namespace

int main(int argc, char **argv) {
    try {
        if (argc != 2) throw std::invalid_argument("usage: concurrent.exe <GPU substring>");
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        auto dev = choose(argv[1]);
        return test(dev.get());
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
