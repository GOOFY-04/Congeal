// SPDX-License-Identifier: MIT
// Best-fit metadata for the launcher's private 16-byte guest malloc arena.
// All addresses below are integers. This code never maps or accesses guest
// memory. Only Python may grow the mapping, borrow a buffer or manage zones.
#ifndef CONGEAL_ARENA_H
#define CONGEAL_ARENA_H

#include <stdlib.h>
#include <stdint.h>

enum { CHUNK_SHIFT = 16, CHUNK_UNITS = 1u << CHUNK_SHIFT, MAX_CHUNKS = 3072 };
#define FREE_TAG UINT32_C(0x80000000)

// Index free spans by (length, address). Keep AVL depth logarithmic even
// for millions of same-size allocations released in address order.
typedef struct Span {
    struct Span *left, *right;
    uint32_t start, units, height;
} Span;

// Synchronous services publish a small set of protected allocation bases.
// Borrowing an unrelated range must not disable every free in the arena.
enum { BORROW_LIMIT = 32 };
typedef struct {
    uint64_t base, top, end, limit, reused, live, direct, inlined, can_free;
    uint64_t borrow_count, borrowed[BORROW_LIMIT];
    uint32_t *chunks[MAX_CHUNKS];
    Span *root, *spare;
    uint32_t cached;
} Arena;

static int can_release(const Arena *a, uint64_t ptr)
{
    if (!a->can_free || a->borrow_count > BORROW_LIMIT)
        return 0;
    for (uint64_t i = 0; i < a->borrow_count; ++i)
        if (a->borrowed[i] == ptr)
            return 0;
    return 1;
}

static int height(Span *s) { return s ? (int)s->height : 0; }

static void update_height(Span *s)
{
    int l = height(s->left), r = height(s->right);
    s->height = 1 + (l > r ? l : r);
}

static Span *rotate_right(Span *s)
{
    Span *p = s->left;
    s->left = p->right;
    p->right = s;
    update_height(s);
    update_height(p);
    return p;
}

static Span *rotate_left(Span *s)
{
    Span *p = s->right;
    s->right = p->left;
    p->left = s;
    update_height(s);
    update_height(p);
    return p;
}

static Span *balance(Span *s)
{
    update_height(s);
    int d = height(s->left) - height(s->right);
    if (d > 1) {
        if (height(s->left->right) > height(s->left->left))
            s->left = rotate_left(s->left);
        return rotate_right(s);
    }
    if (d < -1) {
        if (height(s->right->left) > height(s->right->right))
            s->right = rotate_right(s->right);
        return rotate_left(s);
    }
    return s;
}

static int before(uint32_t units, uint32_t start, const Span *p)
{
    return units < p->units || (units == p->units && start < p->start);
}

static Span *insert_span(Span *s, Span *node)
{
    if (!s)
        return node;
    if (before(node->units, node->start, s))
        s->left = insert_span(s->left, node);
    else
        s->right = insert_span(s->right, node);
    return balance(s);
}

static Span *detach_first(Span *s, Span **first)
{
    if (!s->left) {
        *first = s;
        return s->right;
    }
    s->left = detach_first(s->left, first);
    return balance(s);
}

static Span *remove_span(Span *s, uint32_t units, uint32_t start, Span **removed)
{
    if (s->units == units && s->start == start) {
        *removed = s;
        if (!s->right)
            return s->left;
        Span *p;
        Span *right = detach_first(s->right, &p);
        p->left = s->left;
        p->right = right;
        return balance(p);
    }
    if (before(units, start, s))
        s->left = remove_span(s->left, units, start, removed);
    else
        s->right = remove_span(s->right, units, start, removed);
    return balance(s);
}

static Span *best_span(Span *s, uint32_t units)
{
    Span *best = NULL;
    while (s) {
        if (s->units < units)
            s = s->right;
        else {
            best = s;
            s = s->left;
        }
    }
    return best;
}

static Span *acquire_span(Arena *a)
{
    if (!a->spare)
        return malloc(sizeof(Span));
    Span *p = a->spare;
    a->spare = p->right;
    --a->cached;
    return p;
}

static void recycle(Arena *a, Span *p)
{
    if (a->cached == 512) {
        free(p);
        return;
    }
    p->right = a->spare;
    a->spare = p;
    ++a->cached;
}

// A live block stores its exact request at its first unit. A free span
// stores its tagged length at both ends. All interior entries are zero.
static uint32_t *tag(Arena *a, uint32_t i)
{
    uint32_t *chunk = a->chunks[i >> CHUNK_SHIFT];
    return chunk ? chunk + (i & (CHUNK_UNITS - 1)) : NULL;
}

static uint32_t read_tag(Arena *a, uint32_t i)
{
    if (i >= MAX_CHUNKS * CHUNK_UNITS)
        return 0;
    uint32_t *p = tag(a, i);
    return p ? *p : 0;
}

static int prepare(Arena *a, uint32_t i)
{
    uint32_t **chunk = a->chunks + (i >> CHUNK_SHIFT);
    if (!*chunk)
        *chunk = calloc(CHUNK_UNITS, sizeof(uint32_t));
    return *chunk != NULL;
}

static Span *take_span(Arena *a, uint32_t start, uint32_t units)
{
    Span *node;
    a->root = remove_span(a->root, units, start, &node);
    *tag(a, start) = 0;
    *tag(a, start + units - 1) = 0;
    return node;
}

static void put_span(Arena *a, Span *node, uint32_t start, uint32_t units)
{
    *node = (Span){ NULL, NULL, start, units, 1 };
    *tag(a, start) = FREE_TAG | units;
    *tag(a, start + units - 1) = FREE_TAG | units;
    a->root = insert_span(a->root, node);
}

