// SPDX-License-Identifier: MIT
// Optional fast path for the launcher's synchronous ARM64 import traps.
// Guest addresses are never host pointers. All guest memory transfers
// go through Unicorn. The table and every callback come from the host.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define NOGDI
#include <windows.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <string.h>
#include <xmmintrin.h>
#include "guest_arena.h"

typedef struct {
    void *function;
    uint64_t calls;
    uint32_t kind;
    int reg;
} Entry;

// Capture offsets only. All resources, command records and pointers are owned
// by the checked encoder on the host. A nonmatching call synchronously drains
// this run before Python observes or modifies any of them.
enum { MAX_DRAWS = 2048 };
typedef struct {
    uint64_t prefix[7], last, offsets[MAX_DRAWS];
    uint32_t used, limit, index, offset_reg;
    uint64_t previous, dense;
} DrawRun;

// This is the sole live count for a tracked Metal object. The host creates
// and clears slots. A hash collision never displaces a live object.
enum { ARC_SLOTS = 16384, ARC_PROBES = 4 };
typedef struct {
    uint64_t token, refs, binding_epoch, length, binding_kind, device, pending;
    union {
        struct { uint64_t texture_buffer, texture_parent; };
        struct { uint64_t guest_address, guest_length; };
    };
    uint64_t storage_info;
} Owner;
typedef struct {
    Owner slots[ARC_SLOTS];
    uint64_t retains, releases, stores, autoreleased, offered, claimed;
    uint64_t heap, heap_size, stack, stack_size;
    int (*load)(void *, uint64_t, void *, uint64_t);
    int (*store)(void *, uint64_t, const void *, uint64_t);
} Ownership;

// A run is armed after an ordinary checked send on a live, host-owned Metal
// encoder. Selector addresses are frozen by the Objective-C registry. Unseen
// selectors, new resources and any uncertain arguments return to the VM.
enum { MAX_BINDINGS = 256, SLOTS = 31, MAX_BARRIER = 32 };
enum {
    BUFFER, OFFSET, PIPELINE, TEXTURE, SAMPLER, GROUPS, THREADS, INDIRECT, BARRIER, SCOPE,
    COMPUTE_BYTES, THREADGROUP_MEMORY,
    VERTEX_BUFFER, FRAGMENT_BUFFER, OBJECT_BUFFER, MESH_BUFFER,
    VERTEX_TEXTURE, FRAGMENT_TEXTURE, VERTEX_SAMPLER, FRAGMENT_SAMPLER,
    OBJECT_TEXTURE, MESH_TEXTURE, OBJECT_SAMPLER, MESH_SAMPLER,
    RENDER_PIPELINE, DEPTH_STENCIL, TRIANGLE_FILL, CULL, WINDING, DEPTH_CLIP, STENCIL_REF, STENCIL_REFS,
    VERTEX_BYTES, FRAGMENT_BYTES, INDEXED_DRAW,
    VERTEX_OFFSET, FRAGMENT_OFFSET, INDEXED_ARGS, VISIBILITY, VIEWPORT, SCISSOR,
    VERTEX_BUFFERS, FRAGMENT_BUFFERS,
    VERTEX_TEXTURES, FRAGMENT_TEXTURES, VERTEX_SAMPLERS, FRAGMENT_SAMPLERS,
    DEPTH_BIAS, BLEND_COLOR, DIRECT, DIRECT_INSTANCED, DIRECT_BASE, OPS
};
// Fixed-width scalar part of RMRecord. No pointer-valued field is ever
// populated here. The host resolves handles after draining pending holds.
typedef struct {
    uint32_t op, slot;
    uint64_t a, b, args[12], floats[6], data, length;
} BindingRecord;
_Static_assert(sizeof(BindingRecord) == 184, "command record ABI mismatch");

typedef struct {
    uint64_t receiver, epoch, selectors[OPS], buffers[2 * SLOTS];
    uint8_t codes[MAX_BINDINGS];
    uint64_t tokens[MAX_BINDINGS];
    uint32_t used, limit, index, pipeline, valid_slots, render;
    uint64_t device, pending_count, pending[MAX_BINDINGS];
    BindingRecord records[MAX_BINDINGS];
    uint32_t message_count, byte_count;
    uint8_t messages[MAX_BINDINGS];
    uint64_t payload[MAX_BINDINGS * 16];
    // Frozen, checked resource identities on a worker. Only the caller may
    // write the shared slots or resolve a resource to a backend handle.
    const Owner *sources;
    uint64_t visibility;
    int (*read)(void *, int, void *);
    int s0;
} BindingRun;

// Only immutable selector identities and host-checked attachment tokens.
// A change of texture ownership or floating-point state drains the run.
enum { ATTACH_SETTERS = 5, ATTACH_OPS = 9, MAX_ATTACHMENT = 32 };
typedef struct {
    uint64_t parent, getter, child, selectors[ATTACH_OPS], links[2], values[MAX_ATTACHMENT];
    uint32_t index, used;
    uint8_t codes[MAX_ATTACHMENT];
} AttachmentRun;

// One live host texture or color descriptor. No guest storage or driver memory.
// The same 32-send bound as the descriptor path also bounds diagnostics.
enum { TEXTURE_QUERIES = 10 };
typedef struct {
    uint64_t receiver, selectors[TEXTURE_QUERIES], values[TEXTURE_QUERIES];
    uint32_t index, used;
    uint8_t codes[MAX_ATTACHMENT];
} TextureRun;

// Parent-only. A getter for an already owned array or a nil assignment
// to one of its 31 slots. The last five-bit value denotes the getter.
enum { MAX_VERTEX_SENDS = 64 };
typedef struct {
    uint64_t receiver, arrays[2], getters[2], setter;
    uint32_t index, used;
    uint8_t codes[MAX_VERTEX_SENDS];
} VertexRun;

// Only the parent runs these checked objc_msgSend operations. A
// Foundation lock shares the scheduler's out-of-line ownership cell.
// Positions preserve message order across bindings and immutable queries.
typedef struct { uint64_t owner, waiters; } FoundationLock;
enum { NS_LOCK, NS_UNLOCK, NS_TRY, PIPELINE_MAX, PIPELINE_WIDTH, HOST_OPS };
typedef struct {
    uint64_t receiver, selectors[HOST_OPS];
    FoundationLock *guard;
    uint64_t locks, queries;
    uint32_t used;
    uint8_t codes[MAX_BINDINGS];
    uint16_t positions[MAX_BINDINGS];
    uint64_t receivers[MAX_BINDINGS];
} HostSends;
_Static_assert(sizeof(HostSends) == 2896, "host sends ABI mismatch");

// Short, contiguous runs of fresh autorelease pools. The only allocator
// operation is the same monotonic reservation as Darwin.alloc. The Python
// side publishes sizes, objects, and any live pool before a host callback.
enum { POOL_ROWS = 128, POOL_ALLOC = 1, POOL_INIT, POOL_RELEASE, POOL_PUSH, POOL_POP };
// Checked render pass objects. A row contains only tokens and scalar
// values. The parent is the sole publisher of links and of new identities.
enum { PASS_SLOTS = 1024, PASS_OPS = 20, PASS_LOG = 128 };
enum { PASS_ROOT = 1, PASS_ARRAY, PASS_COLOR, PASS_DEPTH, PASS_STENCIL };
enum { PASS_COLORS, PASS_Z, PASS_S, PASS_INDEX, PASS_LEVEL, PASS_SLICE,
       PASS_LOAD, PASS_STORE, PASS_CLEAR, PASS_TEXTURE, PASS_RESOLVE,
       PASS_SET_TEXTURE, PASS_SET_RESOLVE, PASS_GET_LOAD, PASS_GET_STORE,
       PASS_WIDTH, PASS_HEIGHT, PASS_LAYERS, PASS_SAMPLES, PASS_VISIBILITY };
typedef struct {
    uint64_t token, kind, fields[8];
    volatile LONG64 lane;
} PassSlot;
typedef struct {
    uint64_t selectors[PASS_OPS];
    PassSlot slots[PASS_SLOTS];
} PassTable;
typedef struct {
    PassTable *table;
    uint64_t tokens[PASS_LOG], values[PASS_LOG];
    uint8_t ops[PASS_LOG];
    uint32_t used;
} PassRun;
_Static_assert(sizeof(PassSlot) == 88 && sizeof(PassRun) == 2192, "pass ABI mismatch");

// Only host-known, explicitly positioned buffers may reserve an object
// on a shared lane. Drivers and address-space edits stay on the parent.
enum { PLACEMENTS = 16 };
typedef struct {
    uint64_t selector, maximum, page;
    volatile LONG64 bytes, handles;
} PlacementBudget;
typedef struct {
    uint64_t token, heap, length, options, offset;
} Placement;
typedef struct {
    PlacementBudget *budget;
    uint64_t used;
    Placement rows[PLACEMENTS];
} PlacementRun;
_Static_assert(sizeof(PlacementRun) == 656 && sizeof(PlacementBudget) == 40, "placement ABI mismatch");

enum { POOL_ORDER = POOL_ROWS * 3, LOG_PLACEMENT = 0x200, LOG_PASS = 0x400, LOG_EMPTY_POOL = 0x800, LOG_RENDER = 0x1000, LOG_DESCRIPTOR = 0x2000, LOG_RESOURCE = 0x4000, LOG_HEAP = 0x8000 };
typedef struct {
    uint64_t receiver, alloc, init, release, messages, functions;
    uint32_t count, active;
    uint64_t objects[POOL_ROWS], tokens[POOL_ROWS];
    uint8_t stages[POOL_ROWS], stack[POOL_ROWS];
    uint16_t order[POOL_ORDER];
    uint32_t used;
    // Shared lanes get only this aligned host allocation cursor and
    // frozen bounds. They cannot grow the heap or access its free lists.
    volatile LONG64 *cursor;
    uint64_t end, limit;
    uint64_t command_class, command_ops[4], descriptor, retained, errors;
    uint32_t initialized, sends;
    BindingRun *render;
    uint64_t outer, closed;
    PassRun *passes;
    PlacementRun *placements;
} PoolRun;
_Static_assert(sizeof(PoolRun) == 3272, "autorelease pool ABI mismatch");

// Learned selector identities are scoped to a concrete host resource kind.
// Workers may inspect stable tags and atomically change live counts only.
// No access to the parent's encoders or ARC handoff state is needed.
enum { RES_RETAIN, RES_RELEASE, RES_BUFFER, RES_PARENT, RES_HEAP, RES_STORAGE, RES_SIZE,
       RES_CONTENTS, RES_LENGTH, RES_FORMAT, RES_WIDTH, RES_HEIGHT, RES_METHODS };
enum { HEAP_KIND = 62 };
typedef struct {
    Owner *slots;
    uint64_t selectors[RES_METHODS], masks[2];
} ResourceMethods;
_Static_assert(sizeof(ResourceMethods) == 120, "resource methods ABI mismatch");

// Only the parked parent updates the device query cache. No native device
// handle, guest pointer dereference or driver call is needed for a hit.
typedef struct { uint64_t length, options, size, alignment; } HeapRow;
typedef struct {
    uint64_t receiver, selector;
    HeapRow rows[4096];
} HeapQueries;
_Static_assert(sizeof(HeapQueries) == 131088, "heap queries ABI mismatch");

typedef struct {
    int (*read)(void *, int, void *);
    int (*write)(void *, int, const void *);
    void (*fallback)(void *, uint32_t);
    void (*unary)(void *, uint32_t, uint64_t);
    Entry *entries;
    uint64_t gate, result;
    uint32_t count;
    int pc, x0, enabled;
    int (*batch)(void *, const int *, void **, int);
    void (*service)(void *, uint32_t);
    uint64_t args[8];
    int write_result;
    DrawRun *draws;
    uint64_t inline_calls;
    Ownership *ownership;
    BindingRun *bindings;
    Arena *arena;
    uint64_t *arc_return;
    uint64_t inline_stores, inline_dispatches, inline_barriers;
    AttachmentRun *attachment;
    // Per-thread cache of checked Darwin descriptor / offset / pointer triples.
    uint64_t *tlv;
    uint64_t inline_tlv;
    double (*cosine)(double);
    uint64_t inline_math;
    uint64_t *mutex_slots, *unfair_slots;
    uint64_t thread, lock_calls, unfair_calls, pending;
    uint64_t inline_realloc, inline_calloc;
    TextureRun *texture;
    uint64_t tsd;
    const uint8_t *tsd_keys;
    uint64_t tsd_calls;
    const uint8_t *file_data;
    uint64_t file_token, file_calls, file_bytes;
    uint32_t file_size, file_used;
    uint64_t *rw_slots;
    uint64_t pthread, rw_calls, identity_calls, nil_messages, vector_calls;
    HostSends *host;
    PoolRun *pools;
    const HeapQueries *heap;
    uint64_t heap_hits;
    uint64_t *waiting_conditions;
    volatile LONG *wake_group;
    uint64_t *byrefs;
    const ResourceMethods *resources;
    uint64_t resource_count, resource_sends[32];
    uint64_t joined_readers, interrupts;
    VertexRun *vertex;
} Gate;

