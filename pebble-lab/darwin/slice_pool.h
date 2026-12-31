// Windows x64, shared ARM64 CPU execution only. Each lane owns its Unicorn
// instance. The caller keeps every context, hook and backing allocation live
// until the whole group returns. The calling thread participates as lane 0.
#include <process.h>
#include <stdlib.h>
#include <stdbool.h>

typedef struct {
    void *engine;
    int (*stop)(void *);
    uint32_t armed, trapped, number;
    int status;
} LaneTrap;

typedef struct {
    int (*restore)(void *, void *);
    int (*save)(void *, void *);
    int (*read)(void *, int, void *);
    int (*start)(void *, uint64_t, uint64_t, uint64_t, size_t);
    int pc_reg;
} LaneAPI;

typedef struct {
    void *engine, *context;
    SliceClock *clock;
    LaneTrap *trap;
    uint64_t pc, stop, micros;
    int64_t begin, end;
    uint64_t cpu_ns;
    int status;
} Lane;

enum { LANE_CAP = 8 };
typedef struct {
    int (*refresh)(void *, void *, uint64_t, uint64_t, const uint64_t *, unsigned);
    void *parent;
    uint64_t generation, gate;
    const uint64_t *buffers;
    unsigned rows;
    void *engines[LANE_CAP];
    int passed[LANE_CAP];
    int64_t begin[LANE_CAP], end[LANE_CAP];
} Refresh;

typedef struct {
    LaneAPI api;
    HANDLE thread, ready, done;
    Lane *job;
    Refresh *refresh;
    unsigned index;
} LaneThread;

typedef struct {
    unsigned count;
    LaneThread slots[LANE_CAP];
} LanePool;

// The hook's user data points at a normal Gate preceded by a LaneTrap.
// Only the parent decodes a service, after all worker engines have stopped.
__declspec(dllexport) void congeal_lane_intr(void *engine, uint32_t number, void *gate) {
    LaneTrap *trap = (LaneTrap *)((unsigned char *)gate - sizeof(LaneTrap));
    trap->number = number;
    trap->trapped++;
    trap->status = trap->stop(engine);
    if (engine != trap->engine || !trap->armed || trap->trapped != 1)
        trap->status = -1;
}

static uint64_t lane_cpu_ns(void) {
    FILETIME created, exited, kernel, user;
    if (!GetThreadTimes(GetCurrentThread(), &created, &exited, &kernel, &user))
        return 0;
    uint64_t k = ((uint64_t)kernel.dwHighDateTime << 32) | kernel.dwLowDateTime;
    uint64_t u = ((uint64_t)user.dwHighDateTime << 32) | user.dwLowDateTime;
    return (k + u) * 100;
}

static void run_lane(const LaneAPI *api, Lane *lane) {
    LaneTrap *trap = lane->trap;
    trap->number = trap->trapped = 0;
    trap->status = 0;
    int rc = api->restore(lane->engine, lane->context);
    if (rc) {
        lane->status = rc;
        return;
    }
    LARGE_INTEGER start, end;
    uint64_t cpu = lane_cpu_ns();
    arm_slice(lane->clock, lane->micros);
    trap->armed = 1;
    QueryPerformanceCounter(&start);
    rc = api->start(lane->engine, lane->pc, lane->stop, 0, 0);
    QueryPerformanceCounter(&end);
    trap->armed = 0;
    uint64_t finish = lane_cpu_ns();
    lane->begin = start.QuadPart;
    lane->end = end.QuadPart;
    lane->cpu_ns = cpu && finish >= cpu ? finish - cpu : 0;
    if (!rc)
        rc = lane->clock->status;
    if (!rc)
        rc = trap->status;
    if (!rc)
        rc = api->read(lane->engine, api->pc_reg, &lane->pc);
    if (!rc && lane->clock->stopped_at && lane->clock->stopped_at != lane->pc)
        rc = -2;
    if (!rc)
        rc = api->save(lane->engine, lane->context);
    lane->status = rc;
}

static void refresh_view(Refresh *job, unsigned i) {
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    job->begin[i] = now.QuadPart;
    job->passed[i] = job->refresh(job->engines[i], job->parent, job->generation,
                                  job->gate, job->buffers, job->rows);
    QueryPerformanceCounter(&now);
    job->end[i] = now.QuadPart;
}

