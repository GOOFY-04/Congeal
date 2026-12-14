"""Bounded large guest allocations and overlapping transfers on a real Unicorn map."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runtime import Darwin, HEAP, u
from image import require
from libsystem import LibSystem


def rejected(fn, message):
    try:
        fn()
    except ValueError as exc:
        require(message in str(exc), str(exc))
    else:
        raise AssertionError('out-of-budget request succeeded')


def test():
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


if __name__ == '__main__':
    test()