_Static_assert(sizeof(DrawRun) == 16480, "draw run ABI mismatch");
_Static_assert(OPS <= 55, "binding code overlaps ownership-only kinds");
_Static_assert(sizeof(BindingRun) == 85488, "binding run ABI mismatch");
_Static_assert(sizeof(Ownership) == 1310816, "Metal ownership ABI mismatch");
_Static_assert(sizeof(AttachmentRun) == 408, "attachment run ABI mismatch");
_Static_assert(sizeof(TextureRun) == 208, "texture run ABI mismatch");
_Static_assert(sizeof(VertexRun) == 120, "vertex run ABI mismatch");
_Static_assert(sizeof(Gate) == 808 && sizeof(Entry) == 24, "native import ABI mismatch");

enum { SINGLE = 1, BINARY = 2, MATH = 4, UNARY = 8, SERVICE = 16, HASH = 32, NIL_ARC = 64, STORE = 128,
       ARC_OFFER = 256, TLV = 512, LDEXP = 1024, SINCOS = 2048,
       MUTEX = 4096, UNFAIR = 8192, RESIZE = 16384, ZEROED = 32768, TSD = 65536, FREAD = 131072,
       UPTIME = 262144, RW_LOCK = 524288, THREAD_IDENTITY = 1048576, VECTOR = 2097152,
       WORKER_OBJC = 4194304, SHORT_FORMAT = 8388608,
       WORKER_MUTEX = 16777216, WORKER_RW = 33554432,
       NSEC_TIME = 67108864, WALL_TIME = 134217728, TIME_SPEC = 268435456,
       ARC_UNSAFE_CLAIM = 536870912, PATTERN16 = 1073741824 };
#define WORKER_UNFAIR UINT32_C(0x80000000)
#define BULK_MEMORY (RESIZE | ZEROED)
#define WORKER_NOTIFY (WORKER_MUTEX | WORKER_RW)
#define WORKER_DISPOSE (WORKER_OBJC | WORKER_RW)

static Owner *owner(Ownership *state, uint64_t token)
{
    if (!state || !token)
        return NULL;
    // Deleting a token leaves a hole. Always check the entire window on
    // a miss, including the wrapped portion of the table.
    for (unsigned i = 0; i < ARC_PROBES; i++) {
        Owner *slot = state->slots + (((token >> 4) + i) & (ARC_SLOTS - 1));
        if (slot->token == token)
            return slot->refs ? slot : NULL;
    }
    return NULL;
}

static int descriptor_active(const Gate *gate)
{
    return (gate->attachment && gate->attachment->child) ||
           (gate->texture && gate->texture->receiver) ||
           (gate->vertex && gate->vertex->receiver);
}

// In CLI code without a pool, a +1 result can pass to the caller unchanged.
// A mismatch must go through the original trap to abandon or consume it.
// Neither half dereferences a guest pointer or changes the object count.
static int arc_return(Gate *gate, Entry *entry, uint64_t value)
{
    Ownership *state = gate->ownership;
    if (!state || !gate->arc_return || (gate->pools && gate->pools->active) ||
        !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit) || descriptor_active(gate) ||
        !owner(state, value))
        return 0;
    if (*gate->arc_return) {
        if (entry->kind != NIL_ARC || entry->reg != 2 || *gate->arc_return != value)
            return 0;
        *gate->arc_return = 0;
        ++state->claimed;
    } else {
        if (entry->kind != ARC_OFFER)
            return 0;
        *gate->arc_return = value;
        ++state->offered;
    }
    return 1;
}

// The import result is the original pointer for retain, zero for release.
// Every final release (including borrowed buffers) goes back to Darwin.ref.
static int count_arc(Gate *gate, Entry *entry, uint64_t *value)
{
    if (!gate->draws || gate->draws->limit)
        return 0;
    if (!*value) {
        ++entry->calls;
        return 1;
    }
    Ownership *state = gate->ownership;
    Owner *slot = owner(state, *value);
    if (!slot)
        return 0;
    // While an encoder hold is pending, the logical count is either refs
    // or refs+1. These operations commute with that hold in both cases:
    // never overflow on a retain or cross the final decrement on release.
    if ((entry->reg == 1 || entry->reg == 2) && slot->refs < UINT64_MAX - slot->pending) {
        ++slot->refs;
        if (entry->reg == 2)
            ++state->autoreleased;
        else
            ++state->retains;
    } else if (entry->reg == -1 && slot->refs > 1) {
        --slot->refs;
        ++state->releases;
        *value = 0;
    } else {
        return 0;
    }
    return 1;
}

// The private translator supplies a single-page copy for owned RW RAM.
// An ordinary synchronous interrupt uses the stock Unicorn functions.
// Neither interface exposes guest memory as a pointer to the bridge.
typedef int (*Transfer)(void *, uint64_t, uint64_t *, uint32_t, int);

static int data_range(Ownership *s, uint64_t address, unsigned n)
{
    uint64_t bytes = n * 8u;
    return s && !(address & 7) &&
           ((s->stack_size >= bytes && address - s->stack <= s->stack_size - bytes) ||
            (s->heap_size >= bytes && address - s->heap <= s->heap_size - bytes));
}

static int store_strong(void *uc, Gate *gate, uint64_t address, uint64_t token, Transfer access)
{
    Ownership *s = gate->ownership;
    uint64_t old;
    // The translated accessor checks the current mapping and hooks for
    // each half of the transaction. This also covers private RW pages
    // created by the application's allocator. The legacy interrupt hook
    // is restricted to the guest heap and the running thread's stack.
    if (gate->pending || !gate->draws || gate->draws->limit || !s || !address || (address & 7) ||
        (!access && !data_range(s, address, 1)))
        return 0;
    Owner *next = owner(s, token);
    if ((token && (!next || next->refs >= UINT64_MAX - next->pending)) ||
        (access ? !access(uc, address, &old, 1, 0) : s->load(uc, address, &old, 8)))
        return 0;
    Owner *prev = owner(s, old);
    if (old && (!prev || (prev != next && prev->refs == 1)))
        return 0;
    if (next)
        ++next->refs;
    if (access ? !access(uc, address, &token, 1, 1) : s->store(uc, address, &token, 8)) {
        if (next)
            --next->refs;
        return 0;
    }
    if (prev)
        --prev->refs;
    ++s->stores;
    return 1;
}

static int append_draw(DrawRun *run, uint32_t index, const uint64_t *args)
{
    if (!run || index != run->index || run->used >= run->limit || run->used >= MAX_DRAWS)
        return 0;
    const unsigned n = run->offset_reg;
    if (n == 7 ? memcmp(run->prefix, args, 7 * sizeof(uint64_t)) :
        n != 4 || memcmp(run->prefix, args, 4 * sizeof(uint64_t)))
        return 0;
    uint64_t offset = args[n];
    if ((offset & 3) || offset > run->last)
        return 0;
    // Include the checked head in the comparison. Keep every offset for
    // the scalar fallback, even after a hole, repeated value or rewind.
    if (offset < run->previous || offset - run->previous != (n == 7 ? 20u : 16u))
        run->dense = 0;
    run->previous = offset;
    run->offsets[run->used++] = offset;
    return 1;
}

static int append_texture(TextureRun *run, uint32_t index, const uint64_t *args, uint64_t *result)
{
    if (!run || !run->receiver || args[0] != run->receiver || index != run->index ||
        !args[1] || run->used >= MAX_ATTACHMENT)
        return 0;
    for (unsigned i = 0; i < TEXTURE_QUERIES; ++i) {
        if (args[1] == run->selectors[i]) {
            run->codes[run->used++] = (uint8_t)i;
            *result = run->values[i];
            return 1;
        }
    }
    return 0;
}

static int append_vertex(VertexRun *run, uint32_t index, const uint64_t *x, uint64_t *result)
{
    if (!run || !run->receiver || index != run->index || !x[1] || run->used >= MAX_VERTEX_SENDS)
        return 0;
    for (unsigned i = 0; i < 2; ++i) {
        if (!run->arrays[i])
            continue;
        if (x[0] == run->receiver && x[1] == run->getters[i]) {
            run->codes[run->used++] = (uint8_t)(32 * i + 31);
            *result = run->arrays[i];
            return 1;
        }
        if (x[0] == run->arrays[i] && x[1] == run->setter && !x[2] && x[3] < 31) {
            run->codes[run->used++] = (uint8_t)(32 * i + x[3]);
            *result = 0;
            return 1;
        }
    }
    return 0;
}

// Preserve all registers on a miss. Slot zero denotes a repeated getter.
static int append_attachment(AttachmentRun *run, uint32_t index, const uint64_t *args, uint64_t *result)
{
    if (!run || !run->child || index != run->index || !args[1] || run->used >= MAX_ATTACHMENT)
        return 0;
    uint32_t n = run->used;
    if (args[0] == run->child) {
        unsigned i = 0;
        while (i < ATTACH_OPS && args[1] != run->selectors[i])
            ++i;
        if (i == ATTACH_OPS)
            return 0;
        if (i < ATTACH_SETTERS) {
            run->values[n] = i == 4 ? args[2] & 255 : args[2];
            *result = 0;
        } else {
            // The two links remain held by the checked descriptor. A
            // different token requires a real retain and release on host.
            unsigned link = i - ATTACH_SETTERS;
            uint64_t ptr = run->links[link & 1];
            if (link >= 2 && args[2] != ptr)
                return 0;
            *result = link < 2 ? ptr : 0;
        }
        run->codes[n] = (uint8_t)(1 + i);
    } else if (run->parent && args[0] == run->parent && args[1] == run->getter) {
        run->codes[n] = 0;
        *result = run->child;
    } else {
        return 0;
    }
    run->used = n + 1;
    return 1;
}

static const Owner *binding_owner(Gate *gate, uint64_t token)
{
    const Owner *slots = gate->bindings->sources;
    if (!slots)
        return owner(gate->ownership, token);
    // A final decrement must trap. Workers only read immutable fields,
    // never the count which another worker may change atomically.
    if (token)
        for (unsigned i = 0; i < ARC_PROBES; ++i) {
            const Owner *slot = slots + (((token >> 4) + i) & (ARC_SLOTS - 1));
            if (slot->token == token && !slot->pending)
                return slot;
        }
    return NULL;
}

static const Owner *held(Gate *gate, uint64_t token, unsigned kind)
{
    const Owner *s = binding_owner(gate, token);
    if (!s || s->binding_kind != kind)
        return NULL;
    // A private slot was copied from a checked encoder or filled by a
    // validated bind in this journal. Another encoder may own the epoch.
    if (gate->bindings->sources)
        return s->device == gate->bindings->device ? s : NULL;
    return s->binding_epoch == gate->bindings->epoch ? s : NULL;
}

// The constructor or a previous command validated this immutable resource.
// Never learn from a token or descriptor supplied by a guest.
// A new hold is pending until the next synchronous flush. An observable
// reference-count read or a potentially final release always flushes it.
static const Owner *known(Gate *gate, uint64_t token, unsigned kind)
{
    const Owner *s = binding_owner(gate, token);
    if (!s || !s->device || s->device != gate->bindings->device || s->binding_kind != kind ||
        (!gate->bindings->sources && s->refs == UINT64_MAX))
        return NULL;
    return s;
}

static void add_binding(Gate *gate, const Owner *resource)
{
    BindingRun *run = gate->bindings;
    if (!resource || resource->binding_epoch == run->epoch)
        return;
    if (!run->sources) {
        // The serial gate owns this table. Worker journals defer every
        // change until join, including duplicate tokens and the epoch.
        Owner *slot = owner(gate->ownership, resource->token);
        slot->binding_epoch = run->epoch;
        slot->pending = 1;
    }
    run->pending[run->pending_count++] = resource->token;
}

// The sender can reuse the storage as soon as this message returns.
static int words(void *uc, Gate *gate, uint64_t address, uint64_t *out, unsigned n, Transfer access)
{
    Ownership *s = gate->ownership;
    if (!uc || !data_range(s, address, n))
        return 0;
    return access ? access(uc, address, out, n, 0) : !s->load(uc, address, out, n * 8u);
}

