// Synthetic patterns and checks adapted from MacNativeGames/tests/smaa_gpu_probe.m.
// Copyright (c) 2026 MacNativeGames contributors, MIT, see upstream/LICENSE.
#include "aa.hpp"
#include <fstream>
#include <iostream>
#include <cstring>
#include <array>
using namespace mng;
static void require(bool v, const char *s) {
    if (!v)
        throw std::runtime_error(s);
}
static unsigned run(AntiAlias &aa, Device *dev, CommandQueue *queue, int quality, int pattern,
                    PixelFormat format) {
    auto pool = take(NS::AutoreleasePool::alloc()->init());
    unsigned w = pattern == 2 ? 192 : 128, h = 96;
    std::vector<unsigned char> input(w * h * 4), output(w * h * 4);
    for (unsigned y = 0; y < h; ++y)
        for (unsigned x = 0; x < w; ++x) {
            bool high = x > y * 3 / 2 + 12;
            unsigned v = pattern == 0 ? 96 : pattern == 1 ? (high ? 255 : 0) : (high ? 115 : 100);
            auto p = &input[(y * w + x) * 4];
            p[0] = p[1] = p[2] = v;
            p[3] = 128 + y % 128;
            if (pattern == 3) {
                p[0] = high ? 255 : 0;
                p[1] = high ? 0 : 76;
                p[2] = 0;
                if (format == PixelFormatBGRA8Unorm)
                    std::swap(p[0], p[2]);
            }
        }
    auto src =
        texture(dev, format, w, h, StorageModeShared, TextureUsageShaderRead | TextureUsageRenderTarget);
    auto dst =
        texture(dev, format, w, h, StorageModeShared, TextureUsageShaderRead | TextureUsageRenderTarget);
    src->replaceRegion({0, 0, w, h}, 0, input.data(), w * 4);
    auto cb = queue->commandBuffer();
    aa.render(cb, src.get(), dst.get(), quality);
    cb->commit();
    cb->waitUntilCompleted();
    require(cb->status() == CommandBufferStatusCompleted, "GPU status");
    dst->getBytes(output.data(), w * 4, {0, 0, w, h}, 0);
    if (pattern == 1 && format == PixelFormatRGBA8Unorm) {
        std::ofstream(std::string("output/edge-") +
                          (quality == -1 ? "fxaa" : "smaa" + std::to_string(quality)) + ".rgba",
                      std::ios::binary)
            .write((char *)output.data(), output.size());
        std::ofstream("output/edge-input.rgba", std::ios::binary)
            .write((char *)input.data(), input.size());
    }
    unsigned sum = 0;
    for (unsigned i = 0; i < output.size(); i += 4) {
        require(output[i + 3] == input[i + 3], "alpha changed");
        if (pattern != 3)
            require(output[i] == output[i + 1] && output[i + 1] == output[i + 2], "gray tint");
        for (unsigned j = 0; j < 3; ++j) {
            unsigned delta = std::abs(int(output[i + j]) - int(input[i + j]));
            if (pattern == 0)
                require(delta <= 1, "flat picture changed");
            sum += delta;
        }
    }
    if (pattern == 1)
        require(sum > 0, "edge was not filtered");
    return sum;
}
static void bctc(Device *d, CommandQueue *q) {
    std::ifstream in("upstream/nvn_bctc.metal", std::ios::binary);
    std::string src((std::istreambuf_iterator<char>(in)), {});
    auto lib = compile(d, src.c_str());
    auto fn = take(lib->newFunction(NS::String::string("bctc")));
    NS::Error *err = nullptr;
    auto pso = take(d->newComputePipelineState(fn.get(), &err), &err);
    constexpr unsigned n = 64;
    struct {
        uint32_t off, pitch, w, h, fmt, dst;
    } p = {16, 8 * 16 + 16, 32, 32, 0x143, 32};
    std::vector<uint8_t> blocks(16 + p.pitch * 8, 0xda), expected(p.dst + n * 64 + 32, 0xa7);
    for (unsigned i = 0; i < n; ++i) {
        auto b = &blocks[p.off + i / 8 * p.pitch + i % 8 * 16];
        for (unsigned j = 0; j < 8; ++j)
            b[j] = uint8_t(17 * (j + i));
        b[8] = 0;
        b[9] = 0xf8;
        b[10] = 0x1f;
        b[11] = 0;
        for (unsigned j = 12; j < 16; ++j)
            b[j] = 0xe4;
        for (unsigned k = 0; k < 16; k++) {
            auto v = &expected[p.dst + i * 64 + k * 4];
            v[0] = std::array<unsigned, 4>{255, 0, 170, 85}[k % 4];
            v[1] = 0;
            v[2] = 255 - v[0];
            v[3] = ((b[k / 2] >> ((k % 2) * 4)) & 15) * 17;
        }
    }
    auto upload = take(d->newBuffer(blocks.data(), blocks.size(), ResourceStorageModeShared));
    auto param = take(d->newBuffer(&p, sizeof p, ResourceStorageModeShared));
    auto source = take(d->newBuffer(blocks.size(), ResourceStorageModePrivate));
    auto output = take(d->newBuffer(expected.size(), ResourceStorageModeShared));
    std::memset(output->contents(), 0xa7, expected.size());
    auto cmd = q->commandBuffer();
    auto blit = cmd->blitCommandEncoder();
    blit->copyFromBuffer(upload.get(), 0, source.get(), 0, blocks.size());
    blit->endEncoding();
    auto compute = cmd->computeCommandEncoder();
    compute->setComputePipelineState(pso.get());
    compute->setBuffer(source.get(), 0, 0);
    compute->setBuffer(param.get(), 0, 1);
    compute->setBuffer(output.get(), 0, 2);
    compute->dispatchThreadgroups({1, 1, 1}, {8, 8, 1});
    compute->endEncoding();
    cmd->commit();
    cmd->waitUntilCompleted();
    require(cmd->status() == CommandBufferStatusCompleted, "bctc GPU failure");
    auto bytes = (uint8_t *)output->contents();
    for (unsigned i = 0; i < expected.size(); i++)
        if (bytes[i] != expected[i])
            throw std::runtime_error("BC2 mismatch at " + std::to_string(i));
    std::printf("BC2 PASS blocks=64 pixels=1024 guards=64 privateBlit=1\n");
}
int main(int argc, char **argv) try {
    setvbuf(stdout, nullptr, _IONBF, 0);
    auto pool = take(NS::AutoreleasePool::alloc()->init());
    auto d = select4060(std::cout);
    std::printf("GPU=%s\n", d->name()->utf8String());
    require(std::strstr(d->name()->utf8String(), "RTX 4060"), "expected RTX 4060");
    auto q = take(d->newCommandQueue());
    if (argc > 1 && std::string(argv[1]) == "bc2") {
        bctc(d.get(), q.get());
        return 0;
    }
    AntiAlias aa(d.get());
    const auto fixed = smaa_config(SMAA_HIGH, 0);
    require(fixed.blend == 1 && std::abs(fixed.threshold - .025f) < 1e-6f, "SMAA config");
    unsigned ok = 0, failed = 0;
    for (int k : {0, 1, 2, 3, -1})
        for (int pattern = 0; pattern < 4; ++pattern)
            for (auto format :
                 {PixelFormatRGBA8Unorm, PixelFormatRGBA8Unorm_sRGB, PixelFormatBGRA8Unorm}) {
                std::printf("%s quality=%d pattern=%d format=%d ", k < 0 ? "FXAA" : "SMAA", k, pattern,
                            int(format));
                try {
                    auto sum = run(aa, d.get(), q.get(), k, pattern, format);
                    std::printf("PASS sum=%u\n", sum);
                    ok++;
                } catch (const std::exception &e) {
                    std::printf("FAIL %s\n", e.what());
                    failed++;
                    if (failed >= 3 && ok == 0)
                        break;
                }
            }
    std::printf("AA passed=%u failed=%u expected=60\n", ok, failed);
    return (ok == 60 && failed == 0) ? 0 : 1;
} catch (const std::exception &e) {
    std::fprintf(stderr, "ERROR %s\n", e.what());
    return 1;
}