__declspec(dllexport) Arena *arena_new(uint64_t base, uint64_t top, uint64_t end, uint64_t limit)
{
    if (!base || (base & 65535) || top < base || top > end || end > UINT64_MAX - (UINT64_C(1) << 30) ||
        end - base > (uint64_t)MAX_CHUNKS * CHUNK_UNITS * 16 ||
        !limit || limit > (UINT64_C(512) << 20))
        return NULL;
    Arena *a = calloc(1, sizeof(*a));
    if (a) {
        a->base = base;
        a->top = top;
        a->end = end;
        a->limit = limit;
    }
    return a;
}

static void discard_spans(Span *s)
{
    if (!s)
        return;
    discard_spans(s->left);
    discard_spans(s->right);
    free(s);
}

__declspec(dllexport) void arena_delete(Arena *a)
{
    if (!a)
        return;
    for (unsigned i = 0; i < MAX_CHUNKS; ++i)
        free(a->chunks[i]);
    discard_spans(a->root);
    while (a->spare)
        free(acquire_span(a));
    free(a);
}

__declspec(dllexport) uint32_t arena_size(Arena *a, uint64_t p)
{
    if (p < a->base || p >= a->top || (p & 15))
        return 0;
    uint32_t n = read_tag(a, (uint32_t)((p - a->base) >> 4));
    return (n & FREE_TAG) ? 0 : n;
}

// Return zero with no allocation side effects on a miss. Only the synchronous
// Python path can extend the mapping. A nonzero need is the exclusive end.
__declspec(dllexport) uint64_t arena_alloc(Arena *a, uint64_t n, uint32_t alignment, uint64_t *need)
{
    if (n > a->limit || alignment < 16 || alignment > 65536 || (alignment & (alignment - 1)))
        return 0;
    if (!n)
        n = 1;
    uint32_t units = ((uint32_t)n + 15) >> 4;
    uint32_t mask = (alignment >> 4) - 1;
    Span *fit = best_span(a->root, units);
    if (fit && (fit->start & mask))
        fit = best_span(a->root, units + mask);
    uint32_t i;
    if (fit) {
        uint32_t start = fit->start, length = fit->units;
        uint32_t padding = (0u - start) & mask;
        uint32_t rest = length - padding - units;
        i = start + padding;
        // Allocate every required metadata page and node before mutation.
        if (!prepare(a, i) || (padding && !prepare(a, i - 1)) ||
            (rest && !prepare(a, i + units)))
            return 0;
        Span *extra = padding && rest ? acquire_span(a) : NULL;
        if (padding && rest && !extra)
            return 0;
        Span *old = take_span(a, start, length);
        if (padding)
            put_span(a, old, start, padding);
        if (rest)
            put_span(a, padding ? extra : old, i + units, rest);
        if (!padding && !rest)
            recycle(a, old);
        a->reused += n;
    } else {
        uint64_t p = (a->top + alignment - 1) & ~(uint64_t)(alignment - 1);
        uint64_t end = p + (uint64_t)units * 16;
        if (end > a->end) {
            if (need)
                *need = end;
            return 0;
        }
        i = (uint32_t)((p - a->base) >> 4);
        if (!prepare(a, i))
            return 0;
        a->top = end;
    }
    *tag(a, i) = (uint32_t)n;
    ++a->live;
    return a->base + (uint64_t)i * 16;
}

__declspec(dllexport) int arena_free(Arena *a, uint64_t p)
{
    if (!p)
        return 1;
    uint32_t n = arena_size(a, p);
    if (!n)
        return 0;
    uint32_t units = (n + 15) >> 4, i = (uint32_t)((p - a->base) >> 4);
    uint32_t left = i ? read_tag(a, i - 1) : 0;
    uint32_t right = read_tag(a, i + units);
    if (!prepare(a, i + units - 1))
        return -1;
    Span *node = NULL;
    left = (left & FREE_TAG) ? left & ~FREE_TAG : 0;
    right = (right & FREE_TAG) ? right & ~FREE_TAG : 0;
    if (left) {
        node = take_span(a, i - left, left);
    }
    if (right) {
        Span *next = take_span(a, i + units, right);
        if (node)
            recycle(a, next);
        else
            node = next;
    }
    if (!node && !(node = acquire_span(a)))
        return -1;
    *tag(a, i) = 0;
    --a->live;
    put_span(a, node, i - left, units + left + right);
    return 1;
}

// Inspection helpers for heap diagnostics and differential tests.
__declspec(dllexport) uint64_t arena_next(Arena *a, uint64_t start)
{
    if (start < a->base || start >= a->top)
        return 0;
    uint32_t i = (uint32_t)((start - a->base) >> 4);
    uint32_t stop = (uint32_t)((a->top - a->base + 15) >> 4);
    while (i < stop) {
        if (!tag(a, i)) {
            i = (i | (CHUNK_UNITS - 1)) + 1;
            continue;
        }
        uint32_t value = read_tag(a, i);
        if (value && !(value & FREE_TAG))
            return a->base + (uint64_t)i * 16;
        ++i;
    }
    return 0;
}

__declspec(dllexport) uint64_t arena_span(Arena *a, uint64_t bytes, uint64_t address, uint64_t *length)
{
    Span *best = NULL;
    for (Span *s = a->root; s;) {
        uint64_t size = (uint64_t)s->units * 16;
        uint64_t p = a->base + (uint64_t)s->start * 16;
        if (size < bytes || (size == bytes && p <= address))
            s = s->right;
        else {
            best = s;
            s = s->left;
        }
    }
    if (!best)
        return 0;
    *length = (uint64_t)best->units * 16;
    return a->base + (uint64_t)best->start * 16;
}

#endif