// Keep only the checked command, the operation ID and a resource token.
// No argument row survives a send. Grid words are copied while the caller
// still owns them, and a failed read never publishes a partial command.
static void binding_record(BindingRecord *r, unsigned op, uint64_t a, uint64_t b,
                           uint64_t c, const uint64_t *grid)
{
    // Object and mesh bindings on a vertex pipeline affect state only.
    static const uint32_t codes[OPS] = {12, 14, 11, 15, 16, 19, 18, 20, 21, 21, 13, 17,
                                        23, 28, 0, 0, 26, 31, 27, 32, 0, 0, 0, 0,
                                        22, 43, 51, 35, 36, 52, 54, 54, 24, 29, 38, 25, 30, 46, 67, 33, 34};
    memset(r, 0, sizeof(*r));
    r->op = codes[op];
    if (op == COMPUTE_BYTES || op == VERTEX_BYTES || op == FRAGMENT_BYTES) {
        r->slot = (uint32_t)c;
        r->length = b;  // The data pointer is fixed up after the copy
    } else if (op == DEPTH_BIAS || op == BLEND_COLOR) {
        // Preserve the raw single-precision bits until publication. The
        // translated CPU's FP environment must not round or flush them.
        r->op = op == DEPTH_BIAS ? 44 : 50;
        memcpy(r->floats, grid, op == DEPTH_BIAS ? 12 : 16);
    } else if (op >= DIRECT && op <= DIRECT_BASE) {
        r->op = 37;
        r->slot = (uint32_t)a;
        r->args[0] = b;
        r->args[1] = c;
        r->args[2] = grid[0];
        r->args[3] = grid[1];
    } else if (op == VISIBILITY) {
        r->slot = (uint32_t)a;
        r->args[0] = a ? b : 0;
    } else if (op == VIEWPORT) {
        memcpy(r->floats, grid, sizeof(r->floats));
    } else if (op == SCISSOR) {
        memcpy(r->args, grid, 4 * sizeof(uint64_t));
    } else if (op == INDEXED_ARGS) {
        r->slot = (uint32_t)a;
        r->args[0] = b;
        r->args[1] = grid[0];
        r->args[2] = grid[1];
        r->args[3] = grid[2];  // second guest token, cleared before publication
    } else if (op == INDEXED_DRAW) {
        r->slot = (uint32_t)a;
        memcpy(r->args, grid, 6 * sizeof(uint64_t));
    } else if (op >= TRIANGLE_FILL && op <= DEPTH_CLIP) {
        r->slot = (uint32_t)a;
    } else if (op == STENCIL_REF || op == STENCIL_REFS) {
        r->args[0] = (uint32_t)a;
        r->args[1] = (uint32_t)(op == STENCIL_REF ? a : b);
    } else if (op == BUFFER || (op >= VERTEX_BUFFER && op <= MESH_BUFFER)) {
        r->slot = (uint32_t)c;
        r->args[0] = b;
    } else if (op == OFFSET || op == VERTEX_OFFSET || op == FRAGMENT_OFFSET || op == THREADGROUP_MEMORY) {
        r->slot = (uint32_t)b;
        r->args[0] = a;
    } else if (op == TEXTURE || op == SAMPLER || (op >= VERTEX_TEXTURE && op <= MESH_SAMPLER)) {
        r->slot = (uint32_t)b;
    } else if (op == GROUPS || op == THREADS) {
        memcpy(r->args, grid, 6 * sizeof(uint64_t));
    } else if (op == INDIRECT) {
        r->args[0] = b;
        memcpy(r->args + 1, grid, 3 * sizeof(uint64_t));
    }
}

// Ranged sends return as one Objective-C message, even when they expand
// to multiple bindings. All pointed-to values and resource holds have to
// be valid before the first command is published. The first use of any
// unfamiliar resource still takes the ordinary checked path.
static int append_range(void *uc, Gate *gate, const uint64_t *x, unsigned op, Transfer access)
{
    BindingRun *run = gate->bindings;
    unsigned single = op <= FRAGMENT_BUFFERS ? VERTEX_BUFFER + op - VERTEX_BUFFERS :
                      VERTEX_TEXTURE + op - VERTEX_TEXTURES;
    unsigned kind = single <= FRAGMENT_BUFFER ? BUFFER :
                    single <= FRAGMENT_TEXTURE ? TEXTURE : SAMPLER;
    unsigned limit = kind == BUFFER ? SLOTS : kind == TEXTURE ? 128 : 16;
    unsigned at = kind == BUFFER ? 4 : 3;
    uint64_t start = x[at], n = x[at + 1], tokens[16], offsets[16];
    if (!access || !n || n > 16 || start >= limit || n > limit - start ||
        n > MAX_BINDINGS - run->pending_count ||
        n > run->limit - run->used || n > MAX_BINDINGS - run->used ||
        !words(uc, gate, x[2], tokens, (unsigned)n, access) ||
        (kind == BUFFER && !words(uc, gate, x[3], offsets, (unsigned)n, access)))
        return 0;
    const Owner *slots[16];
    for (unsigned i = 0; i < n; ++i) {
        const Owner *slot = slots[i] = known(gate, tokens[i], kind);
        if (tokens[i] && (!slot || (kind == BUFFER && offsets[i] >= slot->length)))
            return 0;
    }
    for (unsigned i = 0; i < n; ++i) {
        add_binding(gate, slots[i]);
        if (kind == BUFFER)
            run->buffers[(single == FRAGMENT_BUFFER ? SLOTS : 0) + start + i] = tokens[i];
        uint32_t row = run->used++;
        run->tokens[row] = tokens[i];
        run->codes[row] = (uint8_t)single;
        binding_record(run->records + row, single, tokens[i],
                       kind != BUFFER ? start + i : tokens[i] ? offsets[i] : 0, start + i, NULL);
    }
    run->messages[run->message_count++] = (uint8_t)op;
    ++gate->inline_calls;
    return 1;
}

// Both baseVertex and baseInstance live on the Darwin ARM64 stack. Only
// the translated import receives all 32 registers. The synchronous trap
// has just x0..x7 and always goes through the normal checked draw path.
static int indexed_args(void *uc, Gate *gate, const uint64_t *x, const Owner *buf,
                        uint64_t *grid, Transfer access)
{
    uint64_t primitive = x[2], count = x[3], type = x[4], offset = x[6], instances = x[7];
    unsigned topology = gate->bindings->pipeline;
    if (!access || !buf || primitive > 4 || count > (1u << 24) || type > 1 ||
        instances > (1u << 20) || offset > buf->length ||
        (offset & ((2u << type) - 1)) || (count << (1 + type)) > buf->length - offset ||
        (topology != 1 && topology != (primitive + 1) / 2 + 2))
        return 0;
    if (!words(uc, gate, x[31], grid + 4, 2, access) ||
        (int64_t)grid[4] < INT32_MIN || (int64_t)grid[4] > INT32_MAX)
        return 0;
    grid[0] = count;
    grid[1] = type;
    grid[2] = offset;
    grid[3] = instances;
    grid[4] &= UINT32_MAX;
    return 1;
}

static int append_binding(void *uc, Gate *gate, uint32_t index, const uint64_t *args, Transfer access)
{
    BindingRun *run = gate->bindings;
    if (!run || run->used >= run->limit || run->used >= MAX_BINDINGS ||
        index != run->index || args[0] != run->receiver || !args[1] || !run->epoch)
        return 0;
    unsigned op = run->render ? VERTEX_BUFFER : 0;
    unsigned end = run->render ? OPS : VERTEX_BUFFER;
    while (op < end && args[1] != run->selectors[op])
        ++op;
    // Register-only operations never require a data callback on a miss.
    if (op == end || (access && op >= VERTEX_OFFSET && op <= VISIBILITY) ||
        (access && op < VERTEX_BYTES && op != GROUPS && op != THREADS &&
         op != INDIRECT && op != BARRIER && op != COMPUTE_BYTES))
        return 0;
    if (op >= VERTEX_BUFFERS && op <= FRAGMENT_SAMPLERS)
        return append_range(uc, gate, args, op, access);
    uint64_t grid[6], a = args[2], b = args[3], c = args[4];
    const Owner *buf, *binding = NULL, *second = NULL;
    if (run->pending_count >= MAX_BINDINGS)
        return 0;
    switch (op) {
    case COMPUTE_BYTES:
    case VERTEX_BYTES:
    case FRAGMENT_BYTES: {
        // Copy now. The guest may immediately reuse its parameter storage.
        // Each call to the translation engine accepts at most 128 bytes.
        // Do not publish the offset, slot or record on a partial read.
        if (!access || !a || !b || b > 4096 || c >= SLOTS ||
            a > UINT64_MAX - (b - 1) || b > sizeof(run->payload) - run->byte_count)
            return 0;
        uint64_t *dst = run->payload + run->byte_count / 8;
        for (uint32_t copied = 0; copied < b; copied += 128) {
            uint32_t n = b - copied > 128 ? 128 : (uint32_t)b - copied;
            if (!access(uc, a + copied, dst + copied / 8, 0x10000u + n, 0))
                return 0;
        }
        if (op == COMPUTE_BYTES)
            run->valid_slots &= ~(1u << c);
        else
            run->buffers[(op == FRAGMENT_BYTES ? SLOTS : 0) + c] = 0;
        run->byte_count += ((uint32_t)b + 7) & ~7u;
        break;
    }
    case THREADGROUP_MEMORY:
        if (b >= SLOTS)
            return 0;
        break;
    case DEPTH_BIAS:
    case BLEND_COLOR: {
        if (!uc || !run->read || !run->s0)
            return 0;
        uint32_t bits[4] = {0};
        for (int i = 0; i < (op == DEPTH_BIAS ? 3 : 4); ++i)
            if (run->read(uc, run->s0 + i, &bits[i]))
                return 0;
        memcpy(grid, bits, sizeof(bits));
        break;
    }
    case DIRECT:
    case DIRECT_INSTANCED:
    case DIRECT_BASE:
        if (access || a > 4 || (run->pipeline != 1 && run->pipeline != (a + 1) / 2 + 2) ||
            b > (1u << 24) || c > (1u << 24) - b ||
            (op != DIRECT && args[5] > (1u << 20)))
            return 0;
        grid[0] = op == DIRECT ? 1 : args[5];
        grid[1] = op == DIRECT_BASE ? args[6] : 0;
        break;
    case VISIBILITY:
        // Disabling visibility with no target is a message but emits no
        // GPU record. An unverified worker target remains a hard miss.
        if (!run->visibility && !a)
            break;
        buf = known(gate, run->visibility, BUFFER);
        if (!buf || a > 2 || (a && ((b & 7) || buf->length < 8 || b > buf->length - 8)))
            return 0;
        break;
    case VIEWPORT:
    case SCISSOR: {
        unsigned bytes = op == VIEWPORT ? 48 : 32;
        if (!access || !a || a > UINT64_MAX - (bytes - 1) ||
            !access(uc, a, grid, 0x10000u + bytes, 0))
            return 0;
        break;
    }
    case INDEXED_ARGS:
        // The GPU consumes the argument bytes. Validate both live buffer
        // identities and the complete argument range before acquiring either.
        binding = known(gate, c, BUFFER);
        second = known(gate, args[6], BUFFER);
        if (a > 4 || (run->pipeline != 1 && run->pipeline != (a + 1) / 2 + 2) ||
            b > 1 || !binding || !second ||
            (args[5] & ((2u << b) - 1)) || args[5] >= binding->length ||
            (args[7] & 3) || second->length < 20 || args[7] > second->length - 20 ||
            run->pending_count > MAX_BINDINGS - 2)
            return 0;
        grid[0] = args[5];
        grid[1] = args[7];
        grid[2] = args[6];
        break;
    case INDEXED_DRAW:
        if (!access)
            return 0;
        binding = known(gate, args[5], BUFFER);
        if (!indexed_args(uc, gate, args, binding, grid, access))
            return 0;
        break;
    case BUFFER:
        buf = binding = known(gate, a, BUFFER);
        if (!buf || c >= SLOTS || b >= buf->length)
            return 0;
        run->valid_slots |= 1u << c;
        run->buffers[c] = a;
        break;
    case OFFSET:
        if (b >= SLOTS || !(run->valid_slots & (1u << b)) ||
            !(buf = held(gate, run->buffers[b], BUFFER)) || a >= buf->length)
            return 0;
        binding = buf;
        break;
    case PIPELINE:
        if (!(binding = known(gate, a, PIPELINE)))
            return 0;
        run->pipeline = 1;
        break;
    case TEXTURE:
    case SAMPLER:
        if (b >= (op == TEXTURE ? 128 : 16) || !(binding = known(gate, a, op)))
            return 0;
        break;
    case GROUPS:
    case THREADS:
        if (!run->pipeline || !words(uc, gate, a, grid, 3, access) ||
            !words(uc, gate, b, grid + 3, 3, access))
            return 0;
        break;
    case INDIRECT:
        buf = binding = known(gate, a, BUFFER);
        if (!run->pipeline || !buf || (b & 3) || buf->length < 12 ||
            b > buf->length - 12 || !words(uc, gate, c, grid, 3, access))
            return 0;
        break;
    case BARRIER: {
        uint64_t tokens[MAX_BARRIER];
        if (!b || b > MAX_BARRIER || !words(uc, gate, a, tokens, (unsigned)b, access))
            return 0;
        for (unsigned i = 0; i < b; ++i) {
            if (!held(gate, tokens[i], BUFFER) && !held(gate, tokens[i], TEXTURE))
                return 0;
        }
        break;
    }
    case VERTEX_OFFSET:
    case FRAGMENT_OFFSET:
        if (b >= SLOTS)
            return 0;
        buf = held(gate, run->buffers[(op == FRAGMENT_OFFSET ? SLOTS : 0) + b], BUFFER);
        if (!buf || a >= buf->length)
            return 0;
        break;
    case VERTEX_BUFFER:
    case FRAGMENT_BUFFER:
    case OBJECT_BUFFER:
    case MESH_BUFFER:
        buf = binding = known(gate, a, BUFFER);
        if (c >= SLOTS || (a && (!buf || b >= buf->length)))
            return 0;
        if (op == VERTEX_BUFFER || op == FRAGMENT_BUFFER)
            run->buffers[(op == FRAGMENT_BUFFER ? SLOTS : 0) + c] = a;
        break;
    case VERTEX_TEXTURE:
    case FRAGMENT_TEXTURE:
    case VERTEX_SAMPLER:
    case FRAGMENT_SAMPLER:
    case OBJECT_TEXTURE:
    case MESH_TEXTURE:
    case OBJECT_SAMPLER:
    case MESH_SAMPLER: {
        unsigned kind = (op <= FRAGMENT_TEXTURE || op == OBJECT_TEXTURE || op == MESH_TEXTURE)
                            ? TEXTURE : SAMPLER;
        if (b >= (kind == TEXTURE ? 128 : 16) || (a && !(binding = known(gate, a, kind))))
            return 0;
        break;
    }
    case RENDER_PIPELINE:
    case DEPTH_STENCIL:
        // A nil depth state resets depth testing. A pipeline is mandatory.
        if ((op == RENDER_PIPELINE || a) && !(binding = known(gate, a, op)))
            return 0;
        if (op == RENDER_PIPELINE)
            // Only a checked pipeline binding publishes the topology.
            run->pipeline = binding->storage_info <= 4 ? (unsigned)binding->storage_info : 0;
        break;
    case TRIANGLE_FILL:
    case CULL:
    case WINDING:
    case DEPTH_CLIP:
        if (a > (op == CULL ? 2u : 1u))
            return 0;
        break;
    case STENCIL_REF:
    case STENCIL_REFS:
        break;
    case SCOPE:
        if (!a || a > 3)
            return 0;
        break;
    default:
        return 0;
    }
    // No changes to resource lifetime or epoch on a failed attempt.
    add_binding(gate, second);
    add_binding(gate, binding);
    run->messages[run->message_count++] = (uint8_t)op;
    run->codes[run->used] = (uint8_t)op;
    run->tokens[run->used] = binding ? binding->token : 0;
    binding_record(run->records + run->used, op, a, b, c, grid);
    if (op == VISIBILITY && !run->visibility)
        run->records[run->used].op = 0;
    ++run->used;
    if (access) {
        if (run->render || op == COMPUTE_BYTES)
            ++gate->inline_calls;
        else if (op == BARRIER)
            ++gate->inline_barriers;
        else
            ++gate->inline_dispatches;
    }
    return 1;
}