static unsigned __stdcall lane_main(void *arg) {
    LaneThread *slot = arg;
    for (;;) {
        if (WaitForSingleObject(slot->ready, INFINITE) != WAIT_OBJECT_0)
            return 1;
        if (slot->refresh)
            refresh_view(slot->refresh, slot->index);
        else if (slot->job)
            run_lane(&slot->api, slot->job);
        else
            return 0;
        if (!SetEvent(slot->done))
            return 1;
    }
}

__declspec(dllexport) void congeal_lanes_close(LanePool *pool) {
    if (!pool)
        return;
    for (unsigned i = 1; i < pool->count; i++) {
        LaneThread *slot = &pool->slots[i];
        if (slot->thread) {
            slot->job = NULL;
            SetEvent(slot->ready);
            WaitForSingleObject(slot->thread, INFINITE);
            CloseHandle(slot->thread);
        }
        if (slot->ready)
            CloseHandle(slot->ready);
        if (slot->done)
            CloseHandle(slot->done);
    }
    free(pool);
}

__declspec(dllexport) LanePool *congeal_lanes_open(unsigned count, const LaneAPI *api,
                                                   size_t api_size, size_t lane_size,
                                                   size_t trap_size, size_t clock_size,
                                                   int64_t *frequency) {
    LARGE_INTEGER ticks;
    if (count < 2 || count > LANE_CAP || !api || !frequency ||
        api_size != sizeof(LaneAPI) || lane_size != sizeof(Lane) ||
        trap_size != sizeof(LaneTrap) || clock_size != sizeof(SliceClock) ||
        !api->restore || !api->save || !api->read || !api->start ||
        !QueryPerformanceFrequency(&ticks) || ticks.QuadPart <= 0)
        return NULL;
    LanePool *pool = calloc(1, sizeof(*pool));
    if (!pool)
        return NULL;
    *frequency = ticks.QuadPart;
    pool->count = count;
    pool->slots[0].api = *api;
    for (unsigned i = 1; i < count; i++) {
        LaneThread *slot = &pool->slots[i];
        slot->api = *api;
        slot->index = i;
        slot->ready = CreateEventW(NULL, FALSE, FALSE, NULL);
        slot->done = CreateEventW(NULL, FALSE, FALSE, NULL);
        if (slot->ready && slot->done)
            slot->thread = (HANDLE)_beginthreadex(NULL, 0, lane_main, slot, 0, NULL);
        if (!slot->thread) {
            congeal_lanes_close(pool);
            return NULL;
        }
    }
    return pool;
}

// Borrow only while parked, including the final CPU sample. The pool retains
// ownership. Lane zero uses the launch thread and has no private handle.
__declspec(dllexport) HANDLE congeal_lane_thread(LanePool *pool, unsigned index) {
    return pool && index && index < pool->count ? pool->slots[index].thread : NULL;
}

// In a GPU round lane zero waits on the original thread. Only private
// threads execute guest code. A reusable view can have cached translations
// for mapped Metal memory, so every such lane needs its own access guard.
typedef int (*ArmGuard)(void *, void (*)(void *), void *);
typedef struct {
    bool (*wait)(void *, bool);
    void *command;
    ArmGuard guard;
    int64_t begin, end, first_access[LANE_CAP];
    int called, success;
} CommandWait;

typedef struct {
    HANDLE event;
    volatile LONG joined;
} Fence;

typedef struct {
    Fence *fence;
    int64_t *first;
} Access;

static void before_external(void *opaque) {
    Access *access = opaque;
    LARGE_INTEGER stamp;
    QueryPerformanceCounter(&stamp);
    *access->first = stamp.QuadPart;
    WaitForSingleObject(access->fence->event, INFINITE);
}

