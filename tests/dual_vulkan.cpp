// Run the same shaders and fixtures as dual_native.m through the public C ABI.
#include <ReverseMolten/API.hpp>
#include "dual_fixture.h"
#include <fcntl.h>
#include <io.h>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

static void check(bool ok, const char *stage) {
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", stage);
        exit(1);
    }
}

using Ref = std::unique_ptr<RMHandle, decltype(&rm_destroy)>;
static Ref own(RMHandle *p, const char *stage) {
    check(p != nullptr, stage);
    return Ref(p, rm_destroy);
}

static Ref library(RMRef device, const char *path, bool binary = false) {
    std::ifstream in(path, std::ios::binary);
    std::string source((std::istreambuf_iterator<char>(in)), {});
    check(!source.empty(), "source");
    return own(rm_library(device, source.data(), source.size(), binary ? 0 : 1),
               binary ? "binary-library" : "windows-compiler");
}

static Ref kernel(RMRef device, RMRef lib, const char *entry) {
    auto fn = own(rm_function(lib, entry), "function");
    return own(rm_pipeline(device, fn.get(), nullptr, nullptr), "compute-pipeline");
}

static Ref output(RMRef device, size_t bytes) {
    auto buf = own(rm_buffer(device, bytes, 0, nullptr), "buffer");
    auto data = rm_contents(buf.get());
    check(data, "shared-memory");
    memset(data, 0xff, bytes);
    return buf;
}

static void execute(RMRef queue, const std::vector<RMRecord>& ops) {
    auto cmd = own(rm_record(queue, ops.data(), ops.size()), "record");
    check(rm_commit(cmd.get(), [](void*){}, nullptr), "commit");
    check(rm_wait(cmd.get(), false) && rm_status(cmd.get()) == 4, "wait");
}

static void handles(RMRef device, RMRef queue, RMRef lib) {
    std::vector<Ref> textures;
    for (unsigned i = 0; i < 8; ++i) {
        auto t = own(rm_texture(device, 115, 2, 1, 1, 0, 1), "input-texture");
        uint16_t pair[8];
        texture_pair(i, pair);
        check(rm_region(t.get(), true, 0, 0, 0, 2, 1, 16, pair, sizeof pair), "upload");
        textures.push_back(std::move(t));
    }
    for (auto f : fixtures) {
        auto shader = kernel(device, lib, f.name);
        for (unsigned j = 0; j < 2; ++j) {
            auto sampler = own(rm_sampler(device, j, j, 0, 0, 0), "sampler");
            auto out = output(device, f.lanes*16);
            std::vector<RMRecord> ops = {{RMOp::Compute}, {RMOp::UseCompute, 0, shader.get()},
                                         {RMOp::ComputeBuffer, 0, out.get()}};
            for (unsigned i = 0; i < f.textures; ++i)
                ops.push_back({RMOp::ComputeTexture, i, textures[i].get()});
            ops.push_back({RMOp::ComputeSampler, 0, sampler.get()});
            ops.push_back({RMOp::Groups, 0, nullptr, nullptr, {1,1,1, f.lanes,1,1}});
            ops.push_back({RMOp::End});
            execute(queue, ops);
            emit(rm_contents(out.get()), f.lanes*16);
        }
    }
}

static void indirect(RMRef device, RMRef queue, RMRef lib) {
    auto compute = kernel(device, lib, "commands");
    auto vs = own(rm_function(lib, "tile"), "vertex");
    auto fs = own(rm_function(lib, "paint"), "fragment");
    RMGraphics desc{};
    desc.pixel = 80; // BGRA8Unorm
    auto pipe = own(rm_pipeline(device, vs.get(), fs.get(), &desc), "render-pipeline");
    auto frame = own(rm_texture(device, 80, WIDTH, HEIGHT, 4, 2, 1), "frame");
    auto args = own(rm_buffer(device, 64, 2, nullptr), "arguments");
    auto index = own(rm_buffer(device, sizeof indices, 0, indices), "index");
    auto result = output(device, FRAME_BYTES+4);
    execute(queue, {
        {RMOp::Compute}, {RMOp::UseCompute, 0, compute.get()}, {RMOp::ComputeBuffer, 0, args.get()},
        {RMOp::Groups, 0, nullptr, nullptr, {1,1,1, 1,1,1}}, {RMOp::End},
        {RMOp::Render, 0, frame.get(), nullptr, {2,1}, {0,0,0,1}},
        {RMOp::UseRender, 0, pipe.get()}, {RMOp::DrawIndirect, 3, args.get(), nullptr, {16}},
        {RMOp::DrawIndexedIndirect, 3, index.get(), args.get(), {0,2,32}}, {RMOp::End},
        {RMOp::Blit},
        {RMOp::Download, 0, frame.get(), result.get(), {0,WIDTH*4,0, WIDTH,HEIGHT,1}},
        {RMOp::CopyBuffer, 0, args.get(), result.get(), {0,FRAME_BYTES,4}}, {RMOp::End},
    });
    emit(rm_contents(result.get()), FRAME_BYTES+4);
}