// The synchronous slow path alone grows Unicorn memory. A hit never
// changes a guest page, invokes a callback, or touches an arbitrary pointer.
static int arena_import(Gate *gate, Entry *entry, uint64_t *value)
{
    Arena *a = gate->arena;
    // A pending compute batch owns its parameter snapshots. Allocator
    // metadata lives outside the guest and cannot alter these records.
    if (!a || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit && gate->bindings->render))
        return 0;
    if (entry->reg == 1) {
        uint64_t p = arena_alloc(a, *value, 16, NULL);
        if (!p)
            return 0;
        *value = p;
    } else if (entry->reg == -1 && can_release(a, *value) && arena_free(a, *value) == 1) {
        *value = 0;
    } else {
        return 0;
    }
    ++a->direct;
    ++entry->calls;
    return 1;
}

// Resize in the same order as GuestProcess: allocate a distinct block,
// preserve exactly min(old, requested) bytes and only then release old.
// Reserve metadata for both operations before making an observable write.
// No guest callbacks or map changes are possible between reservation and
// commit. A 16-byte allocation needs no split node, and free needs at most
// one. No copy uses guest-supplied host addresses.
static int arena_move(Gate *gate, Entry *entry, uint64_t *x, void *uc, Transfer access)
{
    Arena *a = gate->arena;
    int clear = entry->kind == ZEROED;
    uint64_t old = clear ? 0 : x[0], n = x[1];
    if (!a || !can_release(a, old) || gate->pending || !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit) ||
        descriptor_active(gate))
        return 0;
    if (clear) {
        if (n && x[0] > a->limit / n)
            return 0;
        n *= x[0];
    }
    if (n > a->limit)
        return 0;
    uint32_t size = old ? arena_size(a, old) : 0;
    if (old && !size)
        return 0;
    uint64_t copy = n < size ? n : size;
    if (!n)
        n = 1;
    uint32_t units = ((uint32_t)n + 15) >> 4;
    Span *fit = best_span(a->root, units);
    uint64_t p = fit ? a->base + (uint64_t)fit->start * 16 : (a->top + 15) & ~UINT64_C(15);
    uint32_t i = (uint32_t)((p - a->base) >> 4);
    if (p + (uint64_t)units * 16 > a->end || !prepare(a, i) ||
        (fit && fit->units > units && !prepare(a, i + units)))
        return 0;
    if (old) {
        if (!prepare(a, (uint32_t)((old - a->base + size - 1) >> 4)))
            return 0;
        if (!a->spare) {
            Span *spare = acquire_span(a);
            if (!spare)
                return 0;
            recycle(a, spare);
        }
    }
    // The untouched high-water region is already zero, as in Arena.allocate.
    if (clear && fit)
        copy = n;
    uint64_t args[] = { old, copy };
    if (copy && !access(uc, p, args, UINT32_MAX - 1, 1))
        return 0;
    x[0] = arena_alloc(a, n, 16, NULL);
    if (old)
        arena_free(a, old);
    ++entry->calls;
    if (clear)
        ++gate->inline_calloc;
    else
        ++gate->inline_realloc;
    return 1;
}

// A slot contains a checked address and an owner, or zero for unlocked.
// LockOwners handles the same slots on every Python access. Only an
// uncontended release or last-waiter handoff can publish an owner slot.
enum { LOCK_SLOTS = 4096 };
static int simple_lock(Gate *gate, Entry *entry, uint64_t *x, void *uc, Transfer access)
{
    uint64_t p = *x;
    int unfair = entry->kind == UNFAIR;
    uint64_t *table = unfair ? gate->unfair_slots : gate->mutex_slots;
    if (!table || !gate->thread || !p || (p & 3) || gate->pending ||
        !gate->draws || gate->draws->limit || (gate->bindings && gate->bindings->limit) ||
        descriptor_active(gate))
        return 0;
    uint64_t *slot = table + 2 * (((p >> 2) ^ (p >> 14)) & (LOCK_SLOTS - 1));
    int unlock = entry->reg == -1;
    if (slot[0] != p || (unlock ? slot[1] != gate->thread : slot[1] != 0))
        return 0;
    if (unfair) {
        // The checked copy can also reach a lock in the image's writable
        // data segment. A 4-byte transaction never touches the adjacent word.
        // Read and write run in one cooperative guest slice.
        uint64_t word = 0;
        if (!access || !uc || !access(uc, p, &word, UINT32_MAX, 0) || word != (uint32_t)unlock)
            return 0;
        word = (uint32_t)!unlock;
        if (!access(uc, p, &word, UINT32_MAX, 1))
            return 0;
        ++gate->unfair_calls;
    }
    // A trylock reaches this point only for a known, free slot. Contention
    // and recursive acquisition stay with the scheduler. The two APIs
    // return different values on success (zero for pthreads, true for os).
    slot[1] = unlock ? 0 : gate->thread;
    *x = unfair && entry->reg == 2;
    ++entry->calls;
    ++gate->lock_calls;
    return 1;
}

// Bit 63 is reserved for a reader set. Plain owner words keep the
// original encoding (thread << 1 | writer). No tag can be promoted or
// reused until all CPUs have stopped. One reader per ID is fast, while
// recursion, large sets and queue management stay with the scheduler.
#define RW_READERS (UINT64_C(1) << 63)

static int worker_rw(Gate *gate, int op, volatile LONG64 *owner)
{
    const uint64_t id = gate->thread;
    const uint64_t self = id << 1;
    const uint64_t bit = id <= 63 ? UINT64_C(1) << (id - 1) : 0;
    if (op == 1)
        return InterlockedCompareExchange64(owner, (LONG64)(self | 1), 0) == 0;
    uint64_t old = (uint64_t)InterlockedCompareExchange64(owner, 0, 0);
    for (unsigned attempt = 0; attempt < 8; ++attempt) {
        uint64_t next;
        if (op < 0) {
            if (old & RW_READERS) {
                if (!(old & bit))
                    return 0;
                next = old ^ bit;
                if (next == RW_READERS)
                    next = 0;
            } else {
                if ((old >> 1) != id)
                    return 0;
                next = 0;
            }
        } else if (!old) {
            next = self;
        } else if (old & RW_READERS) {
            if (!bit || (old & bit))
                return 0;
            next = old | bit;
        } else {
            const uint64_t other = old >> 1;
            if (!bit || (old & 1) || other == id || !other || other > 63)
                return 0;
            next = RW_READERS | bit | (UINT64_C(1) << (other - 1));
        }
        uint64_t seen = (uint64_t)InterlockedCompareExchange64(owner, (LONG64)next, (LONG64)old);
        if (seen == old) {
            gate->joined_readers += op == 0 && old != 0;
            return 1;
        }
        old = seen;
    }
    return 0;
}

// A shared round freezes every address tag and parks the scheduler until
// the last CPU stops. Only the second word is mutable. Never wait on a
// guest lock in a Windows thread. A failed CAS returns to the original
// SVC so the scheduler can promote the owner and handle the wait queue.
static int worker_lock(Gate *gate, Entry *entry, uint64_t *x)
{
    const uint64_t key = x[0];
    const int rw = entry->kind == WORKER_RW;
    const int unlock = entry->reg == -1;
    uint64_t *table = rw ? gate->rw_slots : gate->mutex_slots;
    if (!table || !key || (key & 3) || !gate->thread || gate->thread > INT32_MAX ||
        gate->pending || gate->draws->limit || gate->bindings || gate->arc_return ||
        entry->reg < -1 || entry->reg > (rw ? 1 : 2) || (!rw && !entry->reg))
        return 0;
    const unsigned i = rw ? (((key >> 3) ^ (key >> 17)) & 16383)
                          : (((key >> 2) ^ (key >> 14)) & (LOCK_SLOTS - 1));
    uint64_t *slot = table + 2 * i;
    if (slot[0] != key)
        return 0;
    volatile LONG64 *owner = (volatile LONG64 *)(slot + 1);
    if (rw) {
        if (!worker_rw(gate, entry->reg, owner))
            return 0;
    } else {
        const LONG64 self = (LONG64)gate->thread;
        const LONG64 expected = unlock ? self : 0;
        if (InterlockedCompareExchange64(owner, unlock ? 0 : self, expected) != expected)
            return 0;
    }
    x[0] = 0;
    ++entry->calls;
    if (rw)
        ++gate->rw_calls;
    else
        ++gate->lock_calls;
    return 1;
}

// Reserve the owner while testing the guest's 32-bit state. A competing
// lane can only miss and park at its original SVC. The scheduler cannot
// observe the temporary tag until all lanes have joined. Atomically
// restore the previous owner on a stale word or failed memory check.
static int worker_unfair(void *uc, Gate *gate, Entry *entry, uint64_t *x, Transfer access)
{
    uint64_t key = x[0];
    if (!gate->unfair_slots || !key || (key & 3) || !gate->thread || gate->thread > INT32_MAX ||
        gate->pending || !gate->draws || gate->draws->limit || gate->bindings || gate->arc_return ||
        (entry->reg != -1 && entry->reg != 1 && entry->reg != 2))
        return 0;
    uint64_t *slot = gate->unfair_slots + 2 * (((key >> 2) ^ (key >> 14)) & (LOCK_SLOTS - 1));
    if (slot[0] != key)
        return 0;
    int unlock = entry->reg == -1;
    LONG64 self = (LONG64)gate->thread;
    LONG64 expected = unlock ? self : 0;
    volatile LONG64 *owner = (volatile LONG64 *)(slot + 1);
    if (InterlockedCompareExchange64(owner, -1, expected) != expected)
        return 0;
    uint64_t word = (uint32_t)unlock;
    if (!access(uc, key, &word, 0x70004u, 1)) {
        InterlockedExchange64(owner, expected);
        return 0;
    }
    InterlockedExchange64(owner, unlock ? 0 : self);
    x[0] = entry->reg == 2;
    ++entry->calls;
    ++gate->lock_calls;
    ++gate->unfair_calls;
    return 1;
}

static int host_send(Gate *gate, uint64_t *x)
{
    HostSends *s = gate->host;
    const BindingRun *run = gate->bindings;
    if (!s || !run || !x[0] || !x[1] || s->used >= MAX_BINDINGS ||
        gate->pending || gate->draws->limit || descriptor_active(gate) ||
        (run->limit && run->render))
        return 0;
    unsigned op;
    uint64_t value = 0;
    if (x[0] == s->receiver) {
        FoundationLock *lock = s->guard;
        if (!lock || !gate->thread || lock->waiters)
            return 0;
        if (x[1] == s->selectors[NS_UNLOCK]) {
            if (lock->owner != gate->thread)
                return 0;
            op = NS_UNLOCK;
            lock->owner = 0;
        } else if (x[1] == s->selectors[NS_LOCK]) {
            if (lock->owner)
                return 0;
            op = NS_LOCK;
            lock->owner = gate->thread;
        } else if (x[1] == s->selectors[NS_TRY]) {
            op = NS_TRY;
            if (!lock->owner) {
                lock->owner = gate->thread;
                value = 1;
            }
        } else {
            return 0;
        }
        ++s->locks;
    } else {
        if (x[1] == s->selectors[PIPELINE_MAX])
            op = PIPELINE_MAX;
        else if (x[1] == s->selectors[PIPELINE_WIDTH])
            op = PIPELINE_WIDTH;
        else
            return 0;
        Owner *slot = owner(gate->ownership, x[0]);
        if (!slot || slot->binding_kind != PIPELINE)
            return 0;
        // For a compute pipeline the two halves hold immutable limits.
        value = (uint32_t)(slot->length >> (op == PIPELINE_MAX ? 0 : 32));
        if (!value)
            return 0;
        ++s->queries;
    }
    s->positions[s->used] = (uint16_t)run->message_count;
    s->receivers[s->used] = x[0];
    s->codes[s->used++] = (uint8_t)op;
    x[0] = value;
    return 1;
}

