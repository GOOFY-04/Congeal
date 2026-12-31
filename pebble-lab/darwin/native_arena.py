"""Shared metadata for the opt-in ARM64 import bridge's malloc arena."""
import ctypes as ct
from collections.abc import MutableMapping
import weakref

from image import require

P, Q, U = ct.c_void_p, ct.c_uint64, ct.c_uint32


BORROW_LIMIT = 32


class State(ct.Structure):
    # The remainder of the allocation is private to guest_arena.h.
    _fields_ = [(k, Q) for k in ('base', 'top', 'end', 'limit', 'reused', 'live',
                                 'direct', 'inlined', 'can_free', 'borrow_count')]
    _fields_ += [('borrowed', Q * BORROW_LIMIT)]


class Sizes(MutableMapping):
    """Merge normal malloc sizes with private framework or large allocations."""

    def __init__(self, arena, other, rounded=False):
        self.arena, self.other, self.rounded = arena, other, rounded

    def __getitem__(self, p):
        if p in self.other:
            return self.other[p]
        if isinstance(p, int) and 0 <= p < 1 << 64:
            n = self.arena.size(p)
            if n:
                return (n + 15) & -16 if self.rounded else n
        raise KeyError(p)

    def __setitem__(self, p, n):
        self.other[p] = n

    def __delitem__(self, p):
        del self.other[p]

    def __len__(self):
        return len(self.other) + self.arena.state.live

    def __iter__(self):
        yield from self.other
        yield from self.arena.addresses()


class Arena:
    def __init__(self, vm, dll, base):
        # No native metadata is ever stored in the guest address space.
        self.lib = dll
        for name, result, args in (
                ('new', P, [Q, Q, Q, Q]), ('delete', None, [P]),
                ('size', U, [P, Q]), ('alloc', Q, [P, Q, U, ct.POINTER(Q)]),
                ('free', ct.c_int, [P, Q]), ('next', Q, [P, Q]),
                ('span', Q, [P, Q, Q, ct.POINTER(Q)])):
            fn = getattr(dll, 'arena_' + name)
            fn.restype, fn.argtypes = result, args
        self.ptr = dll.arena_new(base, vm.top, base + vm.heap_size, vm.allocation_limit)
        if not self.ptr:
            raise MemoryError('guest allocator metadata unavailable')
        self._release = weakref.finalize(self, dll.arena_delete, self.ptr)
        self.state = State.from_address(self.ptr)
        self.protected = ()

    def protect(self, system):
        # Metal and Dispatch borrow either an entire live allocation by
        # base address or a subrange of a separate mmap. Mirror the exact
        # key check of GuestProcess._free. Replace on changed keys even
        # when the total number of outstanding loans is unchanged.
        borrowed = system.borrowed
        if not borrowed and not self.protected and not system.zone_allocations and self.state.can_free:
            return
        if system.zone_allocations or len(borrowed) > BORROW_LIMIT:
            self.state.can_free = 0
            return
        bases = tuple(borrowed)
        if self.protected != bases:
            self.state.can_free = 0
            self.state.borrowed[:len(bases)] = bases
            self.state.borrow_count = len(bases)
            self.protected = bases
        self.state.can_free = 1

    def size(self, p):
        return self.lib.arena_size(self.ptr, p)

    def allocate(self, vm, n, zero, alignment):
        require(0 < alignment <= 65536 and not alignment & (alignment - 1), 'invalid allocation alignment')
        alignment = max(16, alignment)
        n = max(1, n)
        require(n <= self.state.limit, 'invalid guest allocation size')
        need = Q()
        reused = self.state.reused
        p = self.lib.arena_alloc(self.ptr, n, alignment, ct.byref(need))
        if not p and need.value:
            vm._grow_heap(need.value)
            p = self.lib.arena_alloc(self.ptr, n, alignment, None)
        if not p:
            raise MemoryError('guest allocator metadata exhausted')
        if zero and self.state.reused != reused:
            vm.copy_memory(p, 0, n, True)
        return p

    def free(self, p):
        require(0 <= p < 1 << 64, 'invalid guest free')
        rc = self.lib.arena_free(self.ptr, p)
        if rc < 0:
            raise MemoryError('guest allocator metadata exhausted')
        require(rc == 1, 'invalid guest free')

    def addresses(self):
        p = self.state.base
        while p := self.lib.arena_next(self.ptr, p):
            yield p
            p += 16

    def spans(self):
        size, p = Q(), 0
        while p := self.lib.arena_span(self.ptr, size.value, p, ct.byref(size)):
            yield size.value, p


def install(vm, dll):
    from guest_exec import GuestProcess
    from runtime import Darwin, HEAP
    system = vm.extension
    # A guest with custom hooks, a pre-existing malloc pool, or different
    # allocation semantics keeps every call on the original checked path.
    if (type(vm) is not Darwin or type(system) is not GuestProcess
            or not system.timed_slices or system.live or system.spans.ends
            or system.reused_bytes or vm.allocation_limit % 16
            or vm.alloc != Darwin.alloc.__get__(vm)):
        return None
    arena = Arena(vm, dll, HEAP)
    vm.sizes = Sizes(arena, vm.sizes)
    system.live = Sizes(arena, system.live, rounded=True)
    vm._arena = system.arena = arena
    return arena
