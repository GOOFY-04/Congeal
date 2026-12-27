"""Verify the host-only malloc pool against the guest's checked Python allocator."""
from collections import Counter, deque
import gc
import random
import struct
import time
from types import SimpleNamespace
import unittest

from guest_scheduler import CODE, LR, RETURN, X0, Threads
from guest_exec import GuestProcess
from runner import host_counters
from runtime import Darwin, GATE, HEAP, u


def fixture(native, *, size=64 << 20, limit=128 << 20, alloc_limit=64 << 20, before=False):
    vm = Darwin.__new__(Darwin)
    vm.extension = system = GuestProcess('/', {}, run_child=None, pid=1, ppid=0, timed_slices=True)
    system.vm = vm
    system.native_imports = native
    system.thread_start_ns = time.thread_time_ns()
    vm.frameworks = True
    vm.events, vm.recent = Counter(), deque(maxlen=18)
    vm.objects, vm.sizes, vm.pools = {}, {}, []
    vm.callbacks = SimpleNamespace(deallocators=[], continuations=[], metal_stack=[])
    vm.exit_status = vm.window = vm.audio = vm.foundation = None
    vm.heap_size, vm.heap_limit, vm.allocation_limit = size, limit, alloc_limit
    vm.top = HEAP
    vm.uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    vm.uc.mem_map(GATE, 65536, 5)
    vm.uc.mem_map(HEAP, size, 3)
    vm.uc.mem_map(CODE, 4096, 5)
    vm.uc.mem_write(RETURN, struct.pack('<I', 0xD503201F))
    vm._argument_batch()
    vm.stubs = vm._import_stubs(tuple(system.unary_imports))
    system.threads = Threads(vm, 0)
    if before:
        system._malloc(16)
    vm._hook_imports()
    return vm


def call(vm, name, n):
    vm.uc.reg_write_batch([(X0, n), (LR, RETURN)])
    vm.extension.threads.run(vm.stubs['_'+name], RETURN, 2_000_000)
    return vm.uc.reg_read(X0)


def pairs(vm, n):
    # mov x0,#24 / blr x22 / blr x25 / subs x23,x23,#1 / b.ne loop / ret x24
    vm.uc.mem_write(CODE, struct.pack('<6I', 0xD2800300, 0xD63F02C0, 0xD63F0320,
                                      0xF10006F7, 0x54FFFF81, 0xD65F0300))
    vm.uc.reg_write_batch([(X0+22, vm.stubs['__Znwm']), (X0+23, n), (X0+24, RETURN),
                           (X0+25, vm.stubs['__ZdlPv'])])
    t = time.perf_counter()
    vm.extension.threads.run(CODE, RETURN, 20_000_000)
    return time.perf_counter() - t


