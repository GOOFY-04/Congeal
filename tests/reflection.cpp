// Exercise the public C++ API and the capacity contract of the AIR reflection queries.
#include <Metal/Metal.hpp>
#include "reflection_shared.h"
#include <cstdio>
#include <cstring>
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

void check(bool ok, const char *message) {
    if (!ok)
        throw std::runtime_error(message);
}

void capacity(Device *dev, Function *vs, Function *fs, Function *kernel) {
    // Vertex has one explicit argument here. Only the fragment array is too small.
    RMGraphics g{};
    uint32_t m = 0;
    auto query = [&](RMBinding *v, RMBinding *f, size_t cap) {
        return rm_reflect_render(dev->native(), vs->native(), fs->native(), &g, v, f, cap, &m);
    };
    check(query(nullptr, nullptr, 0) == 1 && m == 2, "render count query");
    RMBinding vr[2]{}, fr[2]{};
    vr[0].dataSize = 51;
    fr[0].dataSize = 52;
    m = 99;
    check(query(vr, fr, 1) == -1 && m == 99 && vr[0].dataSize == 51 && !vr[0].base.name[0] &&
          fr[0].dataSize == 52 && !fr[0].base.name[0], "short output wrote a partial result");
    check(query(vr, nullptr, 1) == 1 && m == 2 && vr[0].base.index == 3, "vertex-only query");
    check(query(nullptr, fr, 2) == 1 && m == 2 && fr[0].base.name[0], "fragment-only query");
    check(rm_reflect_render(dev->native(), vs->native(), nullptr, &g, nullptr, nullptr, 0, &m) == 1 &&
          m == 0, "absent fragment");
    check(rm_reflect_render(dev->native(), vs->native(), nullptr, &g, nullptr, nullptr, 0, nullptr) == -1,
          "missing fragment count");
    g.attributes[2][0] = VertexFormatFloat2;
    g.attributes[2][2] = 1;
    check(query(nullptr, nullptr, 0) == -1, "missing vertex layout");
    check(rm_reflect_compute(kernel->native(), nullptr, 0) == 2, "compute count query");
    vr[0].dataSize = 53;
    check(rm_reflect_compute(kernel->native(), vr, 1) == -1 && vr[0].dataSize == 53, "short compute output");
    RMReflection old[2]{};
    check(rm_reflect_function(kernel->native(), 2, old, 2) == 2 &&
          rm_reflect_compute(kernel->native(), vr, 2) == 2, "compute reflection query");
    for (int i = 0; i < 2; ++i)
        check(!std::memcmp(&old[i], &vr[i].base, sizeof(RMReflection)), "legacy binding ABI");
}

void test(Device *dev) {
    auto lib = NS::TransferPtr(dev->newLibrary(NS::String::string(reflectionSource), nullptr, nullptr));
    auto vs = NS::TransferPtr(lib->newFunction(NS::String::string("movePoint")));
    auto fs = NS::TransferPtr(lib->newFunction(NS::String::string("sampleColor")));
    auto kernel = NS::TransferPtr(lib->newFunction(NS::String::string("sumParts")));
    check(vs && fs && kernel, "missing entry");
    capacity(dev, vs.get(), fs.get(), kernel.get());
    NS::SharedPtr<RenderPipelineReflection> saved;
    const auto opts = PipelineOptionBindingInfo | PipelineOptionBufferTypeInfo;
    {
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        auto vd = VertexDescriptor::vertexDescriptor();
        auto attr = vd->attributes()->object(2);
        attr->setFormat(VertexFormatFloat2);
        attr->setBufferIndex(1);
        vd->layouts()->object(1)->setStride(8);
        auto pd = NS::TransferPtr(RenderPipelineDescriptor::alloc()->init());
        pd->setVertexDescriptor(vd);
        pd->setVertexFunction(vs.get());
        pd->setFragmentFunction(fs.get());
        auto color = pd->colorAttachments()->object(0);
        color->setPixelFormat(PixelFormatBGRA8Unorm);
        NS::Error *err = nullptr;
        AutoreleasedRenderPipelineReflection info = nullptr;
        auto state = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), opts, &info, &err));
        if (err)
            throw std::runtime_error(err->localizedDescription()->utf8String());
        check(state && info && info->vertexBindings()->count() == 2 && info->fragmentBindings()->count() == 2 &&
              info->vertexArguments()->count() == 1 && info->fragmentArguments()->count() == 2,
              "render binding count");
        saved = NS::RetainPtr(info);
        pd->setFragmentFunction(nullptr);
        pd->setDepthAttachmentPixelFormat(PixelFormatDepth32Float);
        color->setPixelFormat(PixelFormatInvalid);
        auto depth = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), opts, &info, &err));
        check(depth && !err && info && !info->fragmentBindings()->count(), "depth-only reflection");
        auto plain = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), PipelineOptionNone, &info, &err));
        check(plain && !err && !info, "disabled reflection");
        info = saved.get();
        auto bad = NS::TransferPtr(dev->newRenderPipelineState(pd.get(), PipelineOption(1ull << 35), &info, &err));
        check(!bad && err && !info, "unknown option was truncated");
        attr->setBufferIndex(7);
    }
    auto pos = saved->vertexBindings()->object<BufferBinding>(0);
    auto shift = saved->vertexArguments()->object<BufferBinding>(0);
    check(pos->isUsed() && !pos->isArgument() && pos->type() == BindingTypeBuffer &&
          pos->index() == 1 && pos->bufferDataSize() == 8, "vertex descriptor binding");
    check(shift->index() == 3 && shift->access() == BindingAccessReadOnly && shift->isArgument() &&
          shift->bufferAlignment() == 8 && shift->bufferDataSize() == 8 &&
          !std::strcmp(shift->name()->utf8String(), "shift"), "vertex argument");
    auto texture = saved->fragmentBindings()->object<TextureBinding>(0);
    auto sampler = saved->fragmentBindings()->object<Binding>(1);
    check(texture->type() == BindingTypeTexture && texture->index() == 5 &&
          texture->textureType() == TextureType2D && !texture->isDepthTexture() &&
          texture->textureDataType() == DataTypeFloat && texture->arrayLength() == 1 &&
          sampler->type() == BindingTypeSampler && sampler->index() == 2, "fragment texture and sampler");

    AutoreleasedComputePipelineReflection compute = nullptr;
    auto state = NS::TransferPtr(dev->newComputePipelineState(kernel.get(), opts, &compute, nullptr));
    check(state && compute && compute->bindings()->count() == 2 && compute->arguments()->count() == 2,
          "compute binding count");
    auto buffer = compute->bindings()->object<BufferBinding>(0);
    auto memory = compute->bindings()->object<ThreadgroupBinding>(1);
    check(buffer->index() == 6 && buffer->type() == BindingTypeBuffer &&
          buffer->bufferDataSize() == 4 && buffer->bufferAlignment() == 4 &&
          memory->type() == BindingTypeThreadgroupMemory && memory->index() == 0 &&
          memory->threadgroupMemoryAlignment() == 4 && memory->threadgroupMemoryDataSize() == 4,
          "compute buffer and threadgroup memory layout");
}
} // namespace

int main(int argc, char **argv) {
    try {
        if (argc != 2) throw std::invalid_argument("usage: reflection.exe <GPU substring>");
        auto pool = NS::TransferPtr(NS::AutoreleasePool::alloc()->init());
        auto dev = choose(argv[1]);
        test(dev.get());
        std::puts("PASS render and compute reflection, layout, lifetime and capacity checks");
        return 0;
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