static int join_lanes(LanePool *pool, unsigned first, unsigned next) {
    int ok = 1;
    for (unsigned i = first; i < next; i++) {
        LaneThread *slot = &pool->slots[i];
        HANDLE events[2] = { slot->done, slot->thread };
        DWORD state = WaitForMultipleObjects(2, events, FALSE, INFINITE);
        if (state != WAIT_OBJECT_0) {
            if (state != WAIT_OBJECT_0 + 1)
                WaitForSingleObject(slot->done, INFINITE);
            ok = 0;
        }
        slot->job = NULL;
        slot->refresh = NULL;
    }
    return ok;
}

// A service window lends only the subsidiary engines to the pool. The
// caller uses its own parallel-capable CPU and keeps its normal exception,
// Python service and timing paths. Drain is synchronous on the calling
// thread. The window stays alive until finish, including on a Python error.
typedef int (*SetWindow)(void *, void **, unsigned, void (*)(void *), void *);
typedef struct {
    SetWindow set;
    void *parent, *views[LANE_CAP];
    LanePool *pool;
    unsigned count, next;
    volatile LONG stop;
    int live, success, barrier;
    int64_t begin, end;
} ServiceWindow;

static void drain_window(void *opaque) {
    ServiceWindow *w = opaque;
    if (!w || !w->live)
        return;
    LARGE_INTEGER end;
    QueryPerformanceCounter(&end);
    w->end = end.QuadPart;
    InterlockedExchange(&w->stop, 1);
    w->success = join_lanes(w->pool, 1, w->next);
    if (!w->set(w->parent, w->views, w->count, NULL, w))
        w->success = 0;
    w->live = 0;
}

static void map_barrier(void *opaque) {
    ServiceWindow *w = opaque;
    w->barrier = 1;
    drain_window(w);
}

__declspec(dllexport) int congeal_window_start(LanePool *pool, Lane *lanes, unsigned count,
                                                ServiceWindow *w, size_t size) {
    if (!pool || !lanes || !count || count >= pool->count || !w || size != sizeof(*w) ||
        w->live || !w->parent || !w->set)
        return 0;
    for (unsigned i = 0; i < count; ++i) {
        Lane *p = lanes + i;
        if (!p->engine || !p->context || !p->clock || !p->trap ||
            p->trap->engine != p->engine || !p->trap->stop || p->trap->armed ||
            p->clock->joined || !p->micros || p->micros > UINT32_MAX)
            return 0;
        for (unsigned j = 0; j < i; ++j)
            if (p->context == lanes[j].context || p->clock == lanes[j].clock ||
                p->engine == lanes[j].engine || p->trap == lanes[j].trap)
                return 0;
        w->views[i] = p->engine;
    }
    if (!w->set(w->parent, w->views, count, map_barrier, w))
        return 0;
    w->pool = pool;
    w->count = count;
    w->stop = 0;
    w->live = 1;
    w->success = w->barrier = 0;
    w->next = 1;
    for (unsigned i = 0; i < count; ++i) {
        LaneThread *slot = &pool->slots[i + 1];
        lanes[i].clock->joined = &w->stop;
        slot->job = &lanes[i];
        if (!SetEvent(slot->ready)) {
            slot->job = NULL;
            drain_window(w);
            for (unsigned j = 0; j <= i; ++j)
                lanes[j].clock->joined = NULL;
            // Some lanes may already have committed guest instructions.
            return -1;
        }
        ++w->next;
    }
    LARGE_INTEGER begin;
    QueryPerformanceCounter(&begin);
    w->begin = begin.QuadPart;
    return 1;
}

__declspec(dllexport) void congeal_window_drain(ServiceWindow *w) {
    if (w && w->live) {
        w->barrier = 2;
        drain_window(w);
    }
}

__declspec(dllexport) int congeal_window_finish(ServiceWindow *w, Lane *lanes) {
    if (!w || !w->pool || !lanes)
        return 0;
    drain_window(w);
    for (unsigned i = 0; i < w->count; ++i)
        lanes[i].clock->joined = NULL;
    return w->success;
}

