// One per Unicorn instance. The emulator and hook run on the same host thread.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

// The optional sampler runs only at existing synchronous timer checks.
// Storage and capacity belong to the host, never to guest memory.
typedef struct {
    uint64_t *pcs;
    uint32_t count;
    uint32_t capacity;
    int64_t next;
    int64_t interval;
    uint64_t dropped;
    uint32_t *processors;
} BlockSamples;

typedef struct {
    int (*stop)(void *);
    int64_t deadline;
    uint64_t stopped_at;
    uint32_t blocks;
    int status;
    uint64_t full_blocks;
    BlockSamples *samples;
    volatile LONG *joined;
    const uint64_t *interrupts;
    uint64_t previous;
    uint32_t quiet, compute_stop, quiet_target, prior_quota;
    const uint32_t *hint_quota;
    uint32_t period, probe_period;
} SliceClock;

__declspec(dllexport) void arm_slice(SliceClock *clock, uint64_t microseconds) {
    LARGE_INTEGER now, frequency;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&now);
    if (clock->samples && !clock->samples->interval) {
        clock->samples->interval = (frequency.QuadPart + 99) / 100;
        clock->samples->next = now.QuadPart + clock->samples->interval;
    }
    clock->deadline = now.QuadPart + frequency.QuadPart * microseconds / 1000000;
    clock->stopped_at = 0;
    clock->status = 0;
    clock->quiet = clock->compute_stop = 0;
    if (clock->interrupts) {
        clock->previous = *clock->interrupts;
        clock->prior_quota = clock->hint_quota ? *clock->hint_quota : 0;
    }
    if (clock->blocks)
        clock->full_blocks += clock->period - clock->blocks;
    // Only a parent looking for a confirmed partner may opt into a
    // shorter probe. Private CPUs and ordinary timers keep their period.
    clock->period = clock->interrupts && clock->probe_period == 2048 ? 2048 : 4096;
    clock->blocks = clock->period;
}

// UC_HOOK_BLOCK runs before any instruction in a translated block.
__declspec(dllexport) void check_slice(void *engine, uint64_t pc, uint32_t size, SliceClock *clock) {
    (void)size;
    // A cooperating engine already decremented this counter in the
    // translated block. The ordinary wheel calls us on every visit.
    if (clock->blocks && --clock->blocks)
        return;
    clock->full_blocks += clock->period;
    clock->blocks = clock->period;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    BlockSamples *samples = clock->samples;
    if (samples && now.QuadPart >= samples->next) {
        // One observation at most. Never backfill an interval spent in an import.
        if (samples->count < samples->capacity) {
            if (samples->processors) {
                PROCESSOR_NUMBER p;
                GetCurrentProcessorNumberEx(&p);
                samples->processors[samples->count] = ((uint32_t)p.Group << 8) | p.Number;
            }
            samples->pcs[samples->count++] = pc;
        } else {
            ++samples->dropped;
        }
        samples->next = now.QuadPart + samples->interval;
    }
    // Parent only. Require two complete intervals without an import
    // unless a peer has already stopped in compute and is ready to pair.
    // Stop at the real block entry. A timer, external wait or pending
    // service always owns its own stop, never a synthetic return.
    if (clock->interrupts && now.QuadPart < clock->deadline) {
        uint64_t count = *clock->interrupts;
        // A long stretch of ARM64 YIELD instructions can also be import
        // free. Count only full intervals without a consumed spin hint.
        uint32_t quota = clock->hint_quota ? *clock->hint_quota : 0;
        clock->quiet = count == clock->previous && quota == clock->prior_quota ? clock->quiet + 1 : 0;
        clock->prior_quota = quota;
        clock->previous = count;
        clock->compute_stop = clock->quiet >= (clock->quiet_target == 1 ? 1u : 2u);
    }
    if (clock->compute_stop || now.QuadPart >= clock->deadline ||
        (clock->joined && InterlockedCompareExchange(clock->joined, 0, 0))) {
        clock->stopped_at = pc;
        clock->status = clock->stop(engine);
    }
}

#include "slice_pool.h"
