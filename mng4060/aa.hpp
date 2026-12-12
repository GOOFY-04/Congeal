// Adapter for MacNativeGames' totk_smaa.h and totk_fxaa_quality.h. See upstream/LICENSE.
#pragma once
#include <Metal/Metal.hpp>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ostream>
#include <map>
#include <vector>
#include <stdexcept>
#include "upstream/AreaTex.h"
#include "upstream/SearchTex.h"
#include "upstream/totk_fxaa_shader.h"
#include "upstream/totk_smaa_shader.h"
#include "generated/config.h"

namespace mng {
using namespace MTL;
using NS::TransferPtr;
template <class T> using Ptr = NS::SharedPtr<T>;
template <class T> Ptr<T> take(T *p, NS::Error **err = nullptr) {
    if (!p)
        throw std::runtime_error(err && *err ? (*err)->localizedDescription()->utf8String()
                                             : rm_last_error());
    return TransferPtr(p);
}
inline Ptr<Device> select4060(std::ostream &log) {
    for (unsigned i = 0; i < 8; i++) {
        auto h = rm_device(i);
        if (!h)
            continue;
        auto dev = take(new Device(h));
        log << "Vulkan device[" << i << "]=" << dev->name()->utf8String() << std::endl;
        if (std::strstr(dev->name()->utf8String(), "RTX 4060"))
            return dev;
    }
    throw std::runtime_error("NVIDIA RTX 4060 unavailable. Check your Vulkan driver.");
}
inline Ptr<Texture> texture(Device *d, PixelFormat format, unsigned w, unsigned h, StorageMode mode,
                            TextureUsage usage) {
    auto desc = TextureDescriptor::texture2DDescriptor(format, w, h, false);
    desc->setStorageMode(mode);
    desc->setUsage(usage);
    return take(d->newTexture(desc));
}
inline Ptr<Library> compile(Device *d, const char *code) {
    auto opt = take(CompileOptions::alloc()->init());
    opt->setFastMathEnabled(false);
    NS::Error *e = nullptr;
    return take(d->newLibrary(NS::String::string(code), opt.get(), &e), &e);
}
inline Ptr<RenderPipelineState> pipeline(Device *d, Library *lib, const char *vs, const char *fs,
                                         PixelFormat fmt, VertexDescriptor *vd = nullptr) {
    auto vert = take(lib->newFunction(NS::String::string(vs)));
    auto frag = take(lib->newFunction(NS::String::string(fs)));
    auto desc = take(RenderPipelineDescriptor::alloc()->init());
    desc->setVertexFunction(vert.get());
    desc->setFragmentFunction(frag.get());
    desc->setVertexDescriptor(vd);
    desc->colorAttachments()->object(0)->setPixelFormat(fmt);
    NS::Error *e = nullptr;
    return take(d->newRenderPipelineState(desc.get(), &e), &e);
}
class AntiAlias {
    Device *d;
    Ptr<Library> fx, smaa;
    Ptr<Texture> area, search, edge, weight;
    Ptr<SamplerState> linear, point;
    Ptr<Buffer> flags[2], params[4][2];
    std::map<std::pair<unsigned, unsigned>, Ptr<RenderPipelineState>> states;
    RenderPipelineState *state(unsigned fn, PixelFormat f) {
        auto &ps = states[{fn, unsigned(f)}];
        if (!ps) {
            static const char *names[] = {"smaa_edge", "smaa_weight", "smaa_blend", "fxq_fs"};
            bool q = fn == 3;
            auto &lib = q ? fx : smaa;
            if (!lib)
                lib = compile(d, q ? totk_fxaa_quality_msl : totk_smaa_msl);
            ps = pipeline(d, lib.get(), q ? "fxq_vs" : "smaa_vs", names[fn], f);
        }
        return ps.get();
    }
    void pass(CommandBuffer *cb, unsigned fn, unsigned quality, Texture *dst, Texture *t0,
              Texture *t1 = nullptr, Texture *t2 = nullptr) {
        auto ps = state(fn, dst->pixelFormat());
        auto pass = RenderPassDescriptor::renderPassDescriptor();
        auto a = pass->colorAttachments()->object(0);
        a->setTexture(dst);
        a->setLoadAction(fn == 0 ? LoadActionClear : LoadActionDontCare);
        a->setClearColor({0, 0, 0, 0});
        a->setStoreAction(StoreActionStore);
        auto enc = cb->renderCommandEncoder(pass);
        enc->setRenderPipelineState(ps);
        enc->setFragmentTexture(t0, 0);
        if (t1)
            enc->setFragmentTexture(t1, 1);
        if (t2)
            enc->setFragmentTexture(t2, 2);
        enc->setFragmentSamplerState(linear.get(), 0);
        if (fn != 3)
            enc->setFragmentSamplerState(point.get(), 1);
        unsigned srgb = t0->pixelFormat() == PixelFormatRGBA8Unorm_sRGB ||
                        t0->pixelFormat() == PixelFormatBGRA8Unorm_sRGB;
        enc->setFragmentBuffer(fn == 3 ? flags[srgb].get() : params[quality][srgb].get(), 0, 0);
        enc->setViewport({0, 0, double(dst->width()), double(dst->height()), 0, 1});
        enc->drawPrimitives(PrimitiveTypeTriangle, 0, 3);
        enc->endEncoding();
    }

