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

    // Describe the same private argument stream using a head and logical
    // length for each dense region, including both sides of the state setter.
    std::vector<RMRecord> heads;
    std::vector<uint32_t> lengths;
    for (size_t i = 0; i < records.size();) {
        const auto &row = records[i];
        uint32_t count = 1;
        if (row.op == RMOp::DrawIndirect) count = n;
        if (row.op == RMOp::DrawIndexedIndirect) count = i < 6 + n + n/2 ? n/4 : n/2;
        heads.push_back(row);
        lengths.push_back(count);
        i += count;
    }
    if (heads.size() != 14 || lengths[5] != n || lengths[6] != n/4 || lengths[7] != 1 ||
        lengths[8] != n/4 || lengths[9] != n/2)
        throw std::runtime_error("invalid test ranges");
    auto reject = [&](const uint32_t *runs, const std::string &reason) {
        if (auto *bad = rm_record_runs(queue, heads.data(), heads.size(), runs, profile)) {
            rm_destroy(bad);
            throw std::runtime_error("invalid indirect run accepted");
        }
        auto message = std::string(rm_last_error());
        if (profile[0] != 31 || profile[1] != 37 || message.find(reason) == std::string::npos)
            throw std::runtime_error("wrong indirect run failure: " + message);
    };
    reject(nullptr, "missing run lengths");
    auto altered = lengths;
    altered[5] = 0;
    reject(altered.data(), "command 5: invalid run length");
    altered[5] = 65536;
    reject(altered.data(), "command 5: invalid run length");
    altered = lengths;
    altered[7] = 2;
    reject(altered.data(), "command " + std::to_string(5+n+n/4) + ": only indirect");
    altered = lengths;
    ++altered[9];
    reject(altered.data(), "command " + std::to_string(end) + " (opcode 46)");
    auto lastOffset = heads[9].args[2];
    heads[9].args[2] = UINT64_MAX-20;
    reject(lengths.data(), "command " + std::to_string(end-n/2+2) + ": indirect offset overflow");
    heads[9].args[2] = lastOffset;
    auto oldOp = heads[10].op;
    heads[10].op = static_cast<RMOp>(0xffff);
    reject(lengths.data(), "command " + std::to_string(end) + " (opcode ");
    heads[10].op = oldOp;

    // A capture flush mid-run must not fragment the Vulkan range. Check
    // both the exact logical ordinal on failure and the submitted counts.
    auto split = heads[5];
    split.args[0] += 2049u*16;
    heads.insert(heads.begin()+6, split);
    lengths[5] = 2049;
    lengths.insert(lengths.begin()+6, n-2049);
    heads[11].op = static_cast<RMOp>(0xffff);
    reject(lengths.data(), "command " + std::to_string(end) + " (opcode ");
    heads[11].op = oldOp;
    if (rm_commit_unobserved(queue) ||
        std::string(rm_last_error()).find("command buffer required") == std::string::npos)
        throw std::runtime_error("commit accepted a non-command handle");
    uint64_t expected[2]{};
    for (bool packed : {false, true}) {
        std::vector<double> times;
        using Clock = std::chrono::steady_clock;
        for (int j = 0; j < 24; ++j) {
            auto t = Clock::now();
            std::unique_ptr<RMHandle, decltype(&rm_destroy)> cmd(
                packed ? rm_record_runs(queue, heads.data(), heads.size(), lengths.data(), profile)
                       : rm_record_profiled(queue, records.data(), records.size(), profile), rm_destroy);
            double elapsed = std::chrono::duration<double, std::micro>(Clock::now() - t).count();
            if (!cmd) throw std::runtime_error(rm_last_error());
            if (j >= 3) times.push_back(elapsed);
            std::atomic<unsigned> notifications{0};
            auto onComplete = [](void *p) { ++*static_cast<std::atomic<unsigned> *>(p); };
            bool committed = j % 2 ? rm_commit(cmd.get(), onComplete, &notifications)
                                   : rm_commit_unobserved(cmd.get());
            if (!committed || !rm_wait(cmd.get(), false) || rm_status(cmd.get()) != 4
                || notifications != static_cast<unsigned>(j % 2))
                throw std::runtime_error("indirect submission failed");
            if ((requireMultiDraw && !profile[1]) || (profile[1] == 0) != (profile[0] == 0) ||
                profile[1]*2 > profile[0] || profile[0] > 2*n-4 ||
                (profile[1] && profile[1] < 4))
                throw std::runtime_error("wrong number of multi-draw commands");
            if (!packed) {
                expected[0] = profile[0];
                expected[1] = profile[1];
            } else if (profile[0] != expected[0] || profile[1] != expected[1]) {
                throw std::runtime_error("capture split changed indirect grouping");
            }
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
        std::printf("%s: %u draws, %llu grouped into %llu commands, median record %.2f us, "
                    "24 identical readbacks, out-of-bounds rejected\n", packed ? "Packed ranges" : "Ranges", 2*n,
                    static_cast<unsigned long long>(profile[0]),
                    static_cast<unsigned long long>(profile[1]), times[times.size()/2]);
    }
}