// Invoked only by a cooperating AArch64 translator at a registered SVC.
// On a miss leave all registers and bridge state untouched. Never invoke
// Python, stop the VM, or touch guest memory inside a translated block.
// Only the ordinary objc_msgSend slot is marked here. Its nil branch
// returns zero before selector resolution. No reads of x1, object tables,
// guest memory or ARC state. Super sends take a non-null objc_super *.
static int nil_message(Gate *gate, Entry *entry, uint64_t receiver)
{
    if (receiver || entry->kind != SERVICE || entry->reg != 1 || gate->pending)
        return 0;
    ++gate->nil_messages;
    return 1;
}

// The parked scheduler gives each shared worker its own pool journal.
// Addresses in its resource log are already checked guest tokens. Preserve
// their position relative to alloc/init/release without exposing a pool
// object to any resource operation.
static PoolRun *worker_order(Gate *gate)
{
    return gate->pools && gate->pools->cursor ? gate->pools : NULL;
}

static int worker_render(void *uc, Gate *gate, uint32_t index, uint64_t *x, Transfer access)
{
    PoolRun *order = worker_order(gate);
    BindingRun *run = order ? order->render : NULL;
    if (!run || !run->sources || !run->render || run->receiver != x[0] ||
        order->used >= POOL_ORDER || gate->pending)
        return 0;
    // No parent gate pointers. Only the worker's own stack qualifies for
    // argument arrays. Inline data still requires a checked guest copy.
    Gate local = {0};
    local.bindings = run;
    local.ownership = gate->ownership;
    if (!append_binding(uc, &local, index, x, access))
        return 0;
    order->order[order->used++] = LOG_RENDER | run->messages[run->message_count - 1];
    x[0] = 0;
    return 1;
}

// Only one lane can observe or update a mutable attachment in a
// round. A competing lane leaves its SVC intact for the joined parent.
// No reference can go away here. Replacing a target or materializing a
// lazy color slot always needs the checked host implementation.
static int pass_send(Gate *gate, uint64_t *x, PoolRun *order)
{
    PoolRun *pool = gate->pools;
    PassRun *run = pool ? pool->passes : NULL;
    uint64_t key = x[0], sel = x[1];
    if (!run || !sel || (key & 15) || run->used >= PASS_LOG ||
        pool->used >= POOL_ORDER || gate->pending || gate->draws->limit ||
        descriptor_active(gate) || (gate->host && gate->host->used) ||
        (!order && gate->bindings && gate->bindings->limit))
        return 0;
    PassTable *table = run->table;
    PassSlot *slot = &table->slots[(key >> 4) & (PASS_SLOTS - 1)];
    if (slot->token != key)
        return 0;
    unsigned op = 0;
    while (op < PASS_OPS && sel != table->selectors[op])
        ++op;
    uint64_t result = 0, arg = x[2];
    if (slot->kind == PASS_ROOT) {
        if (op <= PASS_S) {
            if (!(result = slot->fields[op]))
                return 0;
        } else {
            // Width and height use the host's extent cap. Layer/sample
            // counts fit in uint32_t. A visibility change needs real
            // ownership updates and cannot be deferred to the join.
            if (op < PASS_WIDTH || op >= PASS_OPS ||
                (op <= PASS_HEIGHT && arg > 8192) ||
                (op >= PASS_LAYERS && op < PASS_VISIBILITY && arg > UINT32_MAX) ||
                (op == PASS_VISIBILITY && arg != slot->fields[3]))
                return 0;
            if (order) {
                LONG64 lane = (LONG64)(uintptr_t)run;
                LONG64 owner = InterlockedCompareExchange64(&slot->lane, lane, 0);
                if (owner && owner != lane)
                    return 0;
            }
        }
    } else if (slot->kind == PASS_ARRAY) {
        if (op != PASS_INDEX || arg >= 8 || !(result = slot->fields[arg]))
            return 0;
    } else {
        if (op < PASS_LEVEL || op > PASS_GET_STORE ||
            (op == PASS_CLEAR && slot->kind != PASS_STENCIL))
            return 0;
        // Only the host can change fields 0 and 1, including across
        // workers. A texture change must not even claim the row.
        if (op >= PASS_SET_TEXTURE && op <= PASS_SET_RESOLVE &&
            arg != slot->fields[op - PASS_SET_TEXTURE])
            return 0;
        if (order) {
            LONG64 lane = (LONG64)(uintptr_t)run;
            LONG64 owner = InterlockedCompareExchange64(&slot->lane, lane, 0);
            if (owner && owner != lane)
                return 0;
        }
        if (op == PASS_GET_LOAD || op == PASS_GET_STORE)
            result = slot->fields[2 + op - PASS_GET_LOAD];
        else if (op == PASS_LOAD || op == PASS_STORE)
            slot->fields[2 + op - PASS_LOAD] = arg;
        else if (op == PASS_TEXTURE || op == PASS_RESOLVE)
            result = slot->fields[op - PASS_TEXTURE];
        else if (op == PASS_CLEAR)
            arg &= 255;
    }
    uint32_t n = run->used++;
    run->tokens[n] = key;
    run->ops[n] = (uint8_t)op;
    run->values[n] = arg;
    pool->order[pool->used++] = (uint16_t)(LOG_PASS | n);
    x[0] = result;
    return 1;
}

// A borrowed render encoder and the scheduler's own pool journal can
// also share one order log on the parent. Nothing here can autorelease
// an object. Complete all pending holds before a reference count change.
static int parent_binding(void *uc, Gate *gate, uint32_t index, const uint64_t *args, Transfer access)
{
    PoolRun *pool = gate->pools;
    BindingRun *run = gate->bindings;
    if (!pool || !pool->render)
        return (!pool || !pool->count) && append_binding(uc, gate, index, args, access);
    if (pool->used >= POOL_ORDER || run != pool->render || !run->render ||
        !append_binding(uc, gate, index, args, access))
        return 0;
    pool->order[pool->used++] = LOG_RENDER | run->messages[run->message_count - 1];
    return 1;
}

static int resource_send(Gate *gate, uint64_t *x, PoolRun *order)
{
    const ResourceMethods *m = gate->resources;
    uint64_t key = x[0], sel = x[1];
    const BindingRun *run = gate->bindings;
    int mixed = run && run->limit;
    if (!m || !key || (key & 15) || !sel || gate->resource_count >= 32 ||
        gate->pending || gate->draws->limit || descriptor_active(gate) ||
        (mixed && !order ? !gate->host || gate->host->used >= MAX_BINDINGS : gate->host && gate->host->used) ||
        (!order && (gate->heap_hits || (gate->pools && gate->pools->count))))
        return 0;
    unsigned op = 0;
    while (op < RES_METHODS && sel != m->selectors[op])
        ++op;
    // Only immutable getters can commute with an earlier command. In
    // particular, never apply a retain or release ahead of a pending hold.
    if (op == RES_METHODS || (mixed && op < RES_BUFFER))
        return 0;
    for (unsigned i = 0; i < ARC_PROBES; ++i) {
        Owner *slot = m->slots + (((key >> 4) + i) & (ARC_SLOTS - 1));
        if (slot->token != key)
            continue;
        if (slot->pending && (!mixed || op < RES_BUFFER))
            return 0;
        if (op >= RES_BUFFER) {
            if (op <= RES_PARENT) {
                // A low bit distinguishes a checked nil link from an unpublished row.
                if (slot->binding_kind != TEXTURE || !(slot->texture_buffer & 1))
                    return 0;
                x[0] = op == RES_BUFFER ? slot->texture_buffer & ~UINT64_C(1) : slot->texture_parent;
            } else if (op >= RES_FORMAT) {
                // Immutable constructor values. A view has its own format
                // and mip dimensions, independent of the backing texture.
                if (slot->binding_kind != TEXTURE || !(slot->texture_buffer & 1) || !slot->storage_info)
                    return 0;
                x[0] = (slot->storage_info >> (20 * (op - RES_FORMAT))) & 0xfffffu;
            } else if (op == RES_SIZE) {
                if (slot->binding_kind != HEAP_KIND || !slot->storage_info)
                    return 0;
                x[0] = slot->storage_info;
            } else {
                // Only a guest VA may be returned. The first contents call
                // always goes through the mapping and ownership checks.
                uint64_t mode = slot->storage_info & 15;
                if (slot->binding_kind != BUFFER || !mode || mode > 3)
                    return 0;
                if (op == RES_CONTENTS || op == RES_LENGTH) {
                    uint64_t value = op == RES_CONTENTS ? slot->guest_address : slot->guest_length;
                    if (!value || (op == RES_CONTENTS && mode == 3))
                        return 0;
                    x[0] = value;
                } else
                    x[0] = op == RES_HEAP ? slot->storage_info & ~UINT64_C(15) : mode - 1;
            }
            if (mixed && !order) {
                HostSends *s = gate->host;
                s->positions[s->used] = (uint16_t)run->message_count;
                s->receivers[s->used] = key;
                s->codes[s->used++] = (uint8_t)(HOST_OPS + op);
                ++gate->inline_calls;
            } else {
                gate->resource_sends[gate->resource_count++] = key | op;
            }
            return 1;
        }
        const unsigned release = op;
        if (slot->binding_kind >= 64 || !(m->masks[release] & (UINT64_C(1) << slot->binding_kind)))
            return 0;
        volatile LONG64 *refs = (volatile LONG64 *)&slot->refs;
        LONG64 n = InterlockedCompareExchange64(refs, 0, 0);
        for (;;) {
            if (n <= (LONG64)release || n == INT64_MAX)
                return 0; // includes the last decrement
            LONG64 seen = InterlockedCompareExchange64(refs, release ? n - 1 : n + 1, n);
            if (seen == n)
                break;
            n = seen;
        }
        gate->resource_sends[gate->resource_count++] = key | release;
        if (release)
            x[0] = 0;
        return 1;
    }
    // A just-reserved object has no published owner slot yet. Only
    // the allocating lane can observe these immutable fields. Use the
    // same frozen selectors and ordered resource log as for live buffers.
    PlacementRun *reserved = order ? order->placements : NULL;
    if (reserved && (op == RES_HEAP || op == RES_STORAGE || op == RES_LENGTH)) {
        for (unsigned i = (unsigned)reserved->used; i; --i) {
            const Placement *row = &reserved->rows[i-1];
            if (key == row->token) {
                x[0] = op == RES_HEAP ? row->heap :
                       op == RES_STORAGE ? (row->options >> 4) & 15 : row->length;
                gate->resource_sends[gate->resource_count++] = key | op;
                return 1;
            }
        }
    }
    return 0;
}

static const HeapRow *requirements(const HeapQueries *h, uint64_t n, uint64_t options)
{
    // Page- and 64 KiB-aligned sizes used to compete for the same rows.
    uint64_t mix = (n ^ (options << 32)) * UINT64_C(0x9e3779b97f4a7c15);
    const HeapRow *row = &h->rows[mix >> 52];
    return row->alignment && row->length == n && row->options == options ? row : NULL;
}

static int heap_query(Gate *gate, uint64_t *x, PoolRun *order)
{
    const HeapQueries *h = gate->heap;
    if (!h || !x[0] || h->receiver != x[0] || h->selector != x[1] ||
        gate->pending || gate->draws->limit || (gate->bindings && gate->bindings->limit) ||
        descriptor_active(gate) || (gate->host && gate->host->used) ||
        (!order && (gate->resource_count || (gate->pools && gate->pools->count))))
        return 0;
    const uint64_t n = x[2], options = x[3];
    const HeapRow *row = requirements(h, n, options);
    if (!row)
        return 0;
    x[0] = row->size;
    x[1] = row->alignment;
    ++gate->heap_hits;
    return 1;
}

// Reserve only the checked 32-byte guest identity. Unknown identities
// (including a sibling's new token) cannot be dereferenced by a service
// until after the whole group joins. The first contents request still
// leaves its SVC intact. No driver pointer ever reaches a worker.
static int reserve_placement(Gate *gate, PoolRun *order, uint64_t *x)
{
    PlacementRun *run = order->placements;
    if (!run || run->used >= PLACEMENTS || !gate->heap || !gate->resources ||
        !x[0] || (x[0] & 15) || !x[1] || x[1] != run->budget->selector ||
        gate->pending || gate->draws->limit || order->limit < 32)
        return 0;
    PlacementBudget *b = run->budget;
    const uint64_t n = x[2], opts = x[3], off = x[4];
    if (!n || n > b->maximum || (opts & ~UINT64_C(0x331)) || (opts >> 8) > 2 ||
        n > (uint64_t)INT64_MAX - b->page)
        return 0;
    const HeapRow *req = requirements(gate->heap, n, opts);
    if (!req || req->size < n || (req->alignment & (req->alignment - 1)) ||
        (off & (req->alignment - 1)))
        return 0;
    const Owner *heap = NULL;
    for (unsigned i = 0; i < ARC_PROBES; i++) {
        const Owner *s = gate->resources->slots + (((x[0] >> 4) + i) & (ARC_SLOTS - 1));
        if (s->token == x[0]) {
            heap = s;
            break;
        }
    }
    if (!heap || heap->binding_kind != HEAP_KIND || heap->device != gate->heap->receiver ||
        heap->length != (opts & 255) + 1 || off > heap->storage_info ||
        req->size > heap->storage_info - off)
        return 0;
    // The byte/handle limits belong to this group. A failed cursor CAS
    // gives both credits back before falling through to the original SVC.
    uint64_t prior = (uint64_t)InterlockedCompareExchange64(order->cursor, 0, 0);
    uint64_t token = (prior + 15) & ~UINT64_C(15);
    if (token < prior || token > order->end || order->end - token < 32)
        return 0;
    LONG64 size = (LONG64)((n + b->page - 1) & ~(b->page - 1));
    if (InterlockedDecrement64(&b->handles) < 0) {
        InterlockedIncrement64(&b->handles);
        return 0;
    }
    if (InterlockedExchangeAdd64(&b->bytes, -size) < size ||
        (uint64_t)InterlockedCompareExchange64(order->cursor, (LONG64)(token + 32),
                                               (LONG64)prior) != prior) {
        InterlockedExchangeAdd64(&b->bytes, size);
        InterlockedIncrement64(&b->handles);
        return 0;
    }
    run->rows[run->used] = (Placement){token, x[0], n, opts, off};
    order->order[order->used++] = (uint16_t)(LOG_PLACEMENT | run->used++);
    x[0] = token;
    return 1;
}