  public:
    explicit AntiAlias(Device *device) : d(device) {
        auto sd = take(SamplerDescriptor::alloc()->init());
        point = take(d->newSamplerState(sd.get()));
        sd->setMinFilter(SamplerMinMagFilterLinear);
        sd->setMagFilter(SamplerMinMagFilterLinear);
        linear = take(d->newSamplerState(sd.get()));
        for (unsigned i = 0; i < 2; ++i) {
            flags[i] = take(d->newBuffer(&i, sizeof i, ResourceStorageModeShared));
            for (unsigned k = 0; k < 4; ++k) {
                auto p = smaa_config(k, i);
                params[k][i] = take(d->newBuffer(&p, sizeof p, ResourceStorageModeShared));
            }
        }
    }
    void render(CommandBuffer *cb, Texture *src, Texture *dst, int quality) {
        if (quality == -1) {
            pass(cb, 3, 0, dst, src);
            return;
        }
        if (quality < 0 || quality > 3)
            throw std::invalid_argument("unknown AA preset");
        if (!area) {
            area = texture(d, PixelFormatRG8Unorm, AREATEX_WIDTH, AREATEX_HEIGHT, StorageModeShared,
                           TextureUsageShaderRead);
            search = texture(d, PixelFormatR8Unorm, SEARCHTEX_WIDTH, SEARCHTEX_HEIGHT, StorageModeShared,
                             TextureUsageShaderRead);
            area->replaceRegion({0, 0, AREATEX_WIDTH, AREATEX_HEIGHT}, 0, areaTexBytes, AREATEX_PITCH);
            search->replaceRegion({0, 0, SEARCHTEX_WIDTH, SEARCHTEX_HEIGHT}, 0, searchTexBytes,
                                  SEARCHTEX_PITCH);
        }
        unsigned w = src->width(), h = src->height();
        if (!edge || !weight || edge->width() != w || edge->height() != h) {
            auto usage = TextureUsageShaderRead | TextureUsageRenderTarget;
            edge = texture(d, PixelFormatRG8Unorm, w, h, StorageModePrivate, usage);
            weight = texture(d, PixelFormatRGBA8Unorm, w, h, StorageModePrivate, usage);
        }
        pass(cb, 0, quality, edge.get(), src);
        pass(cb, 1, quality, weight.get(), edge.get(), area.get(), search.get());
        pass(cb, 2, quality, dst, src, weight.get());
    }
};
} // namespace mng
