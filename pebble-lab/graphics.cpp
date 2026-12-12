// Local diagnostic host for upstream Shaders.swift. No game assets or remote GPU.
#include "../mng4060/aa.hpp"
#include <iostream>
#include <fstream>
#include <array>
#include <algorithm>
#include <cstdint>
#include <set>
#include <string>
using namespace mng;
extern "C" void pebble_cloud(unsigned char *);
constexpr int W=800,H=450;
using F4=std::array<float,4>;
constexpr auto fmt=PixelFormatBGRA8Unorm;
static void require(bool ok,const char* s){if(!ok)throw std::runtime_error(s);}
static Ptr<RenderPipelineState> make(Device* d,Library* lib,const char* vs,const char* fs,bool blend=false){
    auto vert=take(lib->newFunction(NS::String::string(vs)));
    auto frag=take(lib->newFunction(NS::String::string(fs)));
    auto desc=take(RenderPipelineDescriptor::alloc()->init());
    desc->setVertexFunction(vert.get());desc->setFragmentFunction(frag.get());
    auto a=desc->colorAttachments()->object(0);a->setPixelFormat(fmt);
    if(blend){
        a->setBlendingEnabled(true);
        a->setSourceRGBBlendFactor(BlendFactorSourceAlpha);
        a->setDestinationRGBBlendFactor(BlendFactorOneMinusSourceAlpha);
        a->setSourceAlphaBlendFactor(BlendFactorOne);
        a->setDestinationAlphaBlendFactor(BlendFactorOneMinusSourceAlpha);
    }
    NS::Error *e=nullptr;
    auto ps=take(d->newRenderPipelineState(desc.get(),&e),&e);
    std::cout<<"pipeline "<<vs<<" + "<<fs<<" OK\n";
    return ps;
}
static RenderCommandEncoder* begin(CommandBuffer* cb,Texture* dst){
    auto pass=RenderPassDescriptor::renderPassDescriptor();
    auto a=pass->colorAttachments()->object(0);
    a->setTexture(dst);a->setLoadAction(LoadActionClear);
    a->setClearColor({0,0,0,1});a->setStoreAction(StoreActionStore);
    auto enc=cb->renderCommandEncoder(pass);enc->setViewport({0,0,W,H,0,1});
    return enc;
}
static unsigned run(){
    std::cout<<std::unitbuf;
    auto scope=take(NS::AutoreleasePool::alloc()->init());
    auto d=select4060(std::cout);auto q=take(d->newCommandQueue());
    std::cout<<"Selected GPU="<<d->name()->utf8String()<<std::endl;
    NS::Error *error=nullptr;
    auto lib=take(d->newLibrary(NS::String::string("build/Pebble.metallib"),&error),&error);
    std::ifstream names("build/functions.txt");
    int found=0;std::string name;
    while(names>>name){auto fn=take(lib->newFunction(NS::String::string(name.c_str())));++found;}
    std::cout<<"resolved "<<found<<" Metal entry points\n";require(found==30,"unexpected shader set");
    auto sky=make(d.get(),lib.get(),"sky_vs","sky_fs");
    auto sun=make(d.get(),lib.get(),"celestial_vs","celestial_fs",true);
    auto cloud=make(d.get(),lib.get(),"cloud_vs","cloud_fs",true);
    auto bloom=make(d.get(),lib.get(),"fs_vs","bloom_extract_fs");
    auto blur=make(d.get(),lib.get(),"fs_vs","blur_fs");
    auto comp=make(d.get(),lib.get(),"fs_vs","composite_fs");
    auto tex=[&](){return texture(d.get(),fmt,W,H,StorageModePrivate,TextureUsageRenderTarget|TextureUsageShaderRead);};
    auto scene=tex(),ping=tex(),pong=tex(),dst=tex();
    auto read=take(d->newBuffer(W*H*4,ResourceStorageModeShared));
    auto tile=texture(d.get(),PixelFormatRGBA8Unorm,128,128,StorageModeShared,TextureUsageShaderRead);
    std::vector<uint8_t> noise(128*128*4);
    pebble_cloud(noise.data());
    auto whites=std::count(noise.begin(),noise.end(),255);
    std::cout<<"Swift buildClouds white texels="<<(whites-128*128)/3<<"\n";
    require(whites>128*128&&whites<128*128*4,"Swift cloud generation failed");
    tile->replaceRegion({0,0,128,128},0,noise.data(),128*4);
    auto sd=take(SamplerDescriptor::alloc()->init());
    sd->setMinFilter(SamplerMinMagFilterLinear);sd->setMagFilter(SamplerMinMagFilterLinear);
    auto linear=take(d->newSamplerState(sd.get()));
    sd->setSAddressMode(SamplerAddressModeRepeat);sd->setTAddressMode(SamplerAddressModeRepeat);
    auto repeat=take(d->newSamplerState(sd.get()));
    std::vector<unsigned char> previous;
    for(int frame=0;frame<4;frame++){
        auto pool=take(NS::AutoreleasePool::alloc()->init());
        auto cb=q->commandBuffer();
        auto enc=begin(cb,scene.get());
        auto draw=[&](RenderPipelineState* ps,const void* data,size_t bytes,int n){
            enc->setRenderPipelineState(ps);enc->setVertexBytes(data,bytes,1);
            enc->setFragmentBytes(data,bytes,1);
            enc->drawPrimitives(PrimitiveTypeTriangle,0,n);
        };
        // Deliberately chosen diagnostic uniforms. Two lighting states, then cloud motion only.
        bool dusk=frame!=0;
        F4 su[]={{1.3f,0,0,0},{0,.74f,0,0},{0,0,0,-.95f},{0,.2f,-1,1},
            dusk?F4{.15f,.19f,.45f,0}:F4{.12f,.42f,.85f,0},
            dusk?F4{.87f,.55f,.47f,0}:F4{.72f,.87f,1.f,0},
            {1,.45f,.18f,dusk?.85f:.1f},{.3f,.3f,-1,0}};
        draw(sky.get(),su,sizeof su,3);
        F4 cu[]={{1,0,0,0},{0,1,0,0},{0,0,1,0},{0,0,0,1},
            {.37f,dusk?.08f:.43f,.8f,.26f},{float(H)/W,0,0,0},{0,1,0,-1}};
        enc->setFragmentTexture(tile.get(),0);enc->setFragmentSamplerState(linear.get(),0);
        draw(sun.get(),cu,sizeof cu,6);
        // Perspective plane above the horizon, using the real procedural cloud texture.
        F4 pu[]={{.78f,0,0,0},{0,1.39f,0,0},{0,.22f,-.5f,-1},{0,0,0,0},
            {0,62,0,2048},{frame>=2?.13f:0.f,.824f,dusk?.81f:1.f,3400}};
        enc->setFragmentTexture(tile.get(),0);enc->setFragmentSamplerState(repeat.get(),0);
        draw(cloud.get(),pu,sizeof pu,6);
        enc->endEncoding();
        auto post=[&](RenderPipelineState* ps,Texture* src,Texture* dest,F4 tint,bool final){
            auto e=begin(cb,dest);
            e->setRenderPipelineState(ps);e->setFragmentTexture(src,0);e->setFragmentSamplerState(linear.get(),0);
            if(final){e->setFragmentTexture(ping.get(),1);e->setFragmentTexture(pong.get(),2);}
            F4 u[]={{.24f,0,0,0},tint,{0,0,0,0}};
            if(ps!=bloom.get())e->setFragmentBytes(u,sizeof u,1);
            e->drawPrimitives(PrimitiveTypeTriangle,0,3);e->endEncoding();
        };
        post(bloom.get(),scene.get(),ping.get(),{},false);
        post(blur.get(),ping.get(),pong.get(),{1.f/W,0,0,0},false);
        post(blur.get(),pong.get(),ping.get(),{0,1.f/H,0,0},false);
        post(comp.get(),scene.get(),dst.get(),{},true);
        auto blit=cb->blitCommandEncoder();
        blit->copyFromTexture(dst.get(),0,0,{0,0,0},{W,H,1},read.get(),0,W*4,W*H*4);
        blit->endEncoding();auto commands=cb->recordedCommandCount();
        cb->commit();cb->waitUntilCompleted();
        if(cb->status()!=CommandBufferStatusCompleted)
            throw std::runtime_error(cb->error()?cb->error()->localizedDescription()->utf8String():"GPU failed");
        auto px=(uint8_t*)read->contents();
        unsigned diff=0;std::set<unsigned> colors;
        for(unsigned i=0;i<4*W*H;i+=4){
            require(px[i+3]==255,"incorrect alpha");
            colors.insert((px[i]<<16)|(px[i+1]<<8)|px[i+2]);
            if(!previous.empty()&&std::memcmp(px+i,&previous[i],3))diff++;
        }
        std::cout<<"frame="<<frame<<" completed commands="<<commands<<" draws=7 distinct="<<colors.size()<<" changedPixels="<<diff<<"\n";
        std::ofstream("out/sky"+std::to_string(frame)+".bgra",std::ios::binary).write((const char*)px,W*H*4);
        require(colors.size()>100,"flat output");
        if(frame==1||frame==2)require(diff>1000,"scene variation missing");
        if(frame==3)require(diff==0,"identical input was not reproducible");
        previous.assign(px,px+W*H*4);
    }
    std::cout<<"PASS thebriangao/pebble atmosphere + postprocessing\n";
    return 0;
}
int main()try{return run();}catch(const std::exception& e){std::cerr<<"FAIL "<<e.what()<<"\n";return 1;}
