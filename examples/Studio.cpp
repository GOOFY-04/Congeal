// One native process, one command buffer, two pipelines. No input assets.
#include <Metal/Metal.hpp>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <stdexcept>

namespace {
template <class T> NS::SharedPtr<T> own(T *value, NS::Error **error = nullptr) {
    if (!value)
        throw std::runtime_error(error && *error ? (*error)->localizedDescription()->utf8String()
                                                 : rm_last_error());
    return NS::TransferPtr(value);
}
void bmp(const char *path, const void *data, int32_t w, int32_t h) {
    // Little-endian BGRA8, negative height for a top-down bitmap.
    std::ofstream out(path, std::ios::binary);
    out.exceptions(std::ios::badbit | std::ios::failbit);
    auto put = [&](auto n) { out.write(reinterpret_cast<const char *>(&n), sizeof n); };
    const int32_t size = w * h * 4;
    out.write("BM", 2);
    put(54 + size);
    put(0);
    put(54);
    put(40);
    put(w);
    put(-h);
    put(uint16_t(1));
    put(uint16_t(32));
    put(0);
    put(size);
    put(2835);
    put(2835);
    put(0);
    put(0);
    out.write(static_cast<const char *>(data), size);
    out.close();
}
} // namespace
int main(int argc, char **argv) {
    try {
        auto pool = own(NS::AutoreleasePool::alloc()->init());
        auto d = own(MTL::CreateSystemDefaultDevice());
        auto q = own(d->newCommandQueue());
        NS::Error *error = nullptr;
        const char *library = argc > 1 ? argv[1] : "Studio.metallib";
        auto lib = own(d->newLibrary(NS::String::string(library), &error), &error);
        auto shader = [&](const char *name) { return own(lib->newFunction(NS::String::string(name))); };
        auto compute = shader("shade"), vs = shader("fullscreen"), fs = shader("composite");
        auto kernel = own(d->newComputePipelineState(compute.get(), &error), &error);
        auto pd = own(MTL::RenderPipelineDescriptor::alloc()->init());
        pd->setVertexFunction(vs.get());
        pd->setFragmentFunction(fs.get());
        pd->colorAttachments()->object(0)->setPixelFormat(MTL::PixelFormatBGRA8Unorm);
        auto render = own(d->newRenderPipelineState(pd.get(), &error), &error);

        constexpr uint32_t w = 1024, h = 640;
        const float colors[12] = {0.006f, 0.012f, 0.04f, 1.0f,  0.011f, 0.25f,
                                  0.36f,  1.0f,   1.0f,  0.43f, 0.16f,  1.0f};
        auto upload = own(d->newBuffer(colors, sizeof colors, MTL::ResourceStorageModeShared));
        auto palette = own(d->newBuffer(sizeof colors, MTL::ResourceStorageModePrivate));
        auto output = own(d->newBuffer(w * h * 4, MTL::ResourceStorageModeShared));
        auto td = MTL::TextureDescriptor::texture2DDescriptor(MTL::PixelFormatRGBA16Float, w, h, false);
        td->setStorageMode(MTL::StorageModePrivate);
        td->setUsage(MTL::TextureUsageShaderWrite | MTL::TextureUsageShaderRead);
        auto intermediate = own(d->newTexture(td));
        td->setPixelFormat(MTL::PixelFormatBGRA8Unorm);
        td->setUsage(MTL::TextureUsageRenderTarget);
        auto target = own(d->newTexture(td));

        auto cmd = q->commandBuffer();
        auto copy = cmd->blitCommandEncoder();
        copy->copyFromBuffer(upload.get(), 0, palette.get(), 0, sizeof colors);
        copy->endEncoding();
        auto c = cmd->computeCommandEncoder();
        c->setComputePipelineState(kernel.get());
        c->setBuffer(palette.get(), 0, 0);
        c->setTexture(intermediate.get(), 0);
        c->dispatchThreadgroups({w / 8, h / 8, 1}, {8, 8, 1});
        c->endEncoding();

        auto pass = MTL::RenderPassDescriptor::renderPassDescriptor();
        auto color = pass->colorAttachments()->object(0);
        color->setTexture(target.get());
        color->setLoadAction(MTL::LoadActionClear);
        color->setStoreAction(MTL::StoreActionStore);
        auto draw = cmd->renderCommandEncoder(pass);
        draw->setRenderPipelineState(render.get());
        draw->setFragmentTexture(intermediate.get(), 0);
        draw->drawPrimitives(MTL::PrimitiveTypeTriangle, 0, 3);
        draw->endEncoding();
        auto read = cmd->blitCommandEncoder();
        read->copyFromTexture(target.get(), 0, 0, {0, 0, 0}, {w, h, 1}, output.get(), 0, w * 4, 0);
        read->endEncoding();
        cmd->commit();
        cmd->waitUntilCompleted();
        bmp(argc > 2 ? argv[2] : "Studio.bmp", output->contents(), w, h);
        std::printf("%s / %zu commands\n", d->name()->utf8String(), cmd->recordedCommandCount());
        return 0;
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
