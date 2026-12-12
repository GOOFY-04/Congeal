// Small offscreen host for the guest MTKView. All handles passed here are
// owned by the compatibility runtime. Never use a guest integer as a native pointer.
#include <ReverseMolten/API.hpp>
#include <cstring>
#include <stdexcept>
#include <string>
#include <cstdint>
#include <memory>
static auto own(RMHandle* t){
    if(!t)throw std::runtime_error(rm_last_error());
    return std::unique_ptr<RMHandle,decltype(&rm_destroy)>(t,rm_destroy);
}
static thread_local std::string lastError;
extern "C" __declspec(dllexport) const char* frameError(){return lastError.c_str();}
extern "C" __declspec(dllexport) int guestFrame(RMHandle *device, RMHandle *vertex, RMHandle *fragment,
        const void *vs,int vsize,const void *fs,int fsize,int start,int count,
        unsigned char* pixels,unsigned bytes)try{
    if(!device||!vertex||!fragment||!pixels||bytes!=320*180*4||vsize!=128||fsize!=128||count!=3||start!=0)
        throw std::invalid_argument("invalid diagnostic frame");
    constexpr int W=320,H=180;
    RMGraphics g{};g.pixel=80;
    auto queue=own(rm_object(device,1,64));
    auto color=own(rm_texture(device,g.pixel,W,H,5,0,1));
    auto ps=own(rm_pipeline(device,vertex,fragment,&g));
    RMRecord r[7]{};
    r[0].op=RMOp::Render;r[0].a=color.get();r[0].args[0]=2;r[0].args[1]=1;
    r[1].op=RMOp::UseRender;r[1].a=ps.get();
    r[2].op=RMOp::Viewport;r[2].floats[2]=W;r[2].floats[3]=H;r[2].floats[5]=1;
    r[3].op=RMOp::VertexBytes;r[3].slot=1;r[3].data=(const uint8_t*)vs;r[3].len=vsize;
    r[4].op=RMOp::FragmentBytes;r[4].slot=1;r[4].data=(const uint8_t*)fs;r[4].len=fsize;
    r[5].op=RMOp::Draw;r[5].slot=3;r[5].args[0]=start;r[5].args[1]=count;r[5].args[2]=1;
    r[6].op=RMOp::End;
    auto cb=own(rm_record(queue.get(),r,7));
    if(!rm_commit(cb.get(),[](void*){},nullptr)||!rm_wait(cb.get(),false)||rm_status(cb.get())!=4)
        throw std::runtime_error(rm_last_error());
    if(!rm_region(color.get(),false,0,0,0,W,H,W*4,pixels,bytes))throw std::runtime_error(rm_last_error());
    return 7;
}catch(const std::exception& e){lastError=e.what();return -1;}