// No guest address is dereferenced. A miss cannot change the allocation
// cursor, receiver or pending pool. A different message materializes the
// open rows before it can retain, reference or autorelease any object.
static int pool_send(Gate *gate, const Entry *entry, uint64_t *x)
{
    PoolRun *r = gate->pools;
    Arena *a = gate->arena;
    if (!r || (!a && !r->cursor) || (entry->reg == 1 && r->used >= POOL_ORDER) ||
        gate->pending || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit && !r->render) || descriptor_active(gate) ||
        (gate->host && gate->host->used))
        return 0;
    uint32_t i = r->count;
    unsigned stage;
    uint32_t top = r->active ? r->stack[r->active - 1] : 0;
    unsigned current = r->active ? r->stages[top] : 0;
    if (entry->reg == 2 || (entry->reg == 1 && r->receiver && x[0] == r->receiver &&
                            x[1] && x[1] == r->alloc)) {
        if (i >= POOL_ROWS || current == POOL_ALLOC)
            return 0;
        stage = entry->reg == 2 ? POOL_PUSH : POOL_ALLOC;
    } else {
        if (!current) {
            // Only the frozen empty top of this guest pthread is eligible.
            // No releases, weak writes or callbacks on the worker itself.
            if (r->closed || !r->outer || entry->reg != 1 ||
                x[0] != r->outer || !r->release || x[1] != r->release)
                return 0;
            r->closed = 1;
            r->order[r->used++] = LOG_EMPTY_POOL;
            ++r->messages;
            x[0] = 0;
            return 1;
        }
        i = top;
        if (current == POOL_PUSH) {
            if (entry->reg != 3 || x[0] != r->tokens[i])
                return 0;
            stage = POOL_POP;
        } else {
            if (entry->reg != 1 || x[0] != r->objects[i] || !x[1])
                return 0;
            if (current == POOL_ALLOC && x[1] == r->init)
                stage = POOL_INIT;
            else if (current == POOL_INIT && x[1] == r->release)
                stage = POOL_RELEASE;
            else
                return 0;
        }
    }
    if (stage == POOL_RELEASE || stage == POOL_POP) {
        x[0] = 0;
        --r->active;
    } else {
        uint64_t n = stage == POOL_ALLOC ? 32 : 8;
        uint64_t addr, end = a ? a->end : r->end;
        if (n > (a ? a->limit : r->limit))
            return 0;
        uint64_t old = a ? a->top : (uint64_t)InterlockedCompareExchange64(r->cursor, 0, 0);
        for (unsigned attempt = 0; ; ++attempt) {
            addr = (old + 15) & ~UINT64_C(15);
            if (attempt == 8 || addr < old || addr > end || n > end - addr)
                return 0;
            if (a) {
                a->top = addr + n;
                break;
            }
            uint64_t seen = (uint64_t)InterlockedCompareExchange64(r->cursor, (LONG64)(addr + n), (LONG64)old);
            if (old == seen)
                break;
            old = seen;
        }
        if (stage == POOL_ALLOC) {
            r->objects[i] = addr;
            r->tokens[i] = 0;
        } else {
            if (stage == POOL_PUSH)
                r->objects[i] = 0;
            r->tokens[i] = addr;
        }
        if (stage != POOL_INIT) {
            r->stack[r->active++] = (uint8_t)i;
            ++r->count;
            x[0] = addr;
        }
    }
    r->stages[i] = (uint8_t)stage;
    if (entry->reg == 1) {
        // At most three sends per row, including across nested pools.
        r->order[r->used++] = (uint16_t)((i << 2) | stage);
        ++r->messages;
    } else
        ++r->functions;
    return 1;
}

// Guest wall time uses a distinct epoch from QueryPerformanceCounter.
// FILETIME is returned by value into private host storage only.
static int precise_utc(uint64_t *ns)
{
    FILETIME stamp;
    GetSystemTimePreciseAsFileTime(&stamp);
    uint64_t ticks = ((uint64_t)stamp.dwHighDateTime << 32) | stamp.dwLowDateTime;
    uint64_t epoch = UINT64_C(116444736000000000);
    if (ticks < epoch || ticks - epoch > UINT64_MAX / 100)
        return 0;
    *ns = (ticks - epoch) * 100;
    return 1;
}

static int clock_value(Gate *gate, Entry *entry, uint64_t id, uint64_t *ns)
{
    if (gate->pending || !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit) || descriptor_active(gate) ||
        (gate->host && gate->host->used) ||
        // Uptime is a pure register result and cannot observe any open
        // pool. Keep calls with guest-memory writes on the drained path.
        (entry->kind != UPTIME && gate->pools && gate->pools->count))
        return 0;
    if (entry->kind == WALL_TIME)
        return precise_utc(ns);
    if (entry->kind != UPTIME) {
        // clock_gettime/clock_gettime_nsec_np take a 32-bit clockid_t.
        // CPU time, unsupported IDs and errno changes stay with the parent.
        switch ((uint32_t)id) {
            case 0: return precise_utc(ns);
            case 4: case 5: case 6: case 8: case 9: break;
            default: return 0;
        }
    }
    LARGE_INTEGER now;
    if (entry->reg <= 0 || !QueryPerformanceCounter(&now) || now.QuadPart < 0 ||
        now.QuadPart > INT64_MAX / entry->reg)
        return 0;
    *ns = (uint64_t)now.QuadPart * (unsigned)entry->reg;
    return 1;
}

__declspec(dllexport) int try_import(void *opaque, uint32_t index, uint64_t *x)
{
    Gate *gate = opaque;
    if (!gate->enabled || index >= gate->count || !gate->draws)
        return 0;
    Entry *entry = gate->entries + index;
    if (entry->kind == SERVICE || entry->kind == WORKER_OBJC) {
        if (entry->reg == 1 && x[0] && !(gate->arc_return && *gate->arc_return)) {
            PoolRun *worker = worker_order(gate);
            PoolRun *order = worker;
            if (!worker && gate->pools && (gate->pools->render ||
                    (!gate->bindings || !gate->bindings->limit)))
                order = gate->pools;
            // Reserve space before changing a reference count or a register.
            if (order && order->used >= POOL_ORDER)
                return 0;
            if (worker && reserve_placement(gate, worker, x))
                return 1;
            if (pass_send(gate, x, worker))
                return 1;
            if (resource_send(gate, x, order)) {
                if (order)
                    order->order[order->used++] = (uint16_t)(LOG_RESOURCE | (gate->resource_count - 1));
                return 1;
            }
            if (heap_query(gate, x, order)) {
                if (order)
                    order->order[order->used++] = LOG_HEAP;
                return 1;
            }
        }
        if (gate->resource_count && !gate->pools && (x[0] || entry->reg != 1))
            return 0;
    }
    if (entry->kind == WORKER_OBJC) {
        if (gate->pending || (gate->arc_return && *gate->arc_return))
            return 0;
        if (x[0] && entry->reg == 1 && worker_render(NULL, gate, index, x, NULL))
            return 1;
        if (x[0] || entry->reg > 1)
            return entry->reg && pool_send(gate, entry, x);
        ++entry->calls;
        ++gate->inline_calls;
        if (entry->reg == 1)
            ++gate->nil_messages;
        return 1;
    }
    if ((gate->arc_return && *gate->arc_return) || entry->kind == ARC_OFFER) {
        if (!arc_return(gate, entry, x[0]))
            return 0;
        ++gate->inline_calls;
        return 1;
    }
    if (entry->kind == WORKER_NOTIFY) {
        // Only the parked parent can enqueue a condition waiter and
        // release its mutex. A pending wait SVC still owns that mutex.
        uint64_t *waiting = gate->waiting_conditions;
        if (!waiting || !x[0] || (x[0] & 3) || waiting[0] > 128 || gate->pending)
            return 0;
        for (unsigned i = 1; i <= waiting[0]; ++i) {
            if ((waiting[i] & ~UINT64_C(1)) != x[0])
                continue;
            // A timed waiter needs the parent's deadline check. Otherwise
            // reserve one ordered notification. The parent reads records
            // only after joining all lanes, before processing new waits.
            if ((waiting[i] & 1) || !gate->wake_group)
                return 0;
            volatile LONG64 *tail = (volatile LONG64 *)(waiting + 1 + waiting[0]);
            LONG64 pos = InterlockedCompareExchange64(tail, 0, 0);
            for (;;) {
                if (pos < 0 || pos >= 128)
                    return 0;
                LONG64 seen = InterlockedCompareExchange64(tail, pos + 1, pos);
                if (seen == pos)
                    break;
                pos = seen;
            }
            waiting[2 + waiting[0] + pos] = x[0] | (entry->reg != 0);
            // The signalled pthread cannot run until this group returns.
            InterlockedExchange(gate->wake_group, 1);
            break;
        }
        ++entry->calls;
        x[0] = 0;
        return 1;
    }
    if (entry->kind == WORKER_MUTEX || entry->kind == WORKER_RW)
        return worker_lock(gate, entry, x);
    if (entry->kind == MUTEX)
        return simple_lock(gate, entry, x, NULL, NULL);
    if (entry->kind == RW_LOCK || entry->kind == THREAD_IDENTITY) {
        // A current-thread lookup observes neither an encoder nor its
        // pending holds. Non-local handles still need scheduler lookup.
        if (!gate->thread || gate->pending || gate->draws->limit ||
            (entry->kind == RW_LOCK && gate->bindings && gate->bindings->limit) || descriptor_active(gate))
            return 0;
        if (entry->kind == THREAD_IDENTITY) {
            // The current thread is the only identity we cache. Other handles
            // still need scheduler lookup, including null or stale handles.
            if (!gate->pthread || (entry->reg && x[0] != gate->pthread))
                return 0;
            x[0] = entry->reg ? gate->thread : gate->pthread;
            ++gate->identity_calls;
        } else {
            // The host publishes a slot only after init or the final checked
            // release with no waiters. The low bit distinguishes a writer.
            // Materialize any worker reader set, recursion or contention
            // in the scheduler before making a serial change.
            const uint64_t key = x[0];
            if (!gate->rw_slots || !key || (key & 3) || gate->thread >= (RW_READERS >> 1))
                return 0;
            uint64_t *slot = gate->rw_slots + 2 * (((key >> 3) ^ (key >> 17)) & 16383);
            if (slot[0] != key || (slot[1] & RW_READERS))
                return 0;
            if (entry->reg < 0) {
                if ((slot[1] >> 1) != gate->thread)
                    return 0;
                slot[1] = 0;
            } else {
                if (slot[1])
                    return 0;
                slot[1] = (gate->thread << 1) | (entry->reg == 1);
            }
            x[0] = 0;
            ++gate->rw_calls;
        }
        ++entry->calls;
        return 1;
    }
    if (entry->kind == UPTIME || entry->kind == NSEC_TIME) {
        uint64_t ns;
        if (!clock_value(gate, entry, x[0], &ns))
            return 0;
        x[0] = ns;
        ++entry->calls;
        return 1;
    }
    if (entry->kind == ARC_UNSAFE_CLAIM) {
        // LibSystem returns the argument unchanged. A pending +1 offer
        // must go through the canonical service to consume the ARC token.
        if (gate->pending || gate->draws->limit ||
            (gate->bindings && gate->bindings->limit) || descriptor_active(gate) ||
            (gate->host && gate->host->used) || (gate->pools && gate->pools->count))
            return 0;
        ++entry->calls;
        return 1;
    }
    if (entry->kind == UNARY && arena_import(gate, entry, x)) {
        ++gate->arena->inlined;
        return 1;
    }
    if (nil_message(gate, entry, x[0])) {
        ++gate->inline_calls;
        return 1;
    }
    if (entry->kind == SERVICE && gate->pools) {
        if (pool_send(gate, entry, x)) {
            ++gate->inline_calls;
            return 1;
        }
        if ((gate->pools->count || gate->pools->used) && !gate->pools->render)
            return 0;
    }
    if (entry->kind == SERVICE && (append_draw(gate->draws, index, x) || parent_binding(NULL, gate, index, x, NULL))) {
        x[0] = 0;
    } else if (entry->kind == SERVICE) {
        if (!(entry->reg == 1 && host_send(gate, x)) &&
            !append_attachment(gate->attachment, index, x, x) &&
            !append_texture(gate->texture, index, x, x) &&
            !append_vertex(gate->vertex, index, x, x))
            return 0;
    } else if (entry->kind != NIL_ARC || !count_arc(gate, entry, x)) {
        return 0;
    }
    ++gate->inline_calls;
    return 1;
}