// Refresh only already registered private engines. No emulation and no
// host callbacks until every view has joined, including after a rejection.
__declspec(dllexport) int congeal_lanes_refresh(LanePool *pool, Refresh *r,
                                                unsigned first, unsigned limit, size_t size) {
    if (!pool || !r || sizeof(*r) != size || !r->refresh || !r->parent ||
        !r->generation || !r->gate || limit > pool->count || first >= limit ||
        (r->rows && !r->buffers))
        return 0;
    for (unsigned i = first; i < limit; ++i) {
        if (!r->engines[i] || r->engines[i] == r->parent)
            return 0;
        for (unsigned j = first; j < i; ++j)
            if (r->engines[j] == r->engines[i])
                return 0;
    }
    unsigned start = first ? first : 1, next;
    for (next = start; next < limit; ++next) {
        LaneThread *slot = &pool->slots[next];
        slot->refresh = r;
        if (!SetEvent(slot->ready)) {
            slot->refresh = NULL;
            break;
        }
    }
    if (!first && next == limit)
        refresh_view(r, 0);
    if (!join_lanes(pool, start, next) || next != limit)
        return -1;
    for (unsigned i = first; i < limit; ++i)
        if (!r->passed[i])
            return 0;
    return 1;
}

static int run_group(LanePool *pool, Lane *lanes, unsigned count, CommandWait *wait) {
    unsigned base = wait ? 1 : 0;
    if (!pool || count < 2 - base || count > pool->count - base || !lanes ||
        (wait && (!wait->guard || !wait->wait || !wait->command || wait->called)))
        return 0;
    for (unsigned i = 0; i < count; i++) {
        Lane *lane = &lanes[i];
        if (!lane->engine || !lane->context || !lane->clock || !lane->trap ||
            lane->trap->engine != lane->engine || !lane->trap->stop ||
            lane->trap->armed || !lane->micros || lane->micros > UINT32_MAX)
            return 0;
        for (unsigned j = 0; j < i; j++)
            if (lane->engine == lanes[j].engine || lane->clock == lanes[j].clock ||
                lane->context == lanes[j].context || lane->trap == lanes[j].trap)
                return 0;
    }

    Fence fence = {0};
    Access access[LANE_CAP];
    if (wait) {
        fence.event = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (!fence.event)
            return 0;
        for (unsigned i = 0; i < count; i++) {
            access[i] = (Access){&fence, &wait->first_access[i]};
            if (!wait->guard(lanes[i].engine, before_external, &access[i])) {
                for (unsigned k = 0; k < i; k++) {
                    wait->guard(lanes[k].engine, NULL, NULL);
                    lanes[k].clock->joined = NULL;
                }
                CloseHandle(fence.event);
                return 0;
            }
            lanes[i].clock->joined = &fence.joined;
        }
    }
    // Once a lane starts, no replay or early return is permitted. Wait for
    // each completion even on guest faults or a partial submission failure.
    unsigned next;
    for (next = 1; next < count + base; next++) {
        LaneThread *slot = &pool->slots[next];
        slot->job = &lanes[next - base];
        if (!SetEvent(slot->ready)) {
            slot->job = NULL;
            break;
        }
    }
    int ok = next == count + base;
    if (wait) {
        // Keep the backend error on the caller's thread. Even if only
        // part of the group started, unblock it and join every lane.
        LARGE_INTEGER now;
        QueryPerformanceCounter(&now);
        wait->begin = now.QuadPart;
        wait->called = 1;
        wait->success = wait->wait(wait->command, false);
        QueryPerformanceCounter(&now);
        wait->end = now.QuadPart;
        InterlockedExchange(&fence.joined, 1);
        SetEvent(fence.event);
    } else if (ok) {
        run_lane(&pool->slots[0].api, &lanes[0]);
    }
    if (!join_lanes(pool, 1, next))
        ok = 0;
    if (wait) {
        for (unsigned i = 0; i < count; i++) {
            lanes[i].clock->joined = NULL;
            if (!wait->guard(lanes[i].engine, NULL, NULL))
                ok = 0;
        }
        CloseHandle(fence.event);
    }
    return ok;
}

__declspec(dllexport) int congeal_lanes_run(LanePool *pool, Lane *lanes, unsigned count) {
    return run_group(pool, lanes, count, NULL);
}

__declspec(dllexport) int congeal_lanes_wait(LanePool *pool, Lane *lanes, unsigned count,
                                            CommandWait *wait, size_t size) {
    if (!wait || size != sizeof(*wait))
        return 0;
    return run_group(pool, lanes, count, wait);
}
