// SPDX-License-Identifier: MIT
// Optional fast path for the launcher's synchronous ARM64 import traps.
// This code only handles scalar registers. Guest addresses are never
// dereferenced. The table and every function pointer come from the host.
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <string.h>
#include <xmmintrin.h>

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
} DrawRun;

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
} Gate;

_Static_assert(sizeof(DrawRun) == 16464, "draw run ABI mismatch");
_Static_assert(sizeof(Gate) == 176 && sizeof(Entry) == 24, "native import ABI mismatch");

enum { SINGLE = 1, BINARY = 2, MATH = 4, UNARY = 8, SERVICE = 16, HASH = 32, NIL_ARC = 64 };

static int append_draw(DrawRun *run, uint32_t index, const uint64_t *args)
{
    if (!run || index != run->index || run->used >= run->limit || run->used >= MAX_DRAWS)
        return 0;
    const unsigned n = run->offset_reg;
    if ((n != 4 && n != 7) || memcmp(run->prefix, args, n * sizeof(uint64_t)))
        return 0;
    uint64_t offset = args[n];
    if ((offset & 3) || offset > run->last)
        return 0;
    run->offsets[run->used++] = offset;
    return 1;
}

// Invoked only by a cooperating AArch64 translator at a registered SVC.
// On a miss leave all registers and bridge state untouched. Never invoke
// Python, stop the VM, or touch guest memory inside a translated block.
__declspec(dllexport) int try_import(void *opaque, uint32_t index, uint64_t *x)
{
    Gate *gate = opaque;
    if (!gate->enabled || index >= gate->count || !gate->draws)
        return 0;
    Entry *entry = gate->entries + index;
    if (entry->kind == NIL_ARC && !gate->draws->limit && !x[0]) {
        ++entry->calls;
    } else if (entry->kind == SERVICE && append_draw(gate->draws, index, x)) {
        x[0] = 0;
    } else {
        return 0;
    }
    ++gate->inline_calls;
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
    if (append_draw(gate->draws, index, gate->args)) {
        uint64_t zero = 0;
        if (gate->write(uc, gate->x0, &zero))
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
    uint64_t pc, arg;
    if (number == 2 && gate->enabled && !gate->read(uc, gate->pc, &pc)) {
        // The exception PC is the RET following the 4-byte SVC.
        uint64_t offset = pc - gate->gate - 4;
        uint64_t index = offset >> 3;
        if (!(offset & 7) && index < gate->count) {
            Entry *entry = gate->entries + index;
            // objc_retain(nil) returns nil and objc_release(nil) leaves the
            // bridge's zero result in x0. No address is read or written.
            // Keep non-nil ownership and the draw flush on the checked path.
            if (entry->kind == NIL_ARC && gate->draws && !gate->draws->limit &&
                !gate->read(uc, gate->x0, &arg) && !arg) {
                ++entry->calls;
                return;
            }
            if ((entry->kind == SERVICE || entry->kind == NIL_ARC) &&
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
                // The original Python allocator still owns every lifetime,
                // guest mapping, budget and failure. Never replay a callback.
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
