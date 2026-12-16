// One per Unicorn instance. The emulator and hook run on the same host thread.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

typedef struct {
    int (*stop)(void *);
    int64_t deadline;
    uint64_t stopped_at;
    uint32_t blocks;
    int status;
    uint64_t full_blocks;
} SliceClock;

__declspec(dllexport) void arm_slice(SliceClock *clock, uint64_t microseconds) {
    LARGE_INTEGER now, frequency;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&now);
    clock->deadline = now.QuadPart + frequency.QuadPart * microseconds / 1000000;
    clock->stopped_at = 0;
    clock->status = 0;
    if (clock->blocks)
        clock->full_blocks += 4096 - clock->blocks;
    clock->blocks = 4096;
}

// UC_HOOK_BLOCK runs before any instruction in a translated block.
__declspec(dllexport) void check_slice(void *engine, uint64_t pc, uint32_t size, SliceClock *clock) {
    (void)size;
    // A cooperating engine already decremented this counter in the
    // translated block. The ordinary wheel calls us on every visit.
    if (clock->blocks && --clock->blocks)
        return;
    clock->full_blocks += 4096;
    clock->blocks = 4096;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    if (now.QuadPart >= clock->deadline) {
        clock->stopped_at = pc;
        clock->status = clock->stop(engine);
    }
}
