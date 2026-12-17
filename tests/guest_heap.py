"""Bounded large guest allocations and overlapping transfers on a real Unicorn map."""
from bisect import bisect_left, insort
from pathlib import Path
from types import SimpleNamespace
import random
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runtime import Darwin, HEAP, u  # noqa: E402
from image import require  # noqa: E402
from libsystem import FreeSpans, LibSystem  # noqa: E402
from dispatch_data import DispatchData, LIMIT  # noqa: E402


def rejected(fn, message):
    try:
        fn()
    except ValueError as exc:
        require(message in str(exc), str(exc))
    else:
        raise AssertionError('out-of-budget request succeeded')


def fragmented():
    # Compare to the original flat best-fit order across splits and merges.
    rng = random.Random(448)
    spans, reference = FreeSpans(), []
    keys = [(16 * rng.randint(1, 48), HEAP + 1024 * i) for i in range(16_384)]
    rng.shuffle(keys)
    for key in keys:
        spans.add(key)
        insort(reference, key)
    require(len(spans.blocks) > 16, 'index did not split')
    rng.shuffle(keys)
    for n, key in enumerate(keys):
        size = rng.randint(1, 800)
        i = bisect_left(reference, (size, 0))
        expected = reference[i] if i < len(reference) else None
        require(spans.find(size) == expected, 'fragmented best fit')
        spans.remove(key)
        reference.pop(bisect_left(reference, key))
        if n % 127 == 0:
            require([block[-1] for block in spans.blocks] == spans.ends, 'bad block bounds')
            require(all(len(block) <= spans.LIMIT for block in spans.blocks), 'oversized block')
            require([x for block in spans.blocks for x in block] == reference, 'fragmented ordering')
    require(not spans.blocks and not spans.ends and spans.find(1) is None, 'empty span index')
    print('PASS 16,384 fragmented spans, best fit, address ties, splits and merges')


def allocation_order():
    """Compare allocator choices to the full sorted list of free intervals."""
    class Arena:
        allocation_limit = 1 << 20
        top = HEAP

        def __init__(self):
            self.sizes = {}

        def alloc(self, size, alignment=16):
            point = (self.top + alignment - 1) & -alignment
            self.top = point + size
            return point

    rng = random.Random(821)
    for order in ('ascending', 'descending', 'random'):
        system = LibSystem()
        system.vm = Arena()
        allocated = [system._malloc(16) for _ in range(2048)]
        if order == 'random':
            rng.shuffle(allocated)
        elif order == 'descending':
            allocated.reverse()
        for p in allocated:
            system._free(p)
        require(system.free_by_size == [(32768, HEAP)], 'sequential span growth')
        active = []
        for _ in range(5000):
            if active and rng.randrange(100) < 48:
                index = rng.randrange(len(active))
                p = active.pop(index)
                if rng.randrange(8) == 0:
                    system.borrowed[p] = 1
                    rejected(lambda: system._free(p), 'borrowed')
                    require(p in system.live and p in system.vm.sizes, 'borrowed allocation lost')
                    del system.borrowed[p]
                system._free(p)
            else:
                request = rng.randint(1, 320)
                n = (request + 15) & -16
                fits = ((size, p) for p, size in system.by_start.items() if size >= n)
                expected = min(fits, default=(0, system.vm.top))[1]
                p = system._malloc(request)
                require(p == expected, 'best fit or address tie changed')
                active.append(p)
            if rng.randrange(64) == 0:
                require(system.free_by_size == sorted((size, p) for p, size in system.by_start.items()),
                        'size index differs from address index')
                require(system.by_end == {p+size: size for p, size in system.by_start.items()},
                        'end index differs from address index')
                require(sum(system.by_start.values()) + sum(system.live.values()) == system.vm.top - HEAP,
                        'arena accounting')
        for p in active:
            system._free(p)
        require(system.free_by_size == [(system.vm.top - HEAP, HEAP)], 'release all remaining spans')
    print('PASS adjacent frees in both directions and 15,000 mixed allocation operations')


