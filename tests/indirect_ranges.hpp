// Included from indirect.cpp to reuse the same compiled vertex and fragment stages.
#include <algorithm>
#include <chrono>
#include <vector>

static void testRanges(MTL::Device *device, RMRef queue, RMRef pipeline, RMRef target, RMRef result,
                       RMRef indices, bool requireMultiDraw) {
    constexpr uint32_t w = 1920, h = 1080, n = 4096;
    std::vector<uint32_t> words(3, 0);
    std::vector<RMRecord> draws;
    for (uint32_t i = 0; i < n; ++i) {
        draws.push_back({RMOp::DrawIndirect, MTL::PrimitiveTypeTriangle, {}, {}, {words.size() * 4}});
        words.insert(words.end(), {3, 1, 0, i});
    }
    for (uint32_t i = 0; i < n; ++i) {
        // Keep a hole between two dense runs. A zero-count record here is
        // deliberately absent from the Metal stream.
        if (i == n/2) words.insert(words.end(), {0, 0, 0, 0, 0});
        if (i == n/4) draws.push_back({RMOp::UseRender, 0, pipeline});
        draws.push_back({RMOp::DrawIndexedIndirect, MTL::PrimitiveTypeTriangle, indices, {},
                         {MTL::IndexTypeUInt16, 2, words.size() * 4}});
        words.insert(words.end(), {3, 1, 1, uint32_t(-1), n + i});
    }

    const auto bytes = words.size() * 4;
    auto source = own(device->newBuffer(words.data(), bytes, MTL::ResourceStorageModeShared));
    auto args = own(device->newBuffer(bytes, MTL::ResourceStorageModePrivate));
    std::vector<RMRecord> records = {
        {RMOp::Blit},
        {RMOp::CopyBuffer, 0, source->native(), args->native(), {0, 0, bytes}},
        {RMOp::End},
        {RMOp::Render, 0, target, {}, {2, 1}, {0, 0, 0, 1}},
        {RMOp::UseRender, 0, pipeline},
    };
    for (auto &r : draws) {
        if (r.op == RMOp::DrawIndirect) r.a = args->native();
        if (r.op == RMOp::DrawIndexedIndirect) r.b = args->native();
        records.push_back(r);
    }
    const size_t end = records.size();
    records.insert(records.end(), {
        {RMOp::End}, {RMOp::Blit},
        {RMOp::Download, 0, target, result, {0, w*4, 0, w, h, 1}},
        {RMOp::End}
    });

    // The last invalid record must not turn into a successful truncated draw or
    // blame a valid earlier record. A failed recording must not publish counts.
    auto invalid = records;
    auto last = invalid[end-1];
    last.args[2] = bytes;
    invalid.insert(invalid.begin()+end, last);
    uint64_t profile[2] = {31, 37};
    if (auto *bad = rm_record_profiled(queue, invalid.data(), invalid.size(), profile)) {
        rm_destroy(bad);
        throw std::runtime_error("out-of-bounds indirect record accepted");
    }
    auto error = std::string(rm_last_error());
    if (error.find("command " + std::to_string(end) + " (") != 0 ||
        error.find("IndirectArgumentsPastEnd") == std::string::npos ||
        profile[0] != 31 || profile[1] != 37)
        throw std::runtime_error("indirect record failure lost its ordinal: " + error);

    std::vector<double> times;
    using Clock = std::chrono::steady_clock;
    for (int j = 0; j < 24; ++j) {
        auto t = Clock::now();
        std::unique_ptr<RMHandle, decltype(&rm_destroy)> cmd(
            rm_record_profiled(queue, records.data(), records.size(), profile), rm_destroy);
        double elapsed = std::chrono::duration<double, std::micro>(Clock::now() - t).count();
        if (!cmd) throw std::runtime_error(rm_last_error());
        if (j >= 3) times.push_back(elapsed);
        if (!rm_commit(cmd.get(), [](void *) {}, nullptr) || !rm_wait(cmd.get(), false)
            || rm_status(cmd.get()) != 4)
            throw std::runtime_error("indirect submission failed");
        if ((requireMultiDraw && !profile[1]) || (profile[1] == 0) != (profile[0] == 0) ||
            profile[1]*2 > profile[0] || profile[0] > 2*n-4 ||
            (profile[1] && profile[1] < 4))
            throw std::runtime_error("wrong number of multi-draw commands");
        auto pixels = static_cast<const uint32_t *>(rm_contents(result));
        if (!pixels) throw std::runtime_error("missing range readback");
        for (uint32_t i = 0; i < w*h; ++i) {
            const uint32_t x = i%w - 460, y = i/w - 40;
            const bool inside = x < 1000 && y < h && y*1000+x < 2*n;
            if (pixels[i] != (inside ? 0xffffffffu : 0xff000000u))
                throw std::runtime_error("range pixel mismatch at " + std::to_string(i));
        }
    }
    std::sort(times.begin(), times.end());
    std::printf("Ranges: %u draws, %llu grouped into %llu commands, median record %.2f us, "
                "24 identical readbacks, out-of-bounds rejected\n", 2*n,
                static_cast<unsigned long long>(profile[0]),
                static_cast<unsigned long long>(profile[1]), times[times.size()/2]);
}