// A checked, contiguous vDSP subset. Work on two private snapshots so
// inputs may overlap the destination. The only write checks the complete
// span and commits it in one transfer. All misses leave guest RAM intact.
typedef union {
    uint64_t words[2048];
    float v[4096];
    uint32_t bits[4096];
} VectorCopy;

static int vector_copy(void *uc, Transfer access, uint64_t address,
                       VectorCopy *data, uint32_t n, int write)
{
    if (!address || (address & 3u) || address > UINT64_MAX - (4ull * n - 1))
        return 0;
    return access(uc, address, data->words, (write ? 0x40000u : 0x30000u) + 4*n, write);
}

static int vector_import(void *uc, Gate *gate, Entry *entry, uint64_t *x, Transfer access)
{
    enum { ADD = 1, MAXIMUM = 2, SCALE = 3 };
    int op = entry->reg;
    if (op < ADD || op > SCALE || x[1] != 1 ||
        (op == ADD && (x[3] != 1 || x[5] != 1)) || (op == SCALE && x[4] != 1) ||
        gate->pending || !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit) || descriptor_active(gate))
        return 0;
    uint64_t count = x[op == ADD ? 6 : op == MAXIMUM ? 3 : 5];
    if (!count || count > 4096)
        return 0;
    uint32_t n = (uint32_t)count;
    VectorCopy a, b;
    if (!vector_copy(uc, access, x[0], &a, n, 0) ||
        (op != MAXIMUM && !vector_copy(uc, access, x[2], &b, op == ADD ? n : 1, 0)))
        return 0;
    // Preserve NaN payloads and the original reduction's signed-zero
    // behavior by routing those cases to the ordinary service.
    // Attention masks contain -infinity. Both infinities are ordered,
    // but adding opposite signs would create a NaN. Keep SCALE finite.
    for (uint32_t i = 0; i < n; ++i) {
        uint32_t left = a.bits[i] & 0x7fffffffu;
        if (left > 0x7f800000u || (op == SCALE && left == 0x7f800000u))
            return 0;
        if (op == ADD && ((b.bits[i] & 0x7fffffffu) > 0x7f800000u ||
            (left == 0x7f800000u && (a.bits[i] ^ b.bits[i]) == 0x80000000u)))
            return 0;
    }
    if (op == SCALE && (b.bits[0] & 0x7fffffffu) >= 0x7f800000u)
        return 0;
    unsigned saved = _mm_getcsr();
    _mm_setcsr(0x1f80);
    if (op == ADD) {
        for (uint32_t i = 0; i < n; ++i)
            a.v[i] = b.v[i] + a.v[i];
    } else if (op == SCALE) {
        float factor = b.v[0];
        for (uint32_t i = 0; i < n; ++i)
            a.v[i] *= factor;
    } else {
        float best = a.v[0];
        for (uint32_t i = 1; i < n; ++i)
            if (a.v[i] > best)
                best = a.v[i];
        a.v[0] = best;
        n = 1;
    }
    _mm_setcsr(saved);
    if (op == MAXIMUM && !(a.bits[0] & 0x7fffffffu))
        return 0;
    if (!vector_copy(uc, access, x[op == ADD ? 4 : op == MAXIMUM ? 2 : 3], &a, n, 1))
        return 0;
    x[0] = 0;
    ++gate->vector_calls;
    ++entry->calls;
    return 1;
}

// Darwin ARM64 variadic arguments occupy consecutive eight-byte stack
// slots. This path accepts only bounded ASCII and decimal/hex integers.
// No guest format is passed to the host CRT. A miss has no side effects.
typedef union {
    uint64_t words[16];
    unsigned char bytes[128];
} ShortText;

static int short_text(void *uc, Transfer access, uint64_t address, ShortText *text)
{
    if (!address || !access(uc, address, text->words, 0x50080u, 0))
        return 0;
    for (unsigned i = 0; i < sizeof(text->bytes); ++i) {
        if (!text->bytes[i])
            return 1;
        if (text->bytes[i] > 127)
            return 0;
    }
    return 0;
}

static int short_format(void *uc, Gate *gate, Entry *entry, uint64_t *x, Transfer access)
{
    // Compute records contain checked tokens, scalar values and snapshots
    // of all guest bytes (including grids). No queued record reads back
    // through a guest pointer on flush. A checked write to ordinary RAM
    // therefore commutes with encoding these records. Keep render runs,
    // deferred descriptors and pending user callbacks as ordering fences.
    if (gate->pending || !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit && gate->bindings->render) ||
        descriptor_active(gate))
        return 0;
    ShortText fmt, output, text;
    if (!short_text(uc, access, x[2], &fmt))
        return 0;
    unsigned n = 0, args = 0;
    const unsigned char *f = fmt.bytes;
    const unsigned cap = sizeof(output.bytes) - 1;
    while (*f) {
        if (n == cap)
            return 0;
        if (*f != '%') {
            output.bytes[n++] = *f++;
            continue;
        }
        if (*++f == '%') {
            output.bytes[n++] = *f++;
            continue;
        }
        int wide = *f == 'l' || *f == 'z' || *f == 't' || *f == 'j';
        if (wide) {
            unsigned length = *f++;
            if (length == 'l' && *f == 'l')
                ++f;
        }
        unsigned c = *f++;
        if (!c || (c != 's' && c != 'i' && c != 'u' && c != 'd' && c != 'x' && c != 'X'))
            return 0;
        uint64_t value, sp = x[31];
        if (args >= 16 || !sp || sp > UINT64_MAX - (args*8 + 7) ||
            !access(uc, sp + args*8, &value, 1, 0))
            return 0;
        ++args;
        if (c == 's') {
            if (wide)
                return 0;
            if (value) {
                if (!short_text(uc, access, value, &text))
                    return 0;
            } else {
                memcpy(text.bytes, "(null)", 7);
            }
            size_t len = strlen((const char *)text.bytes);
            if (len > cap - n)
                return 0;
            memcpy(output.bytes + n, text.bytes, len);
            n += (unsigned)len;
        } else {
            int sign = c == 'd' || c == 'i';
            if (!wide)
                value = sign ? (uint64_t)(int64_t)(int32_t)value : (uint32_t)value;
            if (sign && (value >> 63)) {
                output.bytes[n++] = '-';
                value = 0 - value;
            }
            unsigned char rev[20];
            unsigned len = 0;
            if (c == 'x' || c == 'X') {
                const char *digits = c == 'x' ? "0123456789abcdef" : "0123456789ABCDEF";
                do {
                    rev[len++] = digits[value & 15];
                    value >>= 4;
                } while (value);
            } else {
                do {
                    rev[len++] = '0' + value % 10;
                    value /= 10;
                } while (value);
            }
            if (len > cap - n)
                return 0;
            while (len)
                output.bytes[n++] = rev[--len];
        }
    }
    if (x[1]) {
        unsigned written = x[1] > n ? n : (unsigned)x[1] - 1;
        output.bytes[written] = 0;
        if (!x[0] || !access(uc, x[0], output.words, 0x20000u + written + 1, 1))
            return 0;
    }
    x[0] = n;
    ++entry->calls;
    return 1;
}

// Snapshot the pattern even if the output aliases its source. Publish a
// single checked write, including a non-aligned or partial final repeat.
// A failed transfer must leave both the destination and x0 untouched.
static int fill_pattern16(void *uc, Gate *gate, Entry *entry, uint64_t *x, Transfer access)
{
    uint64_t data[16];
    if (x[2] > sizeof(data) || gate->pending || !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit) || descriptor_active(gate))
        return 0;
    unsigned n = (unsigned)x[2];
    if (n) {
        if (!x[0] || !x[1] || x[1] > UINT64_MAX - 15 || x[0] > UINT64_MAX - (n - 1))
            return 0;
        // Modern engines allow a fixed 16-byte literal in readable text.
        // Older ones still support aligned data or checked byte reads.
        unsigned tag = entry->reg ? 0x60000u : (x[1] & 3) ? 0x10000u : 0x30000u;
        if (!access(uc, x[1], data, tag + 16, 0))
            return 0;
        for (unsigned i = 16; i < n; i += 16)
            memcpy((uint8_t *)data + i, data, 16);
        if (!access(uc, x[0], data, 0x20000u + n, 1))
            return 0;
    }
    x[0] = 0;
    ++entry->calls;
    return 1;
}

// Short copies already use a translated guest loop. The large-range
// trap can reuse the allocator's checked move after validating BOTH
// complete mappings. A zero source is a fill request, never a null read.
static int bulk_memory(void *uc, Gate *gate, Entry *entry, uint64_t *x, Transfer access)
{
    uint64_t n = entry->reg == 2 ? x[1] : x[2];
    uint64_t src = entry->reg == 0 ? x[1] : 0;
    if (n <= 4096 || n > (1u << 20) || !x[0] || (!entry->reg && !src) ||
        (entry->reg == 1 && (x[1] & 255)) || x[0] > UINT64_MAX - n ||
        src > UINT64_MAX - n || gate->pending || !gate->draws || gate->draws->limit ||
        (gate->bindings && gate->bindings->limit) || descriptor_active(gate) ||
        (gate->host && gate->host->used) || (gate->pools && gate->pools->count))
        return 0;
    uint64_t move[2] = { src, n };
    if (!access(uc, x[0], move, UINT32_MAX - 1, 1))
        return 0;
    ++entry->calls;
    return 1; // Darwin returns the original destination in x0.
}

// Blocks with __block captures use a forwarding cell, possibly still on
// the stack. The parked scheduler owns all metadata and all final releases.
// Atomic decrements cannot take a live count below one. A racing final
// disposer stops before the SVC and runs on its own context after join.
static int worker_dispose(void *uc, Gate *gate, Entry *entry, uint64_t *x, Transfer access)
{
    if (!gate->byrefs || gate->pending || gate->byrefs[0] > 128)
        return 0;
    unsigned kind = (uint8_t)x[1];
    if (kind == 8) {
        uint64_t cell;
        if (!x[0] || (x[0] & 7) || x[0] > UINT64_MAX - 16 ||
            !access(uc, x[0] + 8, &cell, 1, 0))
            return 0;
        unsigned i;
        for (i = 0; i < gate->byrefs[0]; ++i)
            if (gate->byrefs[1+2*i] == cell)
                break;
        if (i == gate->byrefs[0])
            return 0;
        volatile LONG64 *count = (volatile LONG64 *)(gate->byrefs + 2 + 2*i);
        LONG64 n = InterlockedCompareExchange64(count, 0, 0);
        for (;;) {
            if (n <= 1)
                return 0;
            LONG64 seen = InterlockedCompareExchange64(count, n - 1, n);
            if (seen == n)
                break;
            n = seen;
        }
    } else if (kind != 131 && kind != 135) {
        return 0;
    }
    ++entry->calls;
    x[0] = 0;
    return 1;
}

// One fresh command descriptor per private lane, published at join. The
// constructor is the only write to guest memory. Cross-lane sends, ARC,
// second allocations and unknown selectors return to the parent as usual.
static int command_descriptor(void *uc, Gate *gate, uint64_t *x, Transfer access)
{
    PoolRun *r = worker_order(gate);
    if (!r || !r->command_class || !x[0] || !x[1] || r->used >= POOL_ORDER ||
        gate->pending || gate->draws->limit)
        return 0;
    unsigned op = 0;
    while (op < 4 && r->command_ops[op] != x[1])
        ++op;
    if (!op) {
        if (x[0] != r->command_class || r->descriptor || r->limit < 16)
            return 0;
        uint64_t old = (uint64_t)InterlockedCompareExchange64(r->cursor, 0, 0);
        uint64_t addr = (old + 15) & ~UINT64_C(15);
        if (addr < old || addr > r->end || 16 > r->end - addr)
            return 0;
        // Do not touch the ISA until this lane has exclusive ownership.
        // A failed checked write exposes no object. Only reclaim the
        // reservation if no other lane has advanced the cursor.
        uint64_t word = r->command_class;
        if ((uint64_t)InterlockedCompareExchange64(r->cursor, (LONG64)(addr+16), (LONG64)old) != old)
            return 0;
        if (!access(uc, addr, &word, 1, 1)) {
            InterlockedCompareExchange64(r->cursor, (LONG64)old, (LONG64)(addr+16));
            return 0;
        }
        r->descriptor = x[0] = addr;
    } else if (op == 4 || x[0] != r->descriptor)
        return 0;
    else if (op == 1) {
        if (r->initialized)
            return 0;
        r->initialized = 1;
        r->retained = 1;
    } else {
        if (!r->initialized || (op == 3 && x[2] > UINT32_MAX))
            return 0;
        if (op == 2)
            r->retained = x[2] & 1;
        else
            r->errors = x[2];
        x[0] = 0;
    }
    r->order[r->used++] = (uint16_t)(LOG_DESCRIPTOR | op);
    ++r->sends;
    return 1;
}