class ArenaTests(unittest.TestCase):
    def tearDown(self):
        gc.collect()

    def test_import_loop_and_pending_return(self):
        for native in (False, True):
            vm = fixture(native)
            system = vm.extension
            n = 32768
            pairs(vm, n)
            self.assertEqual(vm.events, Counter(_Znwm=n, _ZdlPv=n))
            self.assertEqual(system.reused_bytes, (n-1)*24)
            self.assertEqual(system.free_by_size, [(32, HEAP)])
            self.assertEqual(vm.top, HEAP+32)
            self.assertFalse(system.live)
            self.assertEqual(host_counters(vm)['allocatorImports'], 2*n)
            if native:
                state = system.arena.state
                self.assertEqual(state.direct, n*2)
                self.assertEqual(state.inlined, n*2 if vm.native_gate.inline else 0)
            system.threads.current.pending_return = 1
            self.assertEqual(call(vm, 'malloc', 30), HEAP)
            self.assertFalse(system.threads.current.pending_return)
            if native:
                self.assertEqual(state.direct, n*2)
            self.assertEqual(vm.sizes[HEAP], 30)
            self.assertEqual(system.live[HEAP], 32)
            self.assertEqual(call(vm, 'free', HEAP), 0)

    def test_mixed_lifetimes_and_host_allocations(self):
        a, b = fixture(True), fixture(False)
        rng = random.Random(3101)
        records = []
        for step in range(16000):
            if step % 137 == 0:
                self.assertEqual(a.alloc(11), b.alloc(11))
            if records and rng.randrange(100) < 46:
                i = rng.randrange(len(records))
                p = records[i]
                records[i] = records[-1]
                records.pop()
                for vm in (a, b):
                    self.assertEqual(vm.extension._free(p), 0)
            else:
                align = rng.choice((16, 16, 16, 32, 64, 256, 4096, 16384, 65536))
                n = rng.randrange(0, 5010)
                p, q = [vm.extension._malloc(n, alignment=align) for vm in (a, b)]
                self.assertEqual(p, q, (step, n, align))
                self.assertEqual(p % align, 0)
                records.append(p)
            if step % 1000 == 999:
                self.assertEqual(a.top, b.top)
                self.assertEqual(a.extension.reused_bytes, b.extension.reused_bytes)
                self.assertEqual(a.extension.free_by_size, b.extension.free_by_size)
                self.assertEqual(dict(a.sizes), b.sizes)
                self.assertEqual(dict(a.extension.live), b.extension.live)
        for p in records:
            for vm in (a, b):
                vm.extension._free(p)
        self.assertEqual(a.extension.free_by_size, b.extension.free_by_size)
        self.assertFalse(a.extension.live)

    def test_growth_large_regions_bounds_and_zeroing(self):
        vm = fixture(True, alloc_limit=96 << 20)
        s = vm.extension
        p = call(vm, '_Znam', (65 << 20)+17)
        self.assertEqual((p, vm.heap_size, s.arena.state.direct), (HEAP, 128 << 20, 0))
        vm.uc.mem_write(p, b'x'*100)
        self.assertEqual(call(vm, '_ZdaPv', p), 0)
        self.assertEqual(s._malloc(51, zero=True), p)
        self.assertEqual(bytes(vm.uc.mem_read(p, 52)), bytes(51)+b'x')
        vm.alloc(128)
        self.assertEqual(vm.top, s.arena.state.top)
        old = vm.top
        with self.assertRaisesRegex(ValueError, 'heap exhausted'):
            call(vm, 'malloc', 90 << 20)
        self.assertEqual(vm.top, old)
        s.large_limit = 0
        s.fail = lambda errno, result: result
        self.assertEqual(call(vm, 'malloc', 1 << 42), 0)
        with self.assertRaisesRegex(MemoryError, 'operator new'):
            call(vm, '_Znwm', 1 << 42)
        self.assertEqual(vm.top, old)
        self.assertEqual(s.live[p], 64)
        self.assertEqual(vm.sizes[p], 51)
        self.assertEqual(len(s.live), 1)

    def test_null_bad_addresses_borrowing_and_zones(self):
        vm = fixture(True)
        s = vm.extension
        self.assertEqual(call(vm, 'free', 0), 0)
        p = call(vm, 'malloc', 0)
        self.assertEqual((vm.sizes[p], s.live[p]), (1, 16))
        q = call(vm, '_Znwm', (1 << 20) + 17)
        for bad in (q+1, q+16, q+(1 << 20)+16, HEAP-16, (1 << 64)-16):
            with self.assertRaisesRegex(ValueError, 'invalid guest free'):
                call(vm, 'free', bad)
        s.borrowed[p] = 1
        with self.assertRaisesRegex(ValueError, 'borrowed by Metal'):
            call(vm, '_ZdlPv', p)
        self.assertIn(p, s.live)
        del s.borrowed[p]
        s.zone_allocations[p] = 19
        call(vm, 'free', p)
        self.assertNotIn(p, s.zone_allocations)
        self.assertNotIn(p, s.live)
        call(vm, 'free', q)
        self.assertEqual(s.free_by_size, [((1 << 20) + 48, HEAP)])
        with self.assertRaisesRegex(ValueError, 'invalid guest free'):
            call(vm, 'free', q)

    def test_existing_pool_keeps_python_allocator(self):
        vm = fixture(True, before=True)
        self.assertIsNone(vm.native_gate.arena)
        self.assertEqual(call(vm, 'free', HEAP), 0)
        self.assertEqual(call(vm, 'malloc', 16), HEAP)


if __name__ == '__main__':
    unittest.main()
