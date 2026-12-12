// Test harness for upstream PebbleCore's mesh stream and the unmodified chunk shaders.
#include <ReverseMolten/API.hpp>
#include <array>
#include <algorithm>
#include <cstring>
#include <cmath>
#include <fstream>
#include <iostream>
#include <memory>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>
using namespace std;
using Obj=unique_ptr<RMHandle,decltype(&rm_destroy)>;
static Obj own(RMHandle* h){
    if(!h) throw runtime_error(rm_last_error());
    return Obj(h,rm_destroy);
}
static void need(bool ok,const char* what){if(!ok)throw runtime_error(what);}
static vector<uint8_t> readFile(const char* file){
    ifstream in(file,ios::binary|ios::ate);
    need(in.good()&&in.tellg()>0&&in.tellg()<256*1024*1024,file);
    vector<uint8_t> bytes(in.tellg());in.seekg(0);in.read((char*)bytes.data(),bytes.size());
    need(in.good(),file);return bytes;
}
static Obj device(){
    for(int i=0;i<8;i++){
        auto p=rm_device(i);if(!p)break;
        auto d=own(p);
        if(strstr(rm_name(p),"4060"))return d;
    }
    throw runtime_error("RTX 4060 required");
}
constexpr int W=1280,H=720;
using F4=array<float,4>;
struct Section{F4 xyz;unsigned offset,first,count,cut;};
struct Scene {
    Obj dev=device();
    RMRef d=dev.get();
    Obj queue=own(rm_object(d,1,32));
    Obj color=own(rm_texture(d,80,W,H,5,0,1));
    Obj depth=own(rm_texture(d,252,W,H,4,2,1));
    Obj shadow=own(rm_texture(d,252,4,4,5,2,1));
    Obj sampler=own(rm_sampler(d,0,0,0,2,2));
    Obj compare=own(rm_sampler_compare(d,0,0,0,0,0,3));
    Obj ps{nullptr,rm_destroy},atlas{nullptr,rm_destroy},mesh{nullptr,rm_destroy};
    Obj sky{nullptr,rm_destroy};
    vector<Section> sections;
    struct Block {Section sec; unsigned capacity;};
    map<array<int,4>,Block> slots;
    unsigned head=0;
    static constexpr unsigned arenaSize=48*1024*1024;
    uint8_t* mapped=nullptr;
    unsigned layers=0;
    vector<uint32_t> pixels=vector<uint32_t>(W*H);
    Scene(){
        cout<<"Vulkan device="<<rm_name(d)<<endl;
        auto library=readFile("build/Pebble.metallib");
        auto lib=own(rm_library(d,library.data(),library.size(),0));
        auto vs=own(rm_function(lib.get(),"chunk_vs")),fs=own(rm_function(lib.get(),"chunk_fs"));
        RMGraphics g{};g.pixel=80;
        unsigned fmt[]={30,29,36,36},offs[]={0,12,20,24};
        for(unsigned i=0;i<4;i++){g.attributes[i][0]=fmt[i];g.attributes[i][1]=offs[i];}
        g.layouts[0][0]=28;g.layouts[0][1]=1;g.layouts[0][2]=1;
        ps=own(rm_pipeline_depth(d,vs.get(),fs.get(),&g,252));
        auto sv=own(rm_function(lib.get(),"sky_vs")),sf=own(rm_function(lib.get(),"sky_fs"));
        RMGraphics plain{};plain.pixel=80;
        sky=own(rm_pipeline_depth(d,sv.get(),sf.get(),&plain,252));
        cout<<"chunk_vs + chunk_fs, Depth32Float pipeline OK"<<endl;
        auto tiles=readFile("out/world-test/atlas.rgba");
        layers=tiles.size()/1024;
        need(layers>0&&layers<=2048&&layers*1024==tiles.size(),"bad atlas");
        atlas=own(rm_texture_layers(d,70,16,16,1,0,1,layers));
        for(unsigned i=0;i<layers;i++)
            if(!rm_region_slice(atlas.get(),true,0,0,0,16,16,64,tiles.data()+i*1024,1024,i))throw runtime_error(rm_last_error());
        cout<<"procedural atlas layers="<<layers<<endl;
    }
    void upload(const vector<uint8_t>& data){
        need(data.size()>=4,"missing terrain header");
        bool full=memcmp(data.data(),"PBL2",4)==0;
        need(full||memcmp(data.data(),"PBD2",4)==0,"wrong terrain version");
        if(full){slots.clear();head=0;}
        if(!mesh){
            mesh=own(rm_buffer(d,arenaSize,0,nullptr));
            mapped=static_cast<uint8_t*>(rm_contents(mesh.get()));need(mapped,"map mesh buffer");
        }
        auto word=[&](size_t pos){uint32_t v;memcpy(&v,&data.at(pos),4);return v;};
        unsigned total=0,cutouts=0;
        for(size_t k=4;k<data.size();){
            need(data.size()-k>=24,"truncated section");
            F4 origin{float(int(word(k))),float(int(word(k+4))),float(int(word(k+8))),0};
            unsigned n=word(k+12),m=word(k+16),cut=word(k+20);
            k+=24;
            need(n&&n%7==0&&m&&m%3==0&&cut<=1&&uint64_t(n)+m<=(data.size()-k)/4,"invalid section");
            for(unsigned j=0;j<m;j++)need(word(k+4*(n+j))<n/7,"index out of range");
            for(unsigned j=5;j<n;j+=7)need((word(k+4*j)&4095)<layers,"layer out of range");
            auto key=array<int,4>{int(cut),int(origin[0]),int(origin[1]),int(origin[2])};
            auto&slot=slots[key];
            const unsigned bytes=4*(n+m);
            if(slot.capacity<bytes){
                const unsigned cap=(bytes+4095)&~4095u;
                need(cap<=arenaSize,"mesh too large");
                if(head>arenaSize-cap){
                    // Repack before growing. Only touched between completed GPU submissions.
                    vector<uint8_t> old(mapped,mapped+head);head=0;
                    for(auto& [id,b]:slots)if(id!=key){
                        need(b.capacity<=arenaSize-head,"mesh exceeds capacity");
                        memcpy(mapped+head,old.data()+b.sec.offset,b.capacity);
                        b.sec.first=head+(b.sec.first-b.sec.offset);b.sec.offset=head;head+=b.capacity;
                    }
                    need(head<=arenaSize-cap,"mesh arena full");
                }
                slot.sec.offset=head;head+=cap;slot.capacity=cap;
            }
            const unsigned start=slot.sec.offset;
            memcpy(mapped+start,&data[k],bytes);
            slot.sec={origin,start,start+4*n,m,cut};
            total+=m;cutouts+=cut;
            k+=4*(n+m);
        }
        sections.clear();
        for(auto& item:slots)sections.push_back(item.second.sec);
        need(sections.size()<5000,"bad section count");
        if(full)cout<<"sections="<<sections.size()<<" cutout="<<cutouts<<" indices="<<total<<" triangles="<<total/3<<endl;
    }
    void frame(float yaw,float tilt,float scale,bool backwards=false,const float* camera=nullptr){
        float c=cosf(yaw),s=sinf(yaw),t=sinf(tilt),u=cosf(tilt),a=scale*H/W;
        // Orthographic diagnostic camera projected about spawn. Metal depth is [0,1].
        array<F4,12> shared{{
            {c*a,-s*t*scale,-s*u/512,0},{0,u*scale,-t/512,0},{-s*a,-c*t*scale,-c*u/512,0},{0,0,.5f,1},
            {1,0,0,0},{0,1,0,0},{0,0,1,0},{0,0,0,1},
            {1,.65f,.16f,0},{50,140,.3f,1},{.58f,.77f,.94f,1},{0,0,0,0}}};
        if(camera){
            const float f=1/tanf(camera[5]*.00872664626f),b=f*H/W;
            const float z=256.f/(256.f-.05f);
            shared[0]={-c*b,-s*t*f,-s*u*z,-s*u};
            shared[1]={0,u*f,-t*z,-t};
            shared[2]={-s*b,c*t*f,c*u*z,c*u};
            shared[3]={0,0,-.05f*z,0};
            shared[9]={20,40,.3f,1};
        }
        vector<F4> origins;
        origins.reserve(sections.size());
        vector<RMRecord> r;
        r.reserve(4*sections.size()+16);
        auto cmd=[&](RMOp op,RMRef res=nullptr,unsigned slot=0)->RMRecord&{
            auto &z=r.emplace_back();z.op=op;z.a=res;z.slot=slot;return z;
        };
        auto bytes=[&](RMOp op,unsigned slot,const auto& value){
            auto&z=cmd(op,nullptr,slot);z.data=(const uint8_t*)&value;z.len=sizeof value;
        };
        auto&pass=cmd(RMOp::Render,color.get());pass.b=depth.get();
        pass.args[0]=2;pass.args[1]=1;pass.args[3]=2;pass.args[4]=0;pass.args[5]=1;pass.args[6]=1;
        pass.floats[0]=.58;pass.floats[1]=.77;pass.floats[2]=.94;pass.floats[3]=1;pass.floats[4]=1;
        auto&vp=cmd(RMOp::Viewport);vp.floats[2]=W;vp.floats[3]=H;vp.floats[5]=1;
        array<F4,8> skyData{};
        if(camera){
            float f=tanf(camera[5]*.00872664626f),b=f*W/H;
            skyData={{{-c*b,0,-s*b,0},{-s*t*f,u*f,c*t*f,0},{-s*u,-t,c*u,-.95f},
                      {-s*u,-t,c*u,1},{.18f,.42f,.85f,0},{.58f,.77f,.94f,0},
                      {1,.82f,.62f,.14f},{-.3f,.5f,.8f,0}}};
            cmd(RMOp::UseRender,sky.get());
            bytes(RMOp::VertexBytes,1,skyData);bytes(RMOp::FragmentBytes,1,skyData);
            auto&dr=cmd(RMOp::Draw,nullptr,3);dr.args[1]=3;dr.args[2]=1;
        }
        cmd(RMOp::UseRender,ps.get());
        bytes(RMOp::VertexBytes,1,shared);bytes(RMOp::FragmentBytes,1,shared);
        cmd(RMOp::FragmentTexture,atlas.get());cmd(RMOp::FragmentSampler,sampler.get());
        cmd(RMOp::FragmentTexture,shadow.get(),1);cmd(RMOp::FragmentSampler,compare.get(),1);
        for(size_t i=0;i<sections.size();i++){
            auto sec=sections[backwards?sections.size()-1-i:i];
            F4 xyz=sec.xyz;
            if(camera){
                for(int j=0;j<3;j++)xyz[j]-=camera[j];
                float x=xyz[0]+8,y=xyz[1]+8,z=xyz[2]+8;
                float front=(-s*x+c*z)*u-y*t,side=-c*x-s*z,up=(-s*x+c*z)*t+y*u;
                const float f=tanf(camera[5]*.00872664626f);
                if(front < -14 || fabsf(side)>(front+14)*f*W/H+14 || fabsf(up)>(front+14)*f+14)continue;
            }else{xyz[0]-=8;xyz[1]-=84;xyz[2]+=104;}
            origins.push_back(xyz);
            bytes(RMOp::VertexBytes,2,origins.back());
            cmd(RMOp::VertexBuffer,mesh.get()).args[0]=sec.offset;
            auto&dr=cmd(RMOp::DrawIndexed,mesh.get(),3);
            dr.args[0]=sec.count;dr.args[1]=1;dr.args[2]=sec.first;dr.args[3]=1;
        }
        cmd(RMOp::End);
        auto cb=own(rm_record(queue.get(),r.data(),r.size()));
        if(!rm_commit(cb.get(),[](void*){},nullptr)||!rm_wait(cb.get(),false)||rm_status(cb.get())!=4)
            throw runtime_error(rm_last_error());
        if(!rm_region(color.get(),false,0,0,0,W,H,W*4,pixels.data(),pixels.size()*4))throw runtime_error(rm_last_error());
    }
};
#ifndef PEBBLE_LIVE
static void test(Scene& game){
    game.upload(readFile("out/world-test/terrain.bin"));
    vector<uint32_t> baseline;
    for(int i=0;i<4;i++){
        game.frame(i==1?-.47f:.58f,.64f,.024f,i==3);
        if(!i)baseline=game.pixels;
        unsigned diff=0;
        for(size_t p=0;p<baseline.size();p++)diff+=baseline[p]!=game.pixels[p];
        set<uint32_t> colors(game.pixels.begin(),game.pixels.end());
        cout<<"frame="<<i<<" colors="<<colors.size()<<" deltaVsFirst="<<diff<<endl;
        if(i<2)ofstream("out/terrain"+to_string(i)+".bgra",ios::binary).write((char*)game.pixels.data(),W*H*4);
        need(colors.size()>100,"flat draw");
        if(i==1)need(diff>50000,"camera did not move");
        if(i==2)need(diff==0,"unstable frame");
        if(i==3)need(diff<5000,"draw order affected visibility");
    }
    cout<<"PASS PebbleCore mesh -> Metal chunk shaders -> Vulkan"<<endl;
}
int main()try{Scene scene;test(scene);return 0;}catch(const exception& e){cerr<<"FAIL "<<e.what()<<endl;return 1;}
#endif