// A second, optional predicate may use checked copies only. The engine
// retains control of the address space and all ordinary memory hooks.
__declspec(dllexport) int try_data(void *opaque, uint32_t index, uint64_t *x, void *uc, Transfer access)
{
    Gate *gate = opaque;
    if (!gate->enabled || index >= gate->count || !gate->ownership || !access ||
        (gate->arc_return && *gate->arc_return))
        return 0;
    Entry *entry = gate->entries + index;
    if (entry->kind == WALL_TIME || entry->kind == TIME_SPEC) {
        const int timeval = entry->kind == WALL_TIME;
        uint64_t ptr = x[timeval ? 0 : 1], ns;
        if (!ptr || !clock_value(gate, entry, x[0], &ns))
            return 0;
        uint64_t words[2] = { ns / 1000000000, ns % 1000000000 };
        if (timeval)
            words[1] /= 1000; // signed 32-bit microseconds and four zero padding bytes
        if (!access(uc, ptr, words, 0x20000u + 16, 1))
            return 0;
        x[0] = 0;
        ++entry->calls;
        return 1;
    }
    if (entry->kind == WORKER_OBJC && entry->reg == 1)
        return worker_render(uc, gate, index, x, access) || command_descriptor(uc, gate, x, access);
    if (entry->kind == WORKER_UNFAIR)
        return worker_unfair(uc, gate, entry, x, access);
    if (entry->kind == WORKER_DISPOSE)
        return worker_dispose(uc, gate, entry, x, access);
    if (entry->kind == BULK_MEMORY)
        return bulk_memory(uc, gate, entry, x, access);
    if (entry->kind == PATTERN16)
        return fill_pattern16(uc, gate, entry, x, access);
    if (entry->kind == SHORT_FORMAT)
        return short_format(uc, gate, entry, x, access);
    if (entry->kind == VECTOR)
        return vector_import(uc, gate, entry, x, access);
    if (entry->kind == RESIZE || entry->kind == ZEROED)
        return arena_move(gate, entry, x, uc, access);
    if (entry->kind == UNFAIR)
        return simple_lock(gate, entry, x, uc, access);
    if (entry->kind == FREAD) {
        // Only the host can arm this window. Its bytes belong to a live
        // read-only stream. The guest supplies a stream token and a guest
        // destination, never a host pointer. Do not consume on a miss.
        if (!gate->file_token || x[3] != gate->file_token || !gate->file_data ||
            !x[1] || x[1] > 128 || !x[2] || x[2] > 128 ||
            gate->file_used > gate->file_size || gate->pending ||
            !gate->draws || gate->draws->limit ||
            (gate->bindings && gate->bindings->limit) || descriptor_active(gate))
            return 0;
        uint32_t bytes = (uint32_t)(x[1] * x[2]);
        if (bytes > 128 || bytes > gate->file_size - gate->file_used)
            return 0;
        uint64_t copy[16];
        memcpy(copy, gate->file_data + gate->file_used, bytes);
        if (!access(uc, x[0], copy, 0x20000u + bytes, 1))
            return 0;
        gate->file_used += bytes;
        gate->file_bytes += bytes;
        ++gate->file_calls;
        ++entry->calls;
        x[0] = x[2];
        return 1;
    }
    if (entry->kind == TSD) {
        // Only public live pthread keys. Use the engine's checked guest word
        // access so direct TPIDRRO_EL0 readers and destructors see the same data.
        uint64_t key = x[0];
        if (!gate->tsd || !gate->tsd_keys || key < 256 || key >= 768 ||
            !gate->tsd_keys[key - 256] || gate->tsd > UINT64_MAX - key * 8 - 7 ||
            gate->pending || !gate->draws || gate->draws->limit ||
            (gate->bindings && gate->bindings->limit) || descriptor_active(gate))
            return 0;
        int write = entry->reg;
        uint64_t value = write ? x[1] : 0;
        if (!access(uc, gate->tsd + key * 8, &value, 1, write))
            return 0;
        x[0] = write ? 0 : value;
        ++gate->tsd_calls;
        ++entry->calls;
        return 1;
    }
    if (entry->kind == TLV) {
        if (!gate->tlv || !x[0] || x[0] > UINT64_MAX - 23 ||
            gate->draws->limit || descriptor_active(gate))
            return 0;
        // The checked slow path established the thread's block and bounds.
        // Never trust a changed offset, even inside a previously seen descriptor.
        // Seven word bits distinguish descriptors separated by 64 slots.
        uint64_t *slot = gate->tlv + 3 * ((x[0] >> 3) & 127), offset;
        if (slot[0] != x[0] || !access(uc, x[0] + 16, &offset, 1, 0) || slot[1] != offset)
            return 0;
        x[0] = slot[2];
        ++gate->inline_tlv;
        ++entry->calls;
        return 1;
    }
    if (entry->kind == STORE && store_strong(uc, gate, x[0], x[1], access))
        ++gate->inline_stores;
    else if (entry->kind != SERVICE || !parent_binding(uc, gate, index, x, access))
        return 0;
    x[0] = 0;
    return 1;
}

static int service_import(void *uc, Gate *gate, uint32_t index)
{
    int ids[8];
    void *values[8];
    for (int i = 0; i < 8; ++i) {
        ids[i] = gate->x0 + i;
        values[i] = &gate->args[i];
    }
    if (gate->batch(uc, ids, values, 8))
        return 0;
    if (nil_message(gate, gate->entries + index, gate->args[0]))
        return 1;
    uint64_t output = 0;
    if ((!gate->pools || gate->pools->render || (!gate->pools->count && !gate->pools->used)) &&
        (append_draw(gate->draws, index, gate->args) || parent_binding(uc, gate, index, gate->args, NULL) ||
         append_attachment(gate->attachment, index, gate->args, &output) ||
         append_texture(gate->texture, index, gate->args, &output) ||
         append_vertex(gate->vertex, index, gate->args, &output))) {
        if (gate->write(uc, gate->x0, &output))
            gate->fallback(uc, UINT32_MAX);
        return 1;
    }
    // Python owns all object lifetimes and may redirect to a guest method,
    // set a pending ARC return or run a deallocator. Never replay this call.
    gate->write_result = 0;
    gate->service(uc, index);
    if (gate->write_result && gate->write(uc, gate->x0, &gate->result))
        gate->fallback(uc, UINT32_MAX);
    return 1;
}

// Only the two scalar Hasher exports accept this ABI. A count belongs to
// the single UInt64 argument. Neither operation receives a buffer pointer.
static int swift_hash(void *uc, Gate *gate, Entry *entry)
{
    int ids[3] = { gate->x0, gate->x0 + 1, gate->x0 + 2 };
    uint64_t args[3];
    void *values[3] = { &args[0], &args[1], &args[2] };
    int n = entry->reg;
    if ((n != 2 && n != 3) || gate->batch(uc, ids, values, n))
        return 0;
    uint64_t result;
    if (n == 3) {
        if (args[2] > 8)
            return 0;
        result = ((uint64_t (*)(uint64_t, uint64_t, uint64_t))entry->function)
            (args[0], args[1], args[2]);
    } else {
        result = ((uint64_t (*)(uint64_t, uint64_t))entry->function)(args[0], args[1]);
    }
    if (gate->write(uc, gate->x0, &result))
        gate->fallback(uc, UINT32_MAX);
    return 1;
}

// The optional engine dispatches only a registered ARM64 import. Read and
// commit the lanes using memcpy so S0/S1 preserve the upper 96 bits and
// D0/D1 preserve the upper 64 bits, just like Unicorn register transfers.
static double fp_input(const uint64_t *lane, int single)
{
    if (single) {
        float value;
        memcpy(&value, lane, sizeof(value));
        return value;
    }
    double value;
    memcpy(&value, lane, sizeof(value));
    return value;
}

static void fp_output(uint64_t *lane, int single, double value)
{
    if (single) {
        float result = (float)value;
        memcpy(lane, &result, sizeof(result));
    } else {
        memcpy(lane, &value, sizeof(value));
    }
}

__declspec(dllexport) int try_fp(void *opaque, uint32_t index, uint64_t x0, uint64_t *v0, uint64_t *v1)
{
    Gate *gate = opaque;
    if (!gate->enabled || index >= gate->count || (gate->arc_return && *gate->arc_return))
        return 0;
    Entry *entry = gate->entries + index;
    const unsigned kind = entry->kind;
    if (!(kind & (MATH | LDEXP | SINCOS)) || !entry->function ||
        (gate->pending && (kind & (LDEXP | SINCOS))))
        return 0;
    // Do not reorder a mixed-ABI import past pending Objective-C operations.
    if ((gate->draws && gate->draws->limit) || (gate->bindings && gate->bindings->limit) ||
        descriptor_active(gate))
        return 0;

    unsigned saved = _mm_getcsr();
    if ((saved & 0xffc0u) != 0x1f80u)
        return 0;
    const int single = kind & SINGLE;
    int ok = 0;
    double a = fp_input(v0, single), value, other = 0;
    if (!isfinite(a))
        goto done;
    if (kind & LDEXP) {
        // Darwin's int argument occupies w0. Ignore the high half of x0.
        int exponent = (int32_t)(uint32_t)x0;
        if (exponent < -2048 || exponent > 2048)
            goto done;
        value = ((double (*)(double, int))entry->function)(a, exponent);
    } else if (kind & BINARY) {
        double b = fp_input(v1, single);
        if (!isfinite(b))
            goto done;
        value = ((double (*)(double, double))entry->function)(a, b);
    } else {
        value = ((double (*)(double))entry->function)(a);
        if (kind & SINCOS) {
            if (!gate->cosine)
                goto done;
            other = gate->cosine(a);
        }
    }
    if (!isfinite(value) || !isfinite(other) ||
        (single && (fabs(value) > FLT_MAX || fabs(other) > FLT_MAX)))
        goto done;
    fp_output(v0, single, value);
    if (kind & SINCOS)
        fp_output(v1, single, other);
    ++entry->calls;
    ++gate->inline_math;
    ok = 1;
done:
    _mm_setcsr(saved);
    return ok;
}

static int scalar(void *uc, Gate *gate, Entry *entry)
{
    double arg[2] = {0};
    const int single = entry->kind & SINGLE;
    const int binary = entry->kind & BINARY;
    unsigned saved = _mm_getcsr();
    if ((saved & 0xffc0u) != 0x1f80u)
        return 0;
    int ok = 0;
    for (int i = 0; i <= !!binary; ++i) {
        if (single) {
            float lane;
            if (gate->read(uc, entry->reg + i, &lane))
                goto done;
            arg[i] = lane;
        } else if (gate->read(uc, entry->reg + i, arg + i)) {
            goto done;
        }
        if (!isfinite(arg[i]))
            goto done;
    }
    // The Python bridge also evaluates the operation at double precision.
    // Preserve its handling of domain errors, infinities and float overflow.
    double value = binary ? ((double (*)(double, double))entry->function)(arg[0], arg[1])
                          : ((double (*)(double))entry->function)(arg[0]);
    if (!isfinite(value))
        goto done;
    if (single) {
        if (fabs(value) > FLT_MAX)
            goto done;
        float lane = (float)value;
        ok = !gate->write(uc, entry->reg, &lane);
    } else {
        ok = !gate->write(uc, entry->reg, &value);
    }
done:
    _mm_setcsr(saved);
    return ok;
}

__declspec(dllexport) void import_trap(void *uc, uint32_t number, Gate *gate)
{
    // A miss leaves the translated import path. The scheduler uses this
    // sequence only on the owning CPU, never as shared synchronization.
    ++gate->interrupts;
    uint64_t pc, arg;
    if (number == 2 && gate->enabled && !gate->read(uc, gate->pc, &pc)) {
        // The exception PC is the RET following the 4-byte SVC.
        uint64_t offset = pc - gate->gate - 4;
        uint64_t index = offset >> 3;
        if (!(offset & 7) && index < gate->count) {
            Entry *entry = gate->entries + index;
            if ((gate->arc_return && *gate->arc_return) || entry->kind == ARC_OFFER) {
                if (!gate->read(uc, gate->x0, &arg) && arc_return(gate, entry, arg))
                    return;
                if (gate->arc_return && *gate->arc_return) {
                    gate->fallback(uc, number);
                    return;
                }
            }
            if (entry->kind == STORE) {
                uint64_t token, zero = 0;
                if (!gate->read(uc, gate->x0, &arg) && !gate->read(uc, gate->x0 + 1, &token) &&
                    store_strong(uc, gate, arg, token, NULL)) {
                    if (gate->write(uc, gate->x0, &zero))
                        gate->fallback(uc, UINT32_MAX);
                    return;
                }
            }
            if (entry->kind == NIL_ARC && !gate->read(uc, gate->x0, &arg)) {
                uint64_t value = arg;
                if (count_arc(gate, entry, &value)) {
                    if (value != arg && gate->write(uc, gate->x0, &value))
                        gate->fallback(uc, UINT32_MAX);
                    return;
                }
            }
            if ((entry->kind == SERVICE || entry->kind == NIL_ARC || entry->kind == ARC_OFFER) &&
                service_import(uc, gate, (uint32_t)index))
                return;
            if (entry->kind == HASH && swift_hash(uc, gate, entry)) {
                ++entry->calls;
                return;
            }
            if ((entry->kind & MATH) && scalar(uc, gate, entry)) {
                ++entry->calls;
                return;
            }
            if (entry->kind == UNARY && !gate->read(uc, gate->x0, &arg)) {
                if (arena_import(gate, entry, &arg)) {
                    if (gate->write(uc, gate->x0, &arg))
                        gate->fallback(uc, UINT32_MAX);
                    return;
                }
                // The original handler owns every miss and failure.
                gate->unary(uc, (uint32_t)index, arg);
                if (gate->enabled && gate->write(uc, gate->x0, &gate->result))
                    gate->fallback(uc, UINT32_MAX);
                ++entry->calls;
                return;
            }
        }
    }
    gate->fallback(uc, number);
}
