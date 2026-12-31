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


def fixture(native, *, size=64 << 20, limit=128 << 20, alloc_limit=64 << 20, before=False, pools=False, memory=False, blocks=False):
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
    extra = ('objc_msgSend', 'objc_autoreleasePoolPush', 'objc_autoreleasePoolPop') if pools else ()
    if pools:
        extra += ('mach_absolute_time',)
    if blocks:
        from blocks_abi import Blocks
        vm.callbacks = Blocks(vm)
        extra += ('_Block_object_dispose',)
    if memory:
        extra += ('memcpy', 'memmove', 'memset', 'bzero')
    vm.stubs = vm._import_stubs((*system.unary_imports, 'calloc', 'realloc', *extra))
    system.threads = Threads(vm, 0)
    if before:
        system._malloc(16)
    vm._hook_imports()
    return vm


def call(vm, name, n, size=0):
    vm.uc.reg_write_batch([(X0, n), (X0+1, size), (LR, RETURN)])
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


def pool_fixture(native=True):
    from objc_registry import ObjCRegistry
    vm = fixture(native, pools=True)
    vm.selectors, vm.classes, vm.metal_labels, vm.swift = {}, {}, {}, {}
    vm.transitions, vm.unresolved = [], {}
    vm.last_selectors = deque(maxlen=24)
    vm.pipeline = vm.encoder = vm.metal_abi = None
    vm.kit = SimpleNamespace(message=lambda *_: NotImplemented)
    vm.cg = SimpleNamespace(functions=set())
    vm.callbacks.functions = set()
    vm.abi = SimpleNamespace(functions=set(), immortal=set())
    vm.objc = ObjCRegistry(vm)
    vm.objc.registered = True
    for name in ('alloc', 'init', 'release', 'retain', 'autorelease'):
        vm.objc._selector_names[vm.objc.sel(name)] = name
    vm.pool_class = vm.objc.cls('NSAutoreleasePool')
    return vm


def pools(vm, count, *, steps=3, pushes=0, offset=0):
    # Keep the class and stable selectors in x19..22. x0 flows from
    # alloc to init to release, or directly from a push to its pop.
    regs = (vm.pool_class, vm.selectors['alloc'], vm.selectors['init'], vm.selectors['release'],
            count, RETURN, vm.stubs['_objc_msgSend'], vm.stubs['_objc_autoreleasePoolPush'],
            vm.stubs['_objc_autoreleasePoolPop'])
    vm.uc.reg_write_batch([(X0+19+i, x) for i, x in enumerate(regs)])
    words = [0xAA1303E0, 0xAA1403E1, 0xD63F0320, 0xAA1503E1, 0xD63F0320,
             0xAA1603E1, 0xD63F0320][:2*steps+1] if steps else []
    words += [0xD63F0340, 0xD63F0360][:pushes]
    words.append(0xF10006F7)
    words.extend((0x54000001 | ((-len(words) & 0x7FFFF) << 5), 0xD65F0300))
    vm.uc.mem_write(CODE+offset, struct.pack('<%dI' % len(words), *words))
    vm.extension.threads.run(CODE+offset, RETURN, 5_000_000)
    return vm.uc.reg_read(X0)


