// Run the same shader as the Objective-C bridge through the C++ entry points.
#include <Metal/Metal.hpp>
#include <cstdio>
#include <stdexcept>
#include <string>

namespace {
using namespace MTL;

template <typename Fn> void reject(Fn fn) {
    try {
        fn();
    } catch (const std::logic_error &) {
        return;
    }
    throw std::runtime_error("Invalid subresource accepted");
}

template <typename T> void normalizedAttachment(Device *dev, CommandQueue *queue, PixelFormat format, T expected) {
    constexpr uint32_t w = 13, h = 7, stride = 16;
    auto td = TextureDescriptor::texture2DDescriptor(format, w, h, false);
    td->setUsage(TextureUsageRenderTarget | TextureUsageShaderRead);
    td->setStorageMode(StorageModeShared);
    auto tex = NS::TransferPtr(dev->newTexture(td));
    auto view = NS::TransferPtr(tex->newTextureView(format));
    if (!view || view->pixelFormat() != format) throw std::runtime_error("Normalized texture view");
    std::array<T, stride*h> input{}, readback{};
    for (unsigned y = 0; y < h; ++y)
        for (unsigned x = 0; x < w; ++x)
            input[y*stride+x] = T(0xd33fb65ac41972b1ULL + (y*stride+x)*0x81200001ULL);
    constexpr unsigned pitch = stride*sizeof(T);
    view->replaceRegion({0,0,w,h}, 0, input.data(), pitch);
    tex->getBytes(readback.data(), pitch, {0,0,w,h}, 0);
    if (input != readback) throw std::runtime_error("Normalized row data or padding changed");
    reject([&] { tex->getBytes(readback.data(), w*sizeof(T)-1, {0,0,w,h}, 0); });
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    auto color = pass->colorAttachments()->object(0);
    color->setTexture(view.get());
    color->setLoadAction(LoadActionClear);
    color->setClearColor({1, 0.25, 0.75, 1});
    color->setStoreAction(StoreActionStore);
    auto cmd = queue->commandBuffer();
    cmd->renderCommandEncoder(pass)->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    if (cmd->status() != CommandBufferStatusCompleted) throw std::runtime_error("Normalized clear failed");
    tex->getBytes(readback.data(), pitch, {0,0,w,h}, 0);
    for (unsigned y = 0; y < h; ++y)
        for (unsigned x = 0; x < stride; ++x)
            if (readback[y*stride+x] != (x < w ? expected : 0))
                throw std::runtime_error("Normalized clear conversion or row padding");
}

void compressedMips(Device *dev) {
    if (!dev->supportsBCTextureCompression()) return;
    for (auto format : {PixelFormatBC1_RGBA, PixelFormatBC1_RGBA_sRGB, PixelFormatBC2_RGBA,
                        PixelFormatBC2_RGBA_sRGB, PixelFormatBC3_RGBA, PixelFormatBC3_RGBA_sRGB,
                        PixelFormatBC4_RUnorm, PixelFormatBC4_RSnorm, PixelFormatBC5_RGUnorm,
                        PixelFormatBC5_RGSnorm, PixelFormatBC6H_RGBFloat, PixelFormatBC6H_RGBUfloat,
                        PixelFormatBC7_RGBAUnorm, PixelFormatBC7_RGBAUnorm_sRGB}) {
        auto td = TextureDescriptor::texture2DDescriptor(format, 8, 8, true);
        td->setUsage(TextureUsageShaderRead);
        td->setStorageMode(StorageModeManaged);
        auto tex = NS::TransferPtr(dev->newTexture(td));
        const unsigned block = (format == PixelFormatBC1_RGBA || format == PixelFormatBC1_RGBA_sRGB ||
                                format == PixelFormatBC4_RUnorm || format == PixelFormatBC4_RSnorm) ? 8 : 16;
        for (unsigned level = 0, w = 8; level < 4; ++level, w >>= 1) {
            const auto side = (w+3)/4, stride = (side+1)*block;
            std::array<uint8_t, 96> in{}, out{};
            for (unsigned y = 0; y < side; ++y)
                for (unsigned x = 0; x < side * block; ++x)
                    in[y*stride+x] = uint8_t(y*stride+x+level+1);
            tex->replaceRegion({0,0,w,w}, level, in.data(), stride);
            tex->getBytes(out.data(), stride, {0,0,w,w}, level);
            if (in != out) throw std::runtime_error("BC mip bytes or row padding changed");
            reject([&] { tex->getBytes(out.data(), side*block-1, {0,0,w,w}, level); });
        }
        std::array<uint8_t, 64> out{};
        reject([&] { tex->getBytes(out.data(), 32, {1,0,4,4}, 0); });
        reject([&] { tex->getBytes(out.data(), 32, {0,0,3,4}, 0); });
    }
    std::puts("PASS 14 BC formats, padded block rows, tail mips and transfer bounds");
}

void cubeFaces(Device *dev) {
    constexpr auto format = PixelFormatRGBA8Unorm;
    auto td = TextureDescriptor::texture2DDescriptor(format, 8, 8, true);
    td->setArrayLength(2);
    reject([&] { NS::TransferPtr(dev->newTexture(td)); }); // A plain 2D texture has one layer.
    td->setTextureType(TextureTypeCubeArray);
    auto root = NS::TransferPtr(dev->newTexture(td));
    auto all = NS::TransferPtr(root->newTextureView(format));
    auto cube = NS::TransferPtr(all->newTextureView(format, TextureTypeCube, {1, 1}, {6, 6}));
    auto face = NS::TransferPtr(cube->newTextureView(format, TextureType2D, {0, 1}, {5, 1}));
    if (all->arrayLength() != 2 || cube->arrayLength() != 1 || face->width() != 4 ||
        cube->parentRelativeSlice() != 6 || face->parentRelativeSlice() != 5)
        throw std::runtime_error("Cube array shape");
    reject([&] { NS::TransferPtr(all->newTextureView(format, TextureTypeCube, {1, 1}, {6, 5})); });
    reject([&] { NS::TransferPtr(cube->newTextureView(format, TextureType2D, {0, 1}, {6, 1})); });
    std::array<uint32_t, 16> pixels{}, result{};
    for (unsigned i = 0; i < pixels.size(); ++i) pixels[i] = 0xaa000000u + i;
    face->replaceRegion({0, 0, 4, 4}, 0, pixels.data(), 16);
    root->getBytes(result.data(), 16, sizeof result, {0, 0, 4, 4}, 1, 11);
    if (pixels != result) throw std::runtime_error("Cube face readback mismatch");
    std::puts("PASS cube array views, face indexing and aliasing");
}

void layeredClear(Device *dev, CommandQueue *queue) {
    auto td = TextureDescriptor::texture2DDescriptor(PixelFormatRGBA8Unorm, 8, 8, false);
    td->setTextureType(TextureType2DArray);
    td->setArrayLength(3);
    td->setUsage(TextureUsageRenderTarget);
    td->setStorageMode(StorageModeShared);
    auto tex = NS::TransferPtr(dev->newTexture(td));
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    if (pass->renderTargetArrayLength() != 1) throw std::runtime_error("Default layer count");
    auto color = pass->colorAttachments()->object(0);
    color->setTexture(tex.get());
    color->setLoadAction(LoadActionClear);
    color->setStoreAction(StoreActionStore);
    color->setClearColor({1, 0, 0, 1});
    auto cmd = queue->commandBuffer();
    pass->setRenderTargetArrayLength(2);
    color->setSlice(2);
    reject([&] { cmd->renderCommandEncoder(pass); });
    std::array<uint32_t, 64> pixels{};
    pixels.fill(0x11223344);
    tex->replaceRegion({0,0,8,8}, 0, 0, pixels.data(), 32, sizeof pixels);
    color->setSlice(1);
    auto enc = cmd->renderCommandEncoder(pass);
    pass->setRenderTargetArrayLength(1);
    enc->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    if (cmd->status() != CommandBufferStatusCompleted) throw std::runtime_error("Layered clear failed");
    for (unsigned layer = 0; layer < 3; ++layer) {
        pixels.fill(0);
        tex->getBytes(pixels.data(), 32, sizeof pixels, {0,0,8,8}, 0, layer);
        for (auto pixel : pixels)
            if (pixel != (layer ? 0xff0000ffu : 0x11223344u)) throw std::runtime_error("Layer clear range");
    }
    std::puts("PASS layered clear across two slices and intact adjacent slice");
}

void copyMipChains(Device *dev, CommandQueue *queue) {
    auto make = [dev](UInteger width, UInteger layers) {
        auto td = TextureDescriptor::textureCubeDescriptor(PixelFormatR8Unorm, width, true);
        if (td->textureType() != TextureTypeCube || td->width() != td->height() ||
            td->sampleCount() != 1 || td->depth() != 1 || td->arrayLength() != 1)
            throw std::runtime_error("Invalid cube descriptor");
        td->setTextureType(layers == 1 ? TextureTypeCube : TextureTypeCubeArray);
        td->setArrayLength(layers);
        return NS::TransferPtr(dev->newTexture(td));
    };
    auto small = make(3, 1), large = make(7, 2), result = make(3, 1);
    auto tail = NS::TransferPtr(large->newTextureView(PixelFormatR8Unorm, TextureTypeCube, {1, 2}, {6, 6}));
    for (unsigned i = 0; i < 6; ++i) {
        std::array<uint8_t, 9> pixels{};
        for (unsigned j = 0; j < pixels.size(); ++j)
            pixels[j] = static_cast<uint8_t>(i*16 + j);
        small->replaceRegion({0,0,3,3}, 0, i, pixels.data(), 3, 9);
        uint8_t value = static_cast<uint8_t>(128+i);
        small->replaceRegion({0,0,1,1}, 1, i, &value, 1, 1);
    }
    auto cmd = queue->commandBuffer();
    auto blit = cmd->blitCommandEncoder();
    auto before = cmd->recordedCommandCount();
    reject([&] { blit->copyFromTexture(small.get(), 0, 0, large.get(), 0, 0, 6, 1); });
    reject([&] { blit->copyFromTexture(small.get(), 0, 0, large.get(), 0, 1, ~UInteger(0), 2); });
    reject([&] { blit->copyFromTexture(large.get(), 5, 1, tail.get(), 0, 0, 6, 2); });
    if (cmd->recordedCommandCount() != before)
        throw std::runtime_error("Invalid range left partial copies");
    blit->copyFromTexture(small.get(), large.get());
    blit->copyFromTexture(large.get(), 0, 1, tail.get(), 0, 0, 6, 2);
    blit->copyFromTexture(tail.get(), result.get());
    if (cmd->recordedCommandCount() != before + 36)
        throw std::runtime_error("Unexpected mip copy count");
    blit->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    if (cmd->status() != CommandBufferStatusCompleted)
        throw std::runtime_error("Cube copy failed");
    for (unsigned i = 0; i < 6; ++i) {
        std::array<uint8_t, 9> pixels{};
        result->getBytes(pixels.data(), 3, 9, {0,0,3,3}, 0, i);
        for (unsigned j = 0; j < pixels.size(); ++j)
            if (pixels[j] != i*16+j) throw std::runtime_error("Cube data mismatch");
        uint8_t value{};
        result->getBytes(&value, 1, 1, {0,0,1,1}, 1, i);
        if (value != 128+i) throw std::runtime_error("Cube mip tail mismatch");
    }
    std::puts("PASS 36 whole and ranged subresource copies over six cube faces");
}

void managedTexture(Device *dev, CommandQueue *queue) {
    // An odd row pitch also exercises offsets not divisible by four. The
    // final 1x1 level of the second face must not clobber another subresource.
    constexpr auto pixel = PixelFormatR8Unorm;
    auto td = TextureDescriptor::texture2DDescriptor(pixel, 7, 7, true);
    td->setTextureType(TextureTypeCube);
    td->setStorageMode(StorageModeManaged);
    auto tex = NS::TransferPtr(dev->newTexture(td));
    auto leaf = NS::TransferPtr(tex->newTextureView(pixel, TextureType2D, {1, 2}, {1, 1}));
    auto shared = TextureDescriptor::texture2DDescriptor(pixel, 1, 1, false);
    auto src = NS::TransferPtr(dev->newTexture(shared));
    uint8_t a = 7, b = 29, c = 0;
    const Region r{0, 0, 1, 1};
    tex->replaceRegion(r, 2, 0, &a, 1, 1);
    tex->replaceRegion(r, 2, 1, &a, 1, 1);
    src->replaceRegion(r, 0, &b, 1);
    auto cmd = queue->commandBuffer();
    auto blit = cmd->blitCommandEncoder();
    reject([&] { blit->synchronizeResource(src.get()); });
    reject([&] { blit->synchronizeTexture(leaf.get(), 0, 2); });
    reject([&] { blit->synchronizeTexture(leaf.get(), 1, 0); });
    for (unsigned i = 0; i < 2; ++i)
        blit->copyFromTexture(src.get(), 0, 0, {}, {1,1,1}, tex.get(), i, 2, {});
    blit->synchronizeTexture(leaf.get(), 0, 1);
    blit->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    tex->getBytes(&c, 1, 1, r, 2, 0);
    if (cmd->status() != CommandBufferStatusCompleted || c != a)
        throw std::runtime_error("Managed cube flushed the wrong face");
    leaf->getBytes(&c, 1, r, 1);
    if (c != b) throw std::runtime_error("Managed cube selected face missing");
    cmd = queue->commandBuffer();
    blit = cmd->blitCommandEncoder();
    blit->synchronizeResource(tex.get());
    blit->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    tex->getBytes(&c, 1, 1, r, 2, 0);
    if (cmd->status() != CommandBufferStatusCompleted || c != b)
        throw std::runtime_error("Managed cube synchronization failed");
    std::puts("PASS managed R8 cube, nested mip range and synchronized face isolation");
}

void subresources(Device *dev, CommandQueue *queue, RenderPipelineState *pipeline) {
    constexpr UInteger w = 16, h = 8;
    const auto pixel = PixelFormatBGRA8Unorm;
    auto td = TextureDescriptor::texture2DDescriptor(pixel, w*4, h*4, false);
    td->setTextureType(TextureType2DArray);
    td->setArrayLength(4);
    td->setMipmapLevelCount(3);
    td->setUsage(TextureUsageRenderTarget | TextureUsageShaderRead | TextureUsagePixelFormatView);
    auto pass = RenderPassDescriptor::renderPassDescriptor();
    auto a = pass->colorAttachments()->object(0);
    auto b = pass->colorAttachments()->object(1);
    std::array<NS::SharedPtr<Texture>, 2> leaf;
    std::array<uint32_t, w*h> marker;
    marker.fill(0x1a2b3c4d);
    for (unsigned i = 0; i < 2; ++i) {
        auto root = NS::TransferPtr(dev->newTexture(td));
        root->replaceRegion({0, 0, w, h}, 2, 1, marker.data(), w*4, sizeof marker);
        auto middle = NS::TransferPtr(root->newTextureView(pixel, TextureType2DArray, {1,2}, {1,3}));
        auto last = NS::TransferPtr(middle->newTextureView(pixel, TextureType2D, {1,1}, {i+1,1}));
        leaf[i] = NS::TransferPtr(last->newTextureView(pixel));
        if (root->parentTexture() || middle->arrayLength() != 3 || middle->mipmapLevelCount() != 2 ||
            last->textureType() != TextureType2D || last->parentRelativeSlice() != i+1 ||
            leaf[i]->width() != w || leaf[i]->height() != h || leaf[i]->parentRelativeLevel() != 0 ||
            leaf[i]->usage() != td->usage() || leaf[i]->storageMode() != StorageModeShared)
            throw std::runtime_error("Invalid texture view descriptor");
        reject([&] { NS::TransferPtr(root->newTextureView(pixel, TextureType2D, {3,1}, {0,1})); });
        reject([&] { NS::TransferPtr(root->newTextureView(pixel, TextureType2D, {0,0}, {0,1})); });
        reject([&] { NS::TransferPtr(root->newTextureView(pixel, TextureType2D, {0,1}, {0,2})); });
        reject([&] { NS::TransferPtr(root->newTextureView(pixel, TextureType2D, {0,1}, {1,~UInteger(0)})); });
    }
    // Only the leaf owns its chain now. Draw through different ancestors,
    // read through the leaves, and check another slice remains untouched.
    for (unsigned i = 0; i < 2; ++i) {
        auto middle = leaf[i]->parentTexture()->parentTexture();
        auto root = middle->parentTexture();
        if (!root || root->arrayLength() != 4 || middle->parentRelativeLevel() != 1 ||
            middle->parentRelativeSlice() != 1)
            throw std::runtime_error("View lost its immediate parent");
        auto dest = pass->colorAttachments()->object(i);
        dest->setTexture(i ? middle : root);
        dest->setLevel(i ? 1 : 2);
        dest->setSlice(2);
        dest->setDepthPlane(0);
        dest->setLoadAction(LoadActionClear);
        dest->setStoreAction(StoreActionStore);
        dest->setClearColor(i ? ClearColor{1,0,0,0} : ClearColor{0,0,1,0});
    }
    if (a->level() != 2 || b->level() != 1 || a->slice() != 2 || b->slice() != 2 || a->depthPlane())
        throw std::runtime_error("Attachment selectors");
    auto cmd = queue->commandBuffer();
    reject([&] { a->setDepthPlane(1); });
    b->setSlice(3);
    reject([&] { cmd->renderCommandEncoder(pass); });
    b->setSlice(2);
    a->setLevel(3);
    reject([&] { cmd->renderCommandEncoder(pass); });
    a->setLevel(1);
    reject([&] { cmd->renderCommandEncoder(pass); });
    if (cmd->recordedCommandCount()) throw std::runtime_error("Invalid pass left records behind");
    a->setLevel(2);
    auto draw = cmd->renderCommandEncoder(pass);
    for (auto dest : {a, b}) {
        dest->setTexture(nullptr);
        dest->setLevel(0);
        dest->setSlice(0);
    }
    draw->setRenderPipelineState(pipeline);
    draw->setViewport({0, 0, w, h, 0, 1});
    draw->drawPrimitives(PrimitiveTypeTriangle, 0, 3);
    draw->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    if (cmd->status() != CommandBufferStatusCompleted) throw std::runtime_error("MRT command failed");
    for (unsigned i = 0; i < 2; ++i) {
        std::array<uint32_t, w*h> pixels{};
        leaf[i]->getBytes(pixels.data(), w*4, {0,0,w,h}, 0);
        for (auto value : pixels)
            if (value != (i ? 0xffff00ffu : 0x00ff00ffu))
                throw std::runtime_error("Wrong subresource rendered");
        auto root = leaf[i]->parentTexture()->parentTexture()->parentTexture();
        root->getBytes(pixels.data(), w*4, sizeof pixels, {0,0,w,h}, 2, 1);
        if (pixels != marker) throw std::runtime_error("Adjacent slice modified");
    }
    std::puts("PASS nested views, retained parents, nonzero MRT mips and slices, neighboring slices");
}
} // namespace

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
        layeredClear(dev.get(), queue.get());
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
        Viewport views[] = {{0, 0, n, n, 0, 1}, {0, 0, 1, 1, 0, 1}};
        ScissorRect rects[] = {{0, 0, n, n}, {0, 0, 1, 1}};
        reject([&] { draw->setViewports(views, 17); });
        reject([&] { draw->setScissorRects(rects, 0); });
        draw->setViewports(views, 2);
        draw->setScissorRects(rects, 2);
        views[0] = views[1];
        rects[0] = rects[1];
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
        subresources(dev.get(), queue.get(), pipeline.get());
        normalizedAttachment<uint32_t>(dev.get(), queue.get(), PixelFormatRGB10A2Unorm,
                                       1023u | (256u << 10) | (767u << 20) | (3u << 30));
        normalizedAttachment<uint64_t>(dev.get(), queue.get(), PixelFormatRGBA16Unorm, 0xffffbfff4000ffffULL);
        std::puts("PASS RGB10A2Unorm and RGBA16Unorm packed uploads, views, clears and padded readback");
        compressedMips(dev.get());
        cubeFaces(dev.get());
        managedTexture(dev.get(), queue.get());
        copyMipChains(dev.get(), queue.get());
        return 0;
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