def aligned_takes():
    # Exercise ties and both searches as the index repeatedly splits and
    # coalesces. A failed aligned search must leave every interval intact.
    rng = random.Random(208)
    index, ordered = FreeSpans(), []
    for i in range(12000):
        key = (16 * rng.randint(1, 256), HEAP + 8192*i + 16*rng.randrange(32))
        index.add(key)
        insort(ordered, key)
    for i in range(24000):
        size = 16 * rng.randint(1, 280)
        alignment = 16 << rng.randrange(10)
        j = bisect_left(ordered, (size, 0))
        if j < len(ordered) and ordered[j][1] % alignment:
            j = bisect_left(ordered, (size + alignment - 16, 0))
        expected = ordered.pop(j) if j < len(ordered) else None
        require(index.take(size, alignment) == expected, 'aligned selection changed')
        if i % 257 == 0:
            require([block[-1] for block in index.blocks] == index.ends, 'wrong aligned block bounds')
            require([x for block in index.blocks for x in block] == ordered, 'wrong aligned span order')
    while ordered:
        require(index.take(16) == ordered.pop(0), 'failed to drain index')
    require(index.take(16) is None and not index.ends, 'empty index after aligned requests')
    rejected(lambda: index.remove((16, HEAP)), 'index mismatch')
    print('PASS 24,000 aligned best-fit requests and failed lookup preservation')


def dispatch_regions(vm, syslib):
    vm.extension = syslib
    vm.classes, vm.objects, vm.swift, vm.metal_labels = {}, {}, {}, {}
    vm.pipeline = vm.objc = None
    vm.abi = SimpleNamespace(immortal=set(), ref=lambda p, delta: p)
    vm.image = SimpleNamespace(binds={1: '__dispatch_data_destructor_free', 2: '__dispatch_data_empty'})
    def put(p, fmt, value):
        import struct
        vm.uc.mem_write(p, struct.pack('<'+fmt, value))
    syslib.put = put
    data = syslib.dispatch_data = DispatchData(syslib)
    stubs = {}
    data.bind(stubs)
    def call(name, a, b=0, c=0, d=0):
        return data.call('dispatch_data_'+name, a, b, c, d)
    def take(address, size):
        return call('create', address, size, 0, data.free_token)
    p = syslib._malloc(16)
    vm.uc.mem_write(p, bytes(range(16)))
    rejected(lambda: take(p+1, 1), 'allocation transfer')
    rejected(lambda: take(p, 17), 'allocation transfer')
    rejected(lambda: call('create', p, LIMIT+1), 'size limit')
    rejected(lambda: call('create', 0, 4), 'missing')
    try:
        call('create', p, 16, 0, data.free_token+1)
    except NotImplementedError:
        pass
    else:
        raise AssertionError('unsupported destructor accepted')
    require(p in syslib.live and not syslib.borrowed and not data.live, 'failed creation consumed input')
    owner = take(p, 16)
    rejected(lambda: take(p, 16), 'allocation transfer')
    rejected(lambda: syslib._free(p), 'borrowed')
    rejected(lambda: syslib.call('realloc', p, 27, 0, 0, 0, 0, 0, 0), 'borrowed')
    require(list(syslib.live) == [p], 'failed realloc leaked a buffer')
    require(call('create_subrange', owner, 16, 1) == stubs['__dispatch_data_empty'], 'range after end')
    region = owner
    for _ in range(8):
        q = call('create_subrange', region, 1, 15)
        vm.ref(region, -1)
        region = q
    q = call('create_subrange', region, 1, (1 << 64)-1)
    vm.ref(region, -1)
    require(data.region(q).root == owner and data.bytes(q) == bytes(range(9, 16)), 'invalid nested slice')
    addr = vm.alloc(8)
    mapped = call('create_map', q, addr)
    vm.ref(q, -1)
    require(int.from_bytes(vm.uc.mem_read(addr, 8), 'little') == p+9 and data.live == 16, 'unstable map')
    empty = call('create', 0, 0)
    other = call('create_concat', mapped, empty)
    vm.ref(mapped, -1)
    vm.ref(other, -1)
    require(not syslib.borrowed and not syslib.live and data.live == 0, 'leaked Dispatch data')
    q = syslib._malloc(16)
    require(take(q, 0) == empty and not syslib.live, 'empty ownership transfer')
    print('PASS Dispatch data ownership, ranges, maps, rejected transfers and release')