class ArenaTests(unittest.TestCase):
    def tearDown(self):
        gc.collect()

    def test_bulk_import_preserves_overlap_limits_and_zero_fill(self):
        vm = fixture(True, memory=True)
        vm.cg = SimpleNamespace(functions=set())
        vm.callbacks.functions = set()
        vm.abi = SimpleNamespace(functions=set())
        src = HEAP+16384
        n = 8441
        data = bytes(i%251 for i in range(n+64))
        vm.uc.mem_write(src, data)
        vm.uc.mem_write(CODE, struct.pack('<II', 0xd63f0260, 0xd65f0300))

        def run(name, dst, value, size):
            vm.uc.reg_write_batch([(X0, dst), (X0+1, value), (X0+2, size),
                                   (X0+19, vm.stubs['_'+name]), (X0+24, RETURN)])
            vm.extension.threads.run(CODE, RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), dst)
            self.assertEqual(vm.events[name], 1)

        run('memmove', src+7, src, n)
        self.assertEqual(vm.uc.mem_read(src, n+8), data[:7] + data[:n] + data[n+7:n+8])
        run('memcpy', src, src+7, n)
        self.assertEqual(vm.uc.mem_read(src, n), data[:n])
        run('bzero', src, n, 0)
        self.assertEqual(vm.uc.mem_read(src, n+1), bytes(n) + data[n-7:n-6])
        self.assertEqual(vm.native_gate.bulk_calls, 3)
        run('memset', src, 0x1ab, n)
        self.assertEqual(vm.uc.mem_read(src, n), bytes([0xab])*n)
        self.assertEqual(vm.native_gate.bulk_calls, 3)
        self.assertEqual(vm.native_gate.math_calls, 0)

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

    def test_native_arena_excludes_outstanding_borrows_by_exact_token(self):
        from native_arena import BORROW_LIMIT
        vm = fixture(True)
        s = vm.extension
        state = s.arena.state
        bases = [call(vm, 'malloc', 79) for _ in range(BORROW_LIMIT+2)]
        a, b = bases[:2]
        for i, p in enumerate(bases):
            vm.uc.mem_write(p, bytes([i])*79)
        s.borrowed[a] = 79
        before = state.direct
        self.assertEqual(call(vm, 'free', b), 0)
        self.assertEqual(state.direct, before+1)
        self.assertEqual(call(vm, 'malloc', 79), b)
        # Swap one loan for another without changing the number of entries.
        del s.borrowed[a]
        s.borrowed[b] = 79
        for name in ('free', '_ZdaPv', 'realloc'):
            with self.assertRaisesRegex(ValueError, 'borrowed'):
                call(vm, name, b, 13)
            self.assertEqual(vm.uc.mem_read(b, 79), bytes([1])*79)
            self.assertEqual(vm.sizes[b], 79)
        self.assertEqual(call(vm, 'free', a), 0)
        self.assertEqual(call(vm, 'malloc', 79), a)
        s.borrowed.update(dict.fromkeys(bases[2:-1], 79))
        self.assertEqual(len(s.borrowed), BORROW_LIMIT)
        before = state.direct
        self.assertEqual(call(vm, '_ZdlPv', a), 0)
        self.assertEqual(state.direct, before+1)
        self.assertEqual(call(vm, 'malloc', 79), a)
        with self.assertRaisesRegex(ValueError, 'borrowed'):
            call(vm, 'free', bases[-2])
        s.borrowed[bases[-1]] = 79
        before = state.direct
        self.assertEqual(call(vm, 'free', a), 0)
        self.assertEqual(state.direct, before)
        with self.assertRaisesRegex(ValueError, 'borrowed'):
            call(vm, 'free', bases[-1])
        del s.borrowed[bases[-1]]
        before = state.direct
        self.assertEqual(call(vm, 'free', bases[-1]), 0)
        self.assertEqual(state.direct, before+1)
        s.borrowed.clear()
        for p in bases[1:-1]:
            call(vm, 'free', p)
        self.assertEqual(state.borrow_count, 0)
        self.assertFalse(s.live)
        self.assertEqual(s.free_by_size, [(len(bases)*80, HEAP)])

    def test_compute_batch_allows_metadata_only_allocations(self):
        vm = fixture(True)
        g = vm.native_gate
        # Simulate a pending batch. The heap service is allowed to touch
        # allocator metadata, never these command snapshots or borrowed RAM.
        s = vm.extension
        p = call(vm, 'malloc', 96)
        s.borrowed[p] = 96
        g.bindings.limit = 32
        g.bindings.payload[0] = 0x11223344
        before = s.arena.state.direct
        pairs(vm, 32)
        self.assertEqual(s.arena.state.direct, before+64)
        self.assertEqual(g.bindings.payload[0], 0x11223344)
        g.bindings.render = 1
        pairs(vm, 32)
        self.assertEqual(s.arena.state.direct, before+64)
        self.assertEqual(g.bindings.payload[0], 0x11223344)
        g.bindings.limit = g.bindings.render = 0
        self.assertEqual(s.live[p], 96)
        self.assertEqual(s.borrowed, {p: 96})

    def test_realloc_calloc_exact_bytes_and_placement(self):
        reference, fast = fixture(False), fixture(True)
        rng = random.Random(11042)
        live = {}
        for step in range(350):
            ptr = rng.choice(list(live)) if live and rng.randrange(3) else 0
            n = rng.choice([0, 1, 15, 17, 1021, 2051, rng.randrange(6000)])
            name = 'realloc' if ptr or step % 2 else 'calloc'
            args = (ptr, n) if name == 'realloc' else (1, n)
            expected, actual = [call(vm, name, *args) for vm in (reference, fast)]
            self.assertEqual(expected, actual)
            if ptr:
                data = live.pop(ptr)[:n]
                self.assertEqual(fast.uc.mem_read(actual, len(data)), data)
            if name == 'calloc':
                self.assertEqual(fast.uc.mem_read(actual, max(1, n)), bytes(max(1, n)))
            self.assertEqual(fast.sizes[actual], max(1, n))
            self.assertEqual(fast.top, reference.top)
            self.assertEqual(fast.extension.reused_bytes, reference.extension.reused_bytes)
            self.assertEqual(fast.extension.free_by_size, reference.extension.free_by_size)
            data = live[actual] = rng.randbytes(max(1, n))
            for vm in reference, fast:
                vm.uc.mem_write(actual, data)
            if step % 7 == 0:
                p = rng.choice(list(live))
                del live[p]
                for vm in reference, fast:
                    call(vm, 'free', p)
        self.assertEqual(fast.events, reference.events)
        self.assertEqual(fast.uc.mem_read(HEAP, fast.top-HEAP), reference.uc.mem_read(HEAP, fast.top-HEAP))
        counts = host_counters(fast)
        self.assertEqual(counts['nativeMathCalls'], 0)
        for kind in ('Calloc', 'Realloc'):
            inline = counts['inline'+kind+'Calls']
            self.assertLessEqual(inline, fast.events[kind.lower()])
            if fast.native_gate.inline_data:
                self.assertGreater(inline, 0)

    def test_resize_misses_are_atomic(self):
        vm = fixture(True)
        system = vm.extension
        p = call(vm, 'malloc', 513)
        vm.uc.mem_write(p, b'x' * 513)
        top = vm.top
        system.borrowed[p] = 1
        with self.assertRaisesRegex(ValueError, 'realloc while borrowed'):
            call(vm, 'realloc', p, 23)
        del system.borrowed[p]
        with self.assertRaisesRegex(ValueError, 'invalid guest realloc'):
            call(vm, 'realloc', p + 16, 32)
        system.large_limit = 0
        system.fail = lambda errno, result: result
        self.assertEqual(call(vm, 'calloc', 1 << 63, 2), 0)
        self.assertEqual(call(vm, 'realloc', p, 1 << 40), 0)
        self.assertEqual(vm.top, top)
        self.assertEqual(vm.sizes[p], 513)
        self.assertEqual(vm.uc.mem_read(p, 513), b'x' * 513)
        hook = vm.uc.hook_add(u.UC_HOOK_MEM_READ, lambda *args: None)
        q = call(vm, 'realloc', p, 123)
        self.assertEqual(vm.uc.mem_read(q, 123), b'x' * 123)
        self.assertEqual(q, top)
        self.assertNotIn(p, system.live)
        self.assertEqual(call(vm, 'calloc', 7, 3), p)
        self.assertEqual(vm.uc.mem_read(p, 22), bytes(21) + b'x')
        vm.uc.hook_del(hook)
        self.assertEqual(host_counters(vm)['inlineCallocCalls'], 0)
        self.assertEqual(host_counters(vm)['inlineReallocCalls'], 0)

    def test_pool_runs_preserve_addresses_events_and_history(self):
        refs = []
        for native in (False, True):
            vm = pool_fixture(native)
            first = (vm.top + 15) & -16
            count = 1026
            self.assertEqual(pools(vm, count, pushes=2), 0)
            self.assertEqual(vm.top, first + count*64 - 8)
            self.assertFalse(vm.pools)
            self.assertFalse(any(ob[0] == 'NSAutoreleasePool' for ob in vm.objects.values()))
            self.assertEqual(vm.events['objc_msgSend'], 3*count)
            self.assertEqual(vm.events['objc_autoreleasePoolPush'], count)
            self.assertEqual(vm.events['objc_autoreleasePoolPop'], count)
            refs.append((dict(vm.sizes), vm.events, vm.last_selectors,
                         [i for i in vm.recent if isinstance(i, str)]))
            if native and vm.native_gate.inline:
                run = vm.native_gate.pools
                self.assertGreater(run.messages, 2*count)
                self.assertGreater(run.functions, count)
                self.assertEqual(run.count, 0)
                self.assertEqual(vm.native_gate.objc_calls, count*5)
                vm.native_gate.collect()
                self.assertEqual(vm.native_gate.objc_calls, count*5)
        self.assertEqual(refs[0][:3], refs[1][:3])
        # The native gate records resolved messages. The interrupt path
        # interleaves diagnostic import tuples with each of these messages.
        self.assertEqual(refs[0][3], refs[1][3][-len(refs[0][3]):])

    def test_nested_object_and_function_pool_history(self):
        observations = []
        for native in (False, True):
            vm = pool_fixture(native)
            pools(vm, 1)
            gate = vm.native_gate
            before = gate.pools.messages if gate else 0
            # alloc/init outer, save in x28, push, alloc/init/release inner,
            # pop, release outer. Never expose a token to the other form.
            open_pool = [0xaa1303e0, 0xaa1403e1, 0xd63f0320, 0xaa1503e1, 0xd63f0320]
            release = [0xaa1603e1, 0xd63f0320]
            code = (open_pool + [0xaa0003fc, 0xd63f0340, 0xaa0003f7] + open_pool + release
                    + [0xaa1703e0, 0xd63f0360, 0xaa1c03e0] + release + [0xd65f0300])
            vm.uc.mem_write(CODE+512, struct.pack('<%dI' % len(code), *code))
            vm.extension.threads.run(CODE+512, RETURN, 2_000_000)
            self.assertFalse(vm.pools)
            self.assertFalse(any(o[0] == 'NSAutoreleasePool' for o in vm.objects.values()))
            observations.append((vm.top, dict(vm.sizes), vm.events, vm.last_selectors))
            if gate and gate.inline:
                self.assertEqual(gate.pools.messages-before, 6)
                self.assertEqual(gate.pools.functions, 2)
                self.assertEqual(gate.objc_calls, 11)
        self.assertEqual(observations[0], observations[1])

    def test_incomplete_pool_is_visible_on_slice_exit(self):
        vm = pool_fixture()
        pools(vm, 1)
        p = pools(vm, 1, steps=1, offset=128)
        self.assertEqual(vm.objects[p], ['NSAutoreleasePool', None, 1])
        self.assertEqual(vm.sizes[p], 32)
        self.assertFalse(vm.pools)
        self.assertEqual(call(vm, 'objc_msgSend', p, vm.selectors['init']), p)
        inner = pools(vm, 1, steps=2, offset=256)
        self.assertEqual(vm.objects[inner], ['NSAutoreleasePool', inner+32, 1])
        self.assertEqual(vm.sizes[inner+32], 8)
        self.assertEqual(vm.pools, [(p+32, []), (inner+32, [])])
        slot = vm.alloc(8)
        vm.objc.store_weak(slot, inner)
        child = vm.obj('NSObject', auto=True)
        self.assertEqual(call(vm, 'objc_msgSend', inner, vm.selectors['release']), 0)
        self.assertNotIn(child, vm.objects)
        self.assertNotIn(inner, vm.objects)
        self.assertEqual(vm.uc.mem_read(slot, 8), bytes(8))
        self.assertEqual(vm.pools, [(p+32, [])])
        self.assertEqual(call(vm, 'objc_msgSend', p, vm.selectors['release']), 0)
        token = pools(vm, 1, steps=0, pushes=1, offset=384)
        self.assertEqual(vm.pools, [(token, [])])
        self.assertEqual(call(vm, 'objc_autoreleasePoolPop', token), 0)
        self.assertFalse(vm.pools)

    def test_pool_reservation_obeys_growth_and_live_selectors(self):
        vm = pool_fixture()
        gate = vm.native_gate
        pools(vm, 1)
        # A mapped object may need its pool token on the next heap page.
        end = vm.top = HEAP + vm.heap_size - 32
        self.assertEqual(pools(vm, 1), 0)
        self.assertEqual(vm.sizes[end], 32)
        self.assertEqual(vm.sizes[end+32], 8)
        self.assertEqual(vm.heap_size, 128 << 20)
        self.assertEqual(vm.top, end+40)
        self.assertFalse(vm.pools)
        self.assertNotIn(end, vm.objects)
        # A selector in mutable guest memory must be checked on every send.
        gate.invalidate_host_sends()
        sel = vm.selectors['alloc']
        del vm.objc._selector_names[sel]
        before = gate.pools.messages
        pools(vm, 8)
        self.assertEqual(gate.pools.messages, before)
        self.assertEqual(gate.pools.receiver, 0)

    def test_ownership_sends_bypass_framework_probes_after_method_lookup(self):
        for native in (False, True):
            vm = pool_fixture(native)
            vm.kit.message = lambda *a: self.fail('unexpected AppKit ownership probe')
            pool = vm.obj('NSAutoreleasePool')
            vm.objects[pool][1] = vm.service('objc_autoreleasePoolPush', 0, 0, 0, 0)
            obj = vm.obj('NSObject')
            slot = vm.alloc(8)
            vm.objc.store_weak(slot, obj)
            def msg(p, name):
                return call(vm, 'objc_msgSend', p, vm.objc.sel(name))
            self.assertEqual(msg(obj, 'retain'), obj)
            self.assertEqual(msg(obj, 'retainCount'), 2)
            self.assertEqual(msg(obj, 'autorelease'), obj)
            self.assertEqual(msg(obj, 'release'), 0)
            self.assertEqual(msg(obj, 'retainCount'), 1)
            self.assertEqual(vm.pools[-1][1], [obj])
            self.assertEqual(msg(pool, 'release'), 0)
            self.assertEqual(vm.events['msg.release'], 2)
            self.assertEqual(vm.events['msg.retainCount'], 2)
            self.assertEqual(vm.uc.mem_read(slot, 8), bytes(8))
            self.assertNotIn(obj, vm.objects)
            self.assertNotIn(pool, vm.objects)
            self.assertFalse(vm.pools)

    def test_heap_and_event_ownership_kinds_never_bind_as_encoders(self):
        from native_gate import ENCODER_OPS
        vm = pool_fixture()
        for kind in ('MTLHeap', 'MTLSharedEvent'):
            p = vm.obj(kind, dict(device=1))
            obj = vm.objects[p]
            self.assertGreaterEqual(obj.slot.binding_kind, len(ENCODER_OPS))
            start = vm.native_gate.resource_calls
            for name in ('retain', 'retain', 'release', 'release', 'release'):
                self.assertEqual(call(vm, 'objc_msgSend', p, vm.selectors[name]), p if name == 'retain' else 0)
            self.assertEqual(vm.native_gate.resource_calls - start, 2)
            self.assertNotIn(p, vm.objects)
            self.assertIsNone(obj.slot)

    def test_registered_descriptor_retains_only_until_final_release(self):
        vm = pool_fixture()
        slot = vm.alloc(8)
        for kind in ('MTLVertexDescriptor', 'MTLFunctionDescriptor', 'MTLCommandBufferDescriptor',
                     'MTLRenderPassColorAttachmentDescriptor'):
            ptr = vm.objc.alloc_instance(vm.objc.cls(kind))
            ob = vm.objects[ptr]
            self.assertEqual(ob.slot.refs, 1)
            vm.objc.store_weak(slot, ptr)
            for _ in range(2):
                self.assertEqual(call(vm, 'objc_msgSend', ptr, vm.selectors['retain']), ptr)
            self.assertEqual(ob.slot.refs, 3)
            for _ in range(2):
                call(vm, 'objc_msgSend', ptr, vm.selectors['release'])
            self.assertEqual(ob.slot.refs, 1)
            self.assertEqual(vm.objc.weak_slots[slot], ptr)
            call(vm, 'objc_msgSend', ptr, vm.selectors['release'])
            self.assertIsNone(ob.slot)
            self.assertNotIn(ptr, vm.objects)
            self.assertEqual(vm.uc.mem_read(slot, 8), bytes(8))

    def test_resource_selectors_invalidate_on_class_and_address_reuse(self):
        from objc_registry import Method
        vm = pool_fixture()
        gate = vm.native_gate
        ptr = vm.obj('MTLTexture', dict(device=1))
        retain = vm.selectors['retain']
        for _ in range(2):
            self.assertEqual(call(vm, 'objc_msgSend', ptr, retain), ptr)
        self.assertEqual(gate.resource_calls, 1)
        for _ in range(3):
            vm.ref(ptr, -1)
        self.assertNotIn(ptr, vm.objects)
        # A new token may share the same address but has a different class.
        original = vm.alloc
        vm.alloc = lambda n: ptr
        vm.obj('MTLBuffer', dict(device=1))
        vm.alloc = original
        self.assertEqual(call(vm, 'objc_msgSend', ptr, retain), ptr)
        self.assertEqual(gate.resource_calls, 1)
        self.assertEqual(vm.objects[ptr][2], 2)
        cls = vm.objc.allocate_pair(vm.objc.cls('NSObject'), 'MTLBuffer', 0)
        addr = CODE+1024
        vm.uc.mem_write(addr, struct.pack('<2I', 0xD28004A0, 0xD65F03C0))
        vm.objc.pending_pairs[cls][0].methods['retain'] = Method('retain', retain, 'Q@:', addr, False)
        vm.objc.register_pair(cls)
        self.assertFalse(gate.state.resources)
        self.assertEqual(call(vm, 'objc_msgSend', ptr, retain), 37)
        self.assertEqual(vm.events['imp.retain'], 1)
        self.assertEqual(vm.objects[ptr][2], 2)
        self.assertEqual(gate.resource_calls, 1)

    def test_pool_custom_method_and_intervening_retain(self):
        from objc_registry import Method
        vm = pool_fixture()
        gate = vm.native_gate
        cls = vm.objc.records[vm.pool_class]
        # An overridden release returns 37 and does not drain its pool.
        addr = CODE+1024
        vm.uc.mem_write(addr, struct.pack('<2I', 0xD28004A0, 0xD65F03C0))
        cls.methods['release'] = Method('release', vm.selectors['release'], 'Q@:', addr, False)
        pools(vm, 1)
        self.assertEqual(pools(vm, 1), 37)
        self.assertEqual(vm.events['imp.release'], 2)
        self.assertEqual(gate.pools.release, 0)
        self.assertEqual(len(vm.pools), 2)
        vm = pool_fixture()
        pools(vm, 1)
        # Replace the closing send with retain in a single uninterrupted run.
        # A successful fallback publishes the initialized object first.
        sel = vm.selectors['release']
        vm.selectors['release'] = vm.selectors['retain']
        p = pools(vm, 1, offset=128)
        self.assertEqual(vm.objects[p], ['NSAutoreleasePool', p+32, 2])
        self.assertEqual(call(vm, 'objc_msgSend', p, sel), 0)
        self.assertEqual(vm.objects[p][2], 1)
        self.assertEqual(vm.pools, [(p+32, [])])
        self.assertEqual(call(vm, 'objc_msgSend', p, sel), 0)
        self.assertFalse(vm.pools)
        self.assertNotIn(p, vm.objects)

    def test_existing_pool_keeps_python_allocator(self):
        vm = fixture(True, before=True)
        self.assertIsNone(vm.native_gate.arena)
        self.assertEqual(call(vm, 'free', HEAP), 0)
        self.assertEqual(call(vm, 'malloc', 16), HEAP)


if __name__ == '__main__':
    unittest.main()