#ifndef CORE_ONLY
static void views(RMRef device, RMRef queue, RMRef lib) {
    // Shared RGBA32Float render target with shader read/write and pixel format views.
    auto parent = own(rm_texture_layers(device, 125, 4, 4, 0x17, 0, 3, 2), "parent");
    auto upload = [&](unsigned level, unsigned slice, unsigned side, const float *data) {
        check(rm_region_slice(parent.get(), true, level, 0, 0, side, side, side*16,
                              const_cast<float*>(data), side*side*16, slice), "upload");
    };
    auto read = [&](unsigned level, unsigned slice, unsigned side) {
        float data[16];
        check(rm_region_slice(parent.get(), false, level, 0, 0, side, side, side*16,
                              data, side*side*16, slice), "readback");
        emit(data, side*side*16);
    };
    upload(1, 0, 2, adjacent);
    upload(2, 1, 1, last_mip);
    auto view = own(rm_texture_view(parent.get(), 125, 2, 1, 1, 1, 1), "texture-view");
    RMRecord clear{RMOp::Render, 0, parent.get(), nullptr, {2,1,1}, {0.625,0.75,0.125,1}};
    clear.args[11] = 1;
    execute(queue, {clear, {RMOp::End}});
    float pixels[16];
    check(rm_region(view.get(), false, 0, 0, 0, 2, 2, 32, pixels, sizeof(pixels)), "rendered-view");
    emit(pixels, sizeof(pixels));
    read(1, 0, 2);
    read(2, 1, 1);
    auto paint = kernel(device, lib, "paint_view");
    execute(queue, {
        {RMOp::Compute}, {RMOp::UseCompute, 0, paint.get()}, {RMOp::ComputeTexture, 0, view.get()},
        {RMOp::Groups, 0, nullptr, nullptr, {1,1,1, 2,2,1}}, {RMOp::End},
    });
    read(1, 1, 2);
    read(1, 0, 2);
    read(2, 1, 1);
    upload(1, 1, 1, update);
    parent.reset();
    auto sample = kernel(device, lib, "read_view");
    auto out = output(device, 64);
    execute(queue, {
        {RMOp::Compute}, {RMOp::UseCompute, 0, sample.get()}, {RMOp::ComputeTexture, 0, view.get()},
        {RMOp::ComputeBuffer, 0, out.get()},
        {RMOp::Groups, 0, nullptr, nullptr, {1,1,1, 2,2,1}}, {RMOp::End},
    });
    emit(rm_contents(out.get()), 64);
}

static void heap_view(RMRef device, RMRef queue, RMRef lib) {
    uint64_t req[2]{};
    check(rm_texture_requirements(device, 125, 4, 4, 5, 2, 3, 1, 2, req), "heap-requirements");
    auto heap = own(rm_private_heap(device, req[0]), "heap");
    auto parent = own(rm_heap_texture(heap.get(), 0, 125, 4, 4, 5, 3, 1, 2), "heap-parent");
    auto view = own(rm_texture_view(parent.get(), 125, 2, 1, 1, 0, 1), "heap-view");
    auto out = output(device, 64);
    execute(queue, {
        {RMOp::Render, 0, view.get(), nullptr, {2,1,0}, {0.75,0.5,0.25,1}}, {RMOp::End},
    });
    execute(queue, {
        {RMOp::Blit},
        {RMOp::Download, 0, parent.get(), out.get(), {0,32,0, 2,2,1, 0,0,0,1,0}}, {RMOp::End},
    });
    emit(rm_contents(out.get()), 64);
    execute(queue, {
        {RMOp::Render, 0, parent.get(), nullptr, {2,1,1}, {0.125,0.5,0.25,1}}, {RMOp::End},
    });
    parent.reset();
    heap.reset();
    auto sample = kernel(device, lib, "read_view");
    execute(queue, {
        {RMOp::Compute}, {RMOp::UseCompute, 0, sample.get()}, {RMOp::ComputeTexture, 0, view.get()},
        {RMOp::ComputeBuffer, 0, out.get()},
        {RMOp::Groups, 0, nullptr, nullptr, {1,1,1, 2,2,1}}, {RMOp::End},
    });
    emit(rm_contents(out.get()), 64);
}
#endif

int main(int argc, char **argv) {
    check((argc == 2 || argc == 3) && _setmode(_fileno(stdout), _O_BINARY) != -1, "arguments");
    Ref gpu(nullptr, rm_destroy);
    for (int i = 0; i < 8; ++i) {
        gpu.reset(rm_device(i));
        if (gpu && strstr(rm_name(gpu.get()), argv[1])) break;
        gpu.reset();
    }
    check(gpu != nullptr, "device");
    fprintf(stderr, "GPU %s\n", rm_name(gpu.get()));
    auto queue = own(rm_object(gpu.get(), 1, 8), "queue");
    const bool archived = argc == 3 && !strcmp(argv[2], "--archive");
    handles(gpu.get(), queue.get(), library(gpu.get(), archived ? "joins.metallib" : "handle_joins.metal", archived).get());
    indirect(gpu.get(), queue.get(), library(gpu.get(), archived ? "draw.metallib" : "indirect.metal", archived).get());
#ifndef CORE_ONLY
    auto lib = library(gpu.get(), archived ? "views.metallib" : "dual_views.metal", archived);
    views(gpu.get(), queue.get(), lib.get());
    heap_view(gpu.get(), queue.get(), lib.get());
#endif
    if (!archived && argc == 3) indirect(gpu.get(), queue.get(), library(gpu.get(), argv[2], true).get());
    return fflush(stdout) == 0 ? 0 : 23;
}