def test():
    allocation_order()
    aligned_takes()
    fragmented()
    # Avoid an app fixture. Use the same allocator, service and mapping as the guest.
    vm = Darwin.__new__(Darwin)
    vm.uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    vm.frameworks = False
    vm.heap_size = 64 << 20
    vm.heap_limit = 192 << 20
    vm.allocation_limit = 128 << 20
    vm.uc.mem_map(HEAP, vm.heap_size, 3)
    vm.top = HEAP
    vm.sizes = {}
    n = (64 << 20) + 105
    base = vm.service('malloc', n, 0, 0, 0)
    require(vm.heap_size == 128 << 20 and base == HEAP, 'unexpected mapping')
    require(vm.service('memset', base, 0xa5, n, 0) == base, 'memset result')
    require(vm.uc.mem_read(base + n - 1, 1) == b'\xa5', 'fill missed the partial chunk')
    vm.copy_memory(base, 0, n, True)
    require(vm.uc.mem_read(base + n - 1, 1) == b'\0', 'zero missed the partial chunk')
    length, shift = (2 << 20) + 307, 127
    start = base + (63 << 20)
    vm.alloc(2 << 20)
    data = (bytes(range(251)) * (length // 251 + 1))[:length]
    vm.uc.mem_write(start, data)
    require(vm.service('memmove', start + shift, start, length, 0) == start + shift, 'memmove result')
    require(vm.uc.mem_read(start + shift, length) == data, 'backward memmove')
    vm.service('memmove', start, start + shift, length, 0)
    require(vm.uc.mem_read(start, length) == data, 'forward memmove')
    scratch = vm._copy_scratch
    require(len(scratch) == 1 << 20, 'unbounded copy scratch')
    tail = HEAP + vm.heap_size
    for size in (4097, 65536, (1<<20)-1, 1<<20, (1<<20)+1):
        dst = tail - size
        vm.service('memset', dst, 0x1ef, size, 0)
        require(vm.uc.mem_read(dst, size) == bytes([0xef])*size, 'wrong fill')
        vm.service('memcpy', dst, start, size, 0)
        require(vm.uc.mem_read(dst, size) == data[:size], 'mapped copy length')
    require(vm._copy_scratch is scratch, 'scratch not reused')
    for dst, src, expected in [(start, tail, u.UC_ERR_READ_UNMAPPED), (tail, start, u.UC_ERR_WRITE_UNMAPPED)]:
        try:
            vm.copy_memory(dst, src, 4097)
        except u.UcError as exc:
            require(exc.errno == expected, 'wrong unmapped-copy error')
        else:
            raise AssertionError('unmapped copy succeeded')
    require(vm.uc.mem_read(start, length) == data, 'failed read wrote stale scratch')
    vm.copy_memory(0, 0, 0)
    top = vm.top
    rejected(lambda: vm.alloc(vm.allocation_limit + 1), 'invalid allocation')
    rejected(lambda: vm.alloc(vm.allocation_limit), 'heap exhausted')
    rejected(lambda: vm.alloc(1, 3), 'invalid allocation')
    rejected(lambda: vm.copy_memory(base, base, vm.allocation_limit + 1), 'copy length')
    require(vm.top == top and vm.heap_size == 128 << 20, 'failed allocation changed the arena')
    print('PASS large allocation, chunked fill, overlapping transfers, alignment and capacity limits')

    syslib = LibSystem()
    syslib.vm = vm

    def call(name, a, b=0):
        return syslib.call(name, a, b, 0, 0, 0, 0, 0, 0)

    left = call('malloc', 25)
    mid = call('_Znam', 32)
    right = call('_Znwm', 17)
    top = vm.top
    vm.copy_memory(left, 0xa5, 96, True)
    call('free', left)
    call('_ZdlPv', right)
    call('_ZdaPv', mid)
    require(syslib.free_by_size == [(96, left)], 'coalescing failed')
    p = call('calloc', 3, 16)
    require(p == left and vm.uc.mem_read(p, 48) == bytes(48), 'dirty calloc')
    vm.uc.mem_write(p, b'preserve me')
    rejected(lambda: call('realloc', p, vm.allocation_limit + 1), 'invalid guest allocation')
    q = call('realloc', p, 17)
    require(q == p + 48 and vm.uc.mem_read(q, 11) == b'preserve me', 'realloc copy')
    require(vm.sizes[q] == 17 and vm.top == top and p not in vm.sizes, 'realloc accounting')
    call('free', q)
    call('free', 0)
    rejected(lambda: call('free', q), 'invalid guest free')
    rejected(lambda: call('free', base), 'invalid guest free')
    require(syslib.free_by_size == [(96, left)] and not syslib.live, 'pool leak')
    print('PASS best fit, split, merge, calloc, realloc, double free and arena separation')
    dispatch_regions(vm, syslib)


if __name__ == '__main__':
    test()
