"""Concurrent ARM64 worker checks for the x64 vector engine."""
import ctypes as ct
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from guest_parallel import CODE, DATA, INC, RETURN, X0, Parallel, join, machine
from unicorn.unicorn_py3.unicorn import uclib
import unicorn as u


def workers(n, words, value=0, *, same=True, native=True):
    vm = machine(1, n, words, value, shared=same, native=True)
    vm.scheduler.parallel = Parallel(n, shared=True, native=native)
    return vm


@unittest.skipUnless(hasattr(uclib, 'congeal_group_v1'), 'requires shared ARM64 vector engine')
class SharedTests(unittest.TestCase):
    def test_shared_dispatch_data_subrange_and_unknown_loans(self):
        from dispatch_data import DispatchData
        # LDR x0,[x19] reads a value owned only by a subrange.
        for native in (True, False):
            with self.subTest(native=native):
                vm = workers(2, (0xf9400260, 0xd65f03c0), native=native)
                system = vm.extension
                service = system.dispatch_data = DispatchData(system)
                slots = iter(range(DATA+512, DATA+4096, 64))
                vm.alloc = lambda n: next(slots)
                vm.sizes, vm.allocation_limit = {}, 4096
                vm.abi.immortal = vm.swift = vm.objc.records = {}
                vm.objc.drop_refs = lambda p: None
                vm.metal_labels, vm.pipeline = {}, None
                parallel = vm.scheduler.parallel
                self.addCleanup(parallel.close)
                shared = parallel.shared
                spec = parallel._imports(vm)
                self.assertTrue(shared.prepare(vm, spec, 2))
                p = system._malloc(32)
                vm.uc.mem_write(p+8, struct.pack('<Q', 91))
                owner = service._create(16, take=p)
                copied = service.call('dispatch_data_create', p+8, 8, 0, 0)
                self.assertEqual(service.bytes(copied), struct.pack('<Q', 91))
                self.assertEqual(len(system.borrowed), 2)
                self.assertTrue(shared.prepare(vm, spec, 2))
                vm.ref(copied, -1)
                sub = service.call('dispatch_data_create_subrange', owner, 8, 8, 0)
                vm.ref(owner, -1)
                self.assertEqual(service.region(sub).address, p+8)
                self.assertTrue(shared.prepare(vm, spec, 2))
                with self.assertRaises(ValueError):
                    system._free(p)
                for loans in ({p: 16, DATA: 8}, {p: 32}, {DATA: 16}):
                    system.borrowed = loans
                    self.assertFalse(shared.prepare(vm, spec, 2))
                    self.assertEqual(shared.last_rejection, 'borrowed')
                system.borrowed = {p: 16}
                size = system.live.pop(p)
                self.assertFalse(shared.prepare(vm, spec, 2))
                system.live[p] = size
                vm.sizes[p] = 15
                self.assertFalse(shared.prepare(vm, spec, 2))
                vm.sizes[p] = 32
                vm.uc.reg_write(X0+19, p+8)
                values, _, report = join(vm)
                self.assertEqual(values, [91, 91])
                self.assertGreater(report['dispatchDataRounds'], 0)
                self.assertEqual(report['replayedSlices'], 0)
                self.assertEqual(report['sharedFallbacks'], 0)
                vm.ref(sub, -1)
                self.assertEqual((system.borrowed, service.allocations, service.live), ({}, {}, 0))
                self.assertNotIn(p, system.live)

    def test_fallback_reasons_are_preflight_only(self):
        vm = workers(2, INC)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        shared = parallel.shared
        self.assertFalse(shared.prepare(vm, None, 2))
        self.assertTrue(shared.prepare(vm, parallel._imports(vm), 2))
        before = shared.report()
        self.assertEqual(before['sharedFallbacks'], 0)
        threads = [(SimpleNamespace(pending_return=0), 0) for _ in range(2)]

        def attempt(spec):
            self.assertIsNone(shared.run(vm.scheduler, spec, threads, (), RETURN, 1_000_000))

        attempt(None)
        threads[1][0].jit_write = True
        attempt(None)
        threads[1][0].jit_write = False
        vm.pending_graphics = object()
        attempt(parallel._imports(vm))
        vm.pending_graphics = None
        attempt(None)
        report = shared.report()
        self.assertEqual(report['sharedFallbackReasons'], {'imports': 2, 'jitWriter': 1, 'graphics': 1})
        self.assertEqual(report['sharedFallbacks'], 4)
        self.assertEqual(before['sharedFallbackReasons'], {})
        self.assertEqual(report['sharedSlices'], 0)

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_vector_v1'), 'vector transfer hook')
    def test_short_pattern_exact_span_and_fallback(self):
        from unittest.mock import patch
        from guest_scheduler import SchedulerGuest
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR

        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        a, b = DATA, DATA+4096
        for pos in (a, b):
            vm.uc.mem_map(pos, 4096, 3)
        pattern = bytes(range(16))
        guard = b'\xee'*256
        count = 0

        def fill(dest, src, size, *, fast=True, suppress=False):
            nonlocal count
            before = vm.native_gate.pattern_calls
            vm.uc.reg_write_batch([(LR, RETURN), (X0, dest), (X0+1, src), (X0+2, size)])
            with patch.object(vm, 'service', wraps=vm.service) as slow:
                if suppress:
                    slow.return_value = 0
                vm.scheduler.run(vm.stubs['_memset_pattern16'], RETURN, 2_000_000)
                self.assertEqual(slow.call_count, int(not fast))
                if not fast:
                    self.assertEqual(slow.call_args.args[:4], ('memset_pattern16', dest, src, size))
            self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(vm.native_gate.pattern_calls-before, int(fast))
            count += 1
            self.assertEqual(vm.events['memset_pattern16'], count)

        fill(0, 0, 0)
        for n in (1, 2, 4, 8, 12, 15, 16, 17, 31, 32, 63, 64, 127, 128, 129):
            vm.uc.mem_write(a, guard)
            vm.uc.mem_write(a+3, pattern)
            expected = bytearray(vm.uc.mem_read(a, 256))
            expected[7:7+n] = (pattern*9)[:n]
            fill(a+7, a+3, n, fast=n <= 128)
            self.assertEqual(vm.uc.mem_read(a, 256), expected)
        vm.uc.mem_write(b, pattern)
        vm.uc.mem_write(a, guard)
        vm.uc.mem_protect(b, 4096, 1)
        fill(a+1, b, 127, fast=hasattr(uclib, 'congeal_import_vector_ro_v1'))
        self.assertEqual(vm.uc.mem_read(a, 256), guard[:1]+(pattern*8)[:127]+guard[128:])
        if hasattr(uclib, 'congeal_import_pattern_v1'):
            vm.uc.mem_protect(b, 4096, 5)
            vm.uc.mem_write(b+3, pattern)
            fill(a+7, b+3, 81)
            self.assertEqual(vm.uc.mem_read(a+7, 81), pattern*5+pattern[:1])
            fill(b+16, a, 12, fast=False, suppress=True)
            vm.uc.mem_protect(b, 4096, 4)
            fill(a, b, 10, fast=False, suppress=True)
            vm.uc.mem_protect(b, 4096, 1)
        before = vm.uc.mem_read(a, 8192)
        for dst, src, size in ((b, a, 64), (b-8, a, 16), (a, b-8, 1), (a, b+4090, 3),
                               (1, b, 1), (a, 0, 8), (a, b, 2**32+64),
                               (2**64-2, b, 64), (a, 2**64-2, 4)):
            fill(dst, src, size, fast=False, suppress=True)
        self.assertEqual(vm.uc.mem_read(a, 8192), before)
        self.assertEqual(vm.native_gate.state.vector_calls, 0)
        self.assertEqual(vm.native_gate.math_calls, 0)

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_vector_ro_v1'), 'read-only vector input')
    def test_short_pattern_shared_workers(self):
        for native in (True, False):
            vm = workers(2, (0xaa1e03f8, 0xd63f0260, 0xd65f0300), same=False, native=native)
            self.addCleanup(vm.scheduler.parallel.close)
            pattern = bytes(reversed(range(16)))
            b = 0x90000
            vm.uc.mem_map(b, 4096, 1)
            vm.uc.mem_write(b, pattern)
            vm.uc.reg_write(X0+19, vm.stubs['_memset_pattern16'])
            for i in range(2):
                vm.scheduler.threads[2+i].initial_args = (b, 64+i)
                vm.uc.mem_write(DATA+i*4096, bytes(72))
            values, _, stats = join(vm)
            self.assertEqual(values, [0, 0])
            self.assertEqual(stats['sharedSlices'], 2)
            self.assertEqual(stats['nativeTraps'], 0)
            self.assertEqual(stats['committedPatternCalls'], 2)
            self.assertEqual(vm.native_gate.pattern_calls, 2)
            self.assertEqual(vm.events['memset_pattern16'], 2)
            self.assertEqual(vm.uc.mem_read(b, 16), pattern)
            for i in range(2):
                self.assertEqual(vm.uc.mem_read(DATA+i*4096, 72), (pattern*5)[:64+i]+bytes(8-i))

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_vector_v1'), 'vector transfer hook')
    def test_checked_vectors(self):
        import numpy as np
        from guest_scheduler import SchedulerGuest
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR

        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        a, b, c = DATA, DATA+32768, DATA+65536
        vm.uc.mem_map(a, 3*32768, 3)
        rng = np.random.default_rng(47)
        x = rng.uniform(-4, 3, 8192).astype('<f4')
        y = rng.uniform(-7, 6, 8192).astype('<f4')
        x[1:4] = [0., -0., np.finfo('f4').smallest_subnormal]

        def invoke(name, args, result, expect=True, address=c):
            before = vm.native_gate.state.vector_calls
            vm.uc.reg_write_batch([(LR, RETURN), *((X0+i, v) for i, v in enumerate(args))])
            vm.scheduler.run(vm.stubs['_'+name], RETURN, 2_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(vm.native_gate.state.vector_calls-before, int(expect))
            raw = np.asarray(result, dtype='<f4').tobytes()
            self.assertEqual(bytes(vm.uc.mem_read(address, len(raw))), raw)

        vm.uc.mem_write(b, y.tobytes())
        for n in (1, 3, 15, 32, 127, 256, 896, 4096, 4097):
            vm.uc.mem_write(a, x.tobytes())
            invoke('vDSP_maxv', (a, 1, c, n), x[:n].max(), n <= 4096)
            invoke('vDSP_vsmul', (a, 1, b, c, 1, n), x[:n]*y[0], n <= 4096)
            invoke('vDSP_vadd', (a, 1, b, 1, c, 1, n), x[:n]+y[:n], n <= 4096)
            # Even an overlapping destination must see the original input.
            invoke('vDSP_vadd', (a, 1, b, 1, a+4, 1, n), x[:n]+y[:n], n <= 4096, a+4)
        vm.uc.mem_write(a, x.tobytes())
        invoke('vDSP_vsmul', (a, 2, b, c, 1, 32), x[:64:2]*y[0], False)
        invoke('vDSP_maxv', (a+4, 1, c, 2), x[1:3].max(), False)
        nan = np.array([1., np.nan, -2.], dtype='<f4')
        vm.uc.mem_write(a, nan.tobytes())
        invoke('vDSP_maxv', (a, 1, c, 3), nan.max(), False)
        mask = np.array([-np.inf, -np.inf, -1., 2., np.inf], dtype='<f4')
        vm.uc.mem_write(a, mask.tobytes())
        for n in (1, 2, 3, 4, 5):
            invoke('vDSP_maxv', (a, 1, c, n), mask[:n].max())
        invoke('vDSP_vadd', (a, 1, b, 1, c, 1, 5), mask+y[:5])
        invoke('vDSP_vadd', (b, 1, a, 1, c, 1, 5), y[:5]+mask)
        invoke('vDSP_vadd', (a, 1, a, 1, c, 1, 5), mask+mask)
        invoke('vDSP_vsmul', (a, 1, b, c, 1, 5), mask*y[0], False)
        with np.errstate(invalid='ignore'):
            invoke('vDSP_vadd', (a, 1, a+16, 1, c, 1, 1), mask[:1]+mask[4:], False)
        vm.uc.mem_write(a, np.array([-np.inf, -0., 0.], dtype='<f4').tobytes())
        invoke('vDSP_maxv', (a, 1, c, 3), np.float32(0), False)
        # Legal destination spanning two mappings uses the original service.
        vm.uc.mem_map(c+32768, 4096, 3)
        invoke('vDSP_vadd', (b, 1, b, 1, c+32764, 1, 8), y[:8]+y[:8], False, c+32764)

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_vector_v1'), 'vector transfer hook')
    def test_vector_workers(self):
        self.vector_workers(3)

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_vector_ro_v1'), 'read-only vector input')
    def test_readonly_vector_workers(self):
        self.vector_workers(1)

    def vector_workers(self, permission):
        # Two ARM64 lanes add in place with no shared destinations.
        vm = workers(2, (0xaa1e03f8, 0xaa0003e4, 0xd63f0260, 0xd65f0300), same=False)
        b = 0x90000
        vm.uc.mem_map(b, 4096, 3)
        vm.uc.mem_write(b, struct.pack('<256f', *range(256)))
        vm.uc.mem_protect(b, 4096, permission)
        vm.uc.reg_write(X0+19, vm.stubs['_vDSP_vadd'])
        for i in range(2):
            vm.uc.mem_write(DATA+i*4096, struct.pack('<256f', *([i+.5]*256)))
            vm.scheduler.threads[2+i].initial_args = (1, b, 1, 0, 1, 256)
        values, _, stats = join(vm)
        self.assertEqual(values, [0, 0])
        self.assertEqual(stats['sharedSlices'], 2)
        self.assertEqual(stats['nativeTraps'], 0)
        self.assertEqual(vm.uc.mem_read(b, 1024), struct.pack('<256f', *range(256)))
        self.assertEqual(vm.native_gate.state.vector_calls, 2)
        self.assertEqual(vm.events['vDSP_vadd'], 2)
        for i in range(2):
            actual = struct.unpack('<256f', vm.uc.mem_read(DATA+i*4096, 1024))
            self.assertEqual(actual, tuple(i+.5+j for j in range(256)))

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_vector_ro_v1'), 'read-only vector input')
    def test_readonly_vectors_are_sources_only(self):
        from unittest.mock import patch
        from guest_scheduler import SchedulerGuest
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        a, b, c = DATA, DATA+16384, DATA+32768
        data = struct.pack('<4096f', *range(4096))
        for addr in (a, b, c):
            vm.uc.mem_map(addr, 16384, 3)
            vm.uc.mem_write(addr, data)
        for addr in (a, b):
            vm.uc.mem_protect(addr, 16384, 1)

        def add(left, right, dest, count=4096, *, inline=True):
            before = vm.native_gate.state.vector_calls
            args = left, 1, right, 1, dest, 1, count
            vm.uc.reg_write_batch([(LR, RETURN), *((X0+i, x) for i, x in enumerate(args))])
            # Observe misses without letting the ordinary host service write.
            with patch('accelerate.call', return_value=0) as slow:
                vm.scheduler.run(vm.stubs['_vDSP_vadd'], RETURN, 2_000_000)
                self.assertEqual(slow.call_count, int(not inline))
            self.assertEqual(vm.native_gate.state.vector_calls-before, int(inline))

        add(a, b, c)
        self.assertEqual(vm.uc.mem_read(c, 16384), struct.pack('<4096f', *range(0, 8192, 2)))
        add(a, b, a, inline=False)
        add(c, a, b, inline=False)
        add(a+4, b, c, inline=False)  # consecutive read-only regions
        add(b, c, c+8, inline=False)  # incomplete destination
        for perm in (5, 0, 2, 7, 1):
            vm.uc.mem_protect(a, 16384, perm)
            add(a, b, c, 3, inline=perm == 1)
        self.assertEqual(vm.uc.mem_read(a, 16384), data)
        self.assertEqual(vm.uc.mem_read(b, 16384), data)

    def test_contended_rmw(self):
        # Every lane increments the same guest word. Return the value before
        # its last increment using either LSE or an exclusive retry loop.
        for body in ((0xf8e10002,), (0xc85ffc02, 0x91000444, 0xc805fc04, 0x35ffffa5)):
            for n in (2, 4, 8):
                with self.subTest(instruction=hex(body[0]), count=n):
                    code = (0xd2800021, 0xaa1303e3, *body, 0xf1000463,
                            0x54000001 | ((-(len(body)+1) & 0x7ffff) << 5), 0xaa0203e0, 0xd65f03c0)
                    iterations = 150_000
                    vm = workers(n, code)
                    vm.uc.reg_write(X0+19, iterations)
                    values, _, report = join(vm)
                    self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], n*iterations)
                    self.assertEqual(max(values), n*iterations-1)
                    self.assertEqual(len(set(values)), n)
                    self.assertGreaterEqual(report['sharedSlices'], n)
                    self.assertGreaterEqual(report['maxConcurrentEngines'], 2)
                    self.assertEqual(report['sharedFallbacks'], 0)
                    self.assertEqual(report['replayedSlices'], 0)

    def test_foundation_lock_serializes_shared_arm64_updates(self):
        from guest_render import NSLOCK, LOCK, UNLOCK, host_fixture
        # Hold a real Foundation lock through a guest usleep. Other threads
        # must park and resume after the send. The load and store are ordinary
        # instructions, deliberately separated by that forced context switch.
        for native in (False, True):
            vm, _ = host_fixture()
            vm.uc.mem_map(DATA, 4096, 3)
            vm.code(512, 0xaa1e03f8, 0xaa0003f5, 0xd2800000 | NSLOCK << 5,
                    0xd2800001 | LOCK << 5, 0xd63f0260,       # blr x19
                    0xf94002b6, 0xd2800000 | 1000 << 5, 0xd63f0280,  # ldr x22, [x21] / sleep
                    0x910006d6, 0xf90002b6, 0xd2800000 | NSLOCK << 5,
                    0xd2800001 | UNLOCK << 5, 0xd63f0260,
                    0xaa1603e0, 0xd65f0300)
            for _ in range(4):
                vm.worker(512, DATA)
            vm.uc.reg_write_batch([(X0+19, vm.stubs['_objc_msgSend']), (X0+20, vm.stubs['_usleep'])])
            vm.scheduler.parallel = Parallel(4, shared=True, native=native)
            cell = vm.objects[NSLOCK][1]['guard']
            waits = []
            pause = vm.scheduler.pause

            def observe(*reason):
                if reason[0] == 'nslock':
                    waits.append(vm.scheduler.current.ident)
                pause(*reason)
            vm.scheduler.pause = observe
            values, _, report = join(vm)
            self.assertEqual(sorted(values), [1, 2, 3, 4])
            self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 4)
            self.assertEqual(len(set(waits)), 3)
            self.assertEqual((cell.owner, cell.waiters), (0, 0))
            self.assertEqual(vm.events['msg.lock'], 4)
            self.assertEqual(vm.events['msg.unlock'], 4)
            self.assertEqual(vm.events['usleep'], 4)
            self.assertGreaterEqual(report['sharedSlices'], 4)
            self.assertEqual(report['sharedFallbacks'], 0)
            self.assertEqual(report['replayedSlices'], 0)

    def test_shared_pthread_owner_transitions(self):
        # Each guest locks an independent cell, increments it and unlocks.
        # The scheduler has already checked one init or release per address.
        for native in (False, True):
            for lock, unlock in (('mutex_lock', 'mutex_unlock'), ('rwlock_rdlock', 'rwlock_unlock'),
                                 ('rwlock_wrlock', 'rwlock_unlock')):
                with self.subTest(native=native, lock=lock):
                    code = (0xaa1e03f8, 0xaa0003f5, 0xd63f0260,  # x24 = LR, x21 = p, blr x19
                            0xf94006b6, 0x910006d6, 0xf90006b6,  # [p+8]++
                            0xaa1503e0, 0xd63f0280, 0xaa1603e0, 0xd65f0300)
                    vm = workers(4, code, same=False, native=native)
                    gate, scheduler = vm.native_gate, vm.scheduler
                    gate.begin_slice()
                    for i in range(4):
                        p = DATA+i*4096
                        if lock == 'mutex_lock':
                            scheduler.mutex[p] = 1
                            scheduler.unlock(p)
                        else:
                            self.assertEqual(scheduler.call('pthread_rwlock_init', p, 0, 0, 0), 0)
                    vm.uc.reg_write_batch([(X0+19, vm.stubs['_pthread_'+lock]),
                                           (X0+20, vm.stubs['_pthread_'+unlock])])
                    values, _, stats = join(vm)
                    self.assertEqual(values, [1]*4)
                    self.assertEqual(stats['nativeTraps'], 0)
                    key = 'committedMutexCalls' if lock == 'mutex_lock' else 'committedRWLockCalls'
                    self.assertEqual(stats[key], 8)
                    self.assertEqual(stats['committedScalarImports'], 8)
                    self.assertEqual(stats['replayedSlices'], 0)
                    self.assertEqual(stats['sharedFallbacks'], 0)
                    for i in range(4):
                        p = DATA+i*4096
                        self.assertNotIn(p, scheduler.mutex)
                        if lock != 'mutex_lock':
                            self.assertEqual(scheduler.call('pthread_rwlock_destroy', p, 0, 0, 0), 0)
                    self.assertEqual(vm.events['pthread_'+lock], 4)
                    self.assertEqual(vm.events['pthread_'+unlock], 4)

    def unfair_guest(self, native, code, *, same=True, n=4, shared=True):
        from audio_abi import AudioABI
        from swift_abi import SwiftABI
        vm = machine(1, n, code, 0, shared=same, native=True)
        vm.scheduler.parallel = Parallel(n, shared=shared, native=native)
        self.addCleanup(vm.scheduler.parallel.close)
        vm.abi.get = SwiftABI.get.__get__(vm)
        vm.audio = AudioABI.__new__(AudioABI)
        vm.audio.vm, vm.audio.locks = vm, {}
        vm.native_gate.begin_slice()
        for p in range(DATA, DATA+4096*(1 if same else n), 4096):
            vm.uc.mem_write(p, struct.pack('<IIQ', 0, 0xdeadbeef, 0))
            vm.audio.call('os_unfair_lock_lock', p, 0, 0, 0)
            vm.audio.call('os_unfair_lock_unlock', p, 0, 0, 0)
        vm.uc.reg_write_batch([(X0+19, vm.stubs['_os_unfair_lock_lock']),
                               (X0+20, vm.stubs['_os_unfair_lock_unlock']),
                               (X0+23, vm.stubs['_usleep'])])
        return vm

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_lock_v1'), 'shared lock words')
    def test_shared_unfair_updates_and_parked_handoff(self):
        for native in (True, False):
            for shared, same in ((True, False), (True, True), (False, True)):
                delay = (0xd2800000 | 1000 << 5, 0xd63f02e0) if same else ()
                code = (0xaa1e03f8, 0xaa0003f5, 0xd63f0260, 0xf94006b6, *delay,
                        0x910006d6, 0xf90006b6, 0xaa1503e0, 0xd63f0280, 0xaa1603e0, 0xd65f0300)
                vm = self.unfair_guest(native, code, shared=shared, same=same)
                values, _, stats = join(vm)
                self.assertEqual(sorted(values), [1, 2, 3, 4] if same else [1]*4)
                for i in range(1 if same else 4):
                    ptr = DATA+i*4096
                    self.assertEqual(vm.uc.mem_read(ptr, 16),
                                     struct.pack('<IIQ', 0, 0xdeadbeef, 4 if same else 1))
                    self.assertNotIn(ptr, vm.audio.locks)
                self.assertEqual(stats['committedMutexCalls'], 0)
                if not shared:
                    self.assertEqual(stats['committedUnfairLockCalls'], 0)
                elif not same:
                    self.assertEqual(stats['committedUnfairLockCalls'], 8)
                    self.assertEqual(stats['nativeTraps'], 0)
                else:
                    self.assertGreater(stats['committedUnfairLockCalls'], 0)
                self.assertEqual(vm.events['os_unfair_lock_lock'], 4)
                self.assertEqual(vm.events['os_unfair_lock_unlock'], 4)

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_lock_v1'), 'shared lock words')
    def test_unfair_handoff_publishes_only_the_last_owner(self):
        # Two waiters on one address, a single waiter on the second. A
        # returning guest must see a locked word throughout both handoffs.
        code = (0xaa1e03f8, 0xd63f0280, 0xd65f0300)
        vm = self.unfair_guest(True, code, same=False, n=3)
        s, locks = vm.scheduler, vm.audio.locks
        s.ready.clear()
        first, last, other = (s.threads[i] for i in (2, 3, 4))
        self.addCleanup(s.parallel.close)
        for p in (DATA, DATA+8192):
            vm.audio.call('os_unfair_lock_lock', p, 0, 0, 0)
        first.wait = last.wait = ('unfair', DATA)
        other.wait = ('unfair', DATA+8192)
        vm.audio.call('os_unfair_lock_unlock', DATA, 0, 0, 0)
        self.assertEqual(locks.slow[DATA], first.ident)
        self.assertNotEqual(locks.slots[locks.index(DATA)], DATA)
        self.assertEqual(last.wait, ('unfair', DATA))
        self.assertEqual(vm.abi.get(DATA, 'I'), 1)
        s.current = s.ready.popleft()
        self.assertIs(s.current, first)
        vm.audio.call('os_unfair_lock_unlock', DATA, 0, 0, 0)
        s.current = s.main
        vm.audio.call('os_unfair_lock_unlock', DATA+8192, 0, 0, 0)
        self.assertEqual(list(s.ready), [last, other])
        for p, owner in ((DATA, last.ident), (DATA+8192, other.ident)):
            i = locks.index(p)
            self.assertEqual(locks.slots[i:i+2], [p, owner])
            self.assertEqual(vm.uc.mem_read(p, 8), struct.pack('<II', 1, 0xdeadbeef))
        # Resume both new owners directly on the native worker pool.
        last.arg, other.arg = DATA, DATA+8192
        s.current = s.ready.popleft()
        vm.uc.reg_write(X0, DATA)
        self.assertTrue(s.parallel.step(s, CODE+512, RETURN, 200_000))
        self.assertEqual(s.parallel.report()['committedUnfairLockCalls'], 2)
        self.assertFalse(locks)
        for p in (DATA, DATA+8192):
            self.assertEqual(vm.uc.mem_read(p, 8), struct.pack('<II', 0, 0xdeadbeef))

    @unittest.skipUnless(hasattr(uclib, 'congeal_import_lock_v1'), 'shared lock words')
    def test_unfair_trylock_and_failed_word_rollback(self):
        for native in (True, False):
            code = (0xaa1e03f8, 0xd63f0260, 0xd65f0300)
            vm = self.unfair_guest(native, code, n=2)
            vm.uc.reg_write(X0+19, vm.stubs['_os_unfair_lock_trylock'])
            values, _, stats = join(vm)
            self.assertEqual(sorted(values), [0, 1])
            self.assertEqual(vm.audio.locks[DATA], 2+values.index(1))
            self.assertEqual(vm.uc.mem_read(DATA, 8), struct.pack('<II', 1, 0xdeadbeef))
            self.assertEqual(stats['committedUnfairLockCalls'], 1)
            vm = self.unfair_guest(native, code, n=2)
            vm.uc.mem_write(DATA, struct.pack('<I', 2))
            with self.assertRaisesRegex(ValueError, 'invalid os_unfair_lock'):
                join(vm)
            self.assertNotIn(DATA, vm.audio.locks)
            self.assertEqual(vm.uc.mem_read(DATA, 8), struct.pack('<II', 2, 0xdeadbeef))

    def test_parked_owner_and_contenders(self):
        # Use a slow service while holding the cached lock. A peer can
        # neither enter the critical section nor block its Windows thread.
        for native in (False, True):
            for lock, unlock in (('mutex_lock', 'mutex_unlock'), ('rwlock_wrlock', 'rwlock_unlock')):
                with self.subTest(native=native, lock=lock):
                    code = (0xaa1e03f8, 0xaa0003f5, 0xd63f0260,
                            0xf94006b6, 0xd2800000 | 1000 << 5, 0xd63f02e0,  # blr x23, usleep
                            0x910006d6, 0xf90006b6, 0xaa1503e0, 0xd63f0280, 0xaa1603e0, 0xd65f0300)
                    vm = workers(4, code, native=native)
                    vm.native_gate.begin_slice()
                    q = vm.scheduler
                    if lock == 'mutex_lock':
                        q.mutex[DATA] = 1
                        q.unlock(DATA)
                    else:
                        self.assertEqual(q.call('pthread_rwlock_init', DATA, 0, 0, 0), 0)
                    vm.uc.reg_write_batch([(X0+19, vm.stubs['_pthread_'+lock]),
                                           (X0+20, vm.stubs['_pthread_'+unlock]),
                                           (X0+23, vm.stubs['_usleep'])])
                    values, _, stats = join(vm)
                    self.assertEqual(sorted(values), [1, 2, 3, 4])
                    self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+8, 8))[0], 4)
                    self.assertGreaterEqual(stats['committedMutexCalls'] + stats['committedRWLockCalls'], 1)
                    self.assertEqual(stats['replayedSlices'], 0)
                    self.assertEqual(stats['sharedFallbacks'], 0)
                    for name in ('pthread_'+lock, 'pthread_'+unlock, 'usleep'):
                        self.assertEqual(vm.events[name], 4)
                    self.assertNotIn(DATA, q.mutex)
                    if lock != 'mutex_lock':
                        self.assertEqual(q.call('pthread_rwlock_destroy', DATA, 0, 0, 0), 0)

    def test_empty_notification_snapshot_is_per_group_and_excludes_timed_waiters(self):
        for symbol in ('pthread_cond_signal', 'pthread_cond_broadcast'):
            vm = workers(2, (0xaa1e03f8, 0xd63f0260, 0xd65f0300), same=False)
            self.addCleanup(vm.scheduler.parallel.close)
            q = vm.scheduler
            vm.uc.reg_write(X0+19, vm.stubs['_'+symbol])
            waiting = q.ready.pop()
            waiting.wait = ('cond', DATA, DATA+64, float('inf'))
            q.ready[0].arg = DATA+16
            vm.uc.reg_write(X0, DATA)
            # One lane must wake the waiter on the parent. An unrelated
            # condition can complete without touching the guest queue.
            self.assertTrue(q.parallel.step(q, CODE+512, RETURN, 100_000))
            self.assertEqual(q.main.parallel_service, vm.stubs['_'+symbol])
            self.assertEqual(vm.uc.reg_read(X0), DATA)
            self.assertEqual(waiting.wait[0], 'cond')
            self.assertEqual(q.ready[0].context.reg_read(X0), 0)
            self.assertEqual(q.parallel.report()['committedEmptyNotifies'], 1)
            self.assertEqual(vm.events[symbol], 1)
            self.assertEqual(q.call(symbol, DATA, 0, 0, 0), 0)
            self.assertFalse(waiting.wait)
            self.assertEqual(q.mutex[DATA+64], waiting.ident)
            self.assertEqual(list(q.parallel.imports.waiting_conditions(q)), [0])
            self.assertTrue(all(not q.parallel.imports.worker(q.main, q).entries[i].kind
                                for i in q.parallel.imports.notify))

    def test_frozen_condition_wakes_waiters_after_join_and_preserves_mutex_ownership(self):
        for native in (False, True):
            for broadcast in (False, True):
                vm = workers(4, (0xd63f0260, 0xd65f0300), native=native)
                q = vm.scheduler
                self.addCleanup(q.parallel.close)
                vm.native_gate.begin_slice()
                # Two runnable guests each send one notification. Three
                # sleepers must reacquire the same currently held mutex.
                waiters = list(q.ready)[1:]
                mutex = DATA+64
                q.mutex[mutex] = q.main.ident
                for t in waiters:
                    t.wait = ('cond', DATA, mutex, None)
                    q.ready.remove(t)
                symbol = 'pthread_cond_broadcast' if broadcast else 'pthread_cond_signal'
                vm.uc.reg_write_batch([(X0, DATA), (X0+19, vm.stubs['_'+symbol]), (X0+24, RETURN)])
                self.assertTrue(q.parallel.step(q, CODE+512, RETURN, 100_000))
                stats = q.parallel.report()
                self.assertEqual((stats['nativeTraps'], stats['committedEmptyNotifies'],
                                  stats['committedQueuedNotifies']), (0, 0, 2))
                self.assertEqual(vm.events[symbol], 2)
                self.assertEqual(q.mutex[mutex], q.main.ident)
                self.assertEqual(len(q.ready), 1)
                self.assertEqual([t.wait[0] for t in waiters],
                                 ['lock', 'lock', 'lock' if broadcast else 'cond'])
                for t in waiters[:3 if broadcast else 2]:
                    q.unlock(mutex)
                    self.assertIs(q.ready.pop(), t)
                    self.assertEqual(q.mutex[mutex], t.ident)
                    self.assertEqual(t.resume_value, 0)
                    q.current = t
                q.unlock(mutex)
                self.assertNotIn(mutex, q.mutex)

    def test_condition_log_full_traps_before_unrecorded_notification(self):
        # Both lanes run the same loop. At most 128 calls can commit before
        # the parent delivers the journal. The next SVC must be intact.
        code = (0xaa0003f5, 0xd2801036, 0xaa1503e0, 0xd63f0260,
                0xf10006d6, 0x54ffffa1, 0xd65f0300)
        vm = workers(2, code)
        q = vm.scheduler
        self.addCleanup(q.parallel.close)
        sleeper = q.ready.pop()
        sleeper.wait = ('cond', DATA, DATA+64, None)
        stub = vm.stubs['_pthread_cond_signal']
        vm.uc.reg_write_batch([(X0, DATA), (X0+19, stub), (X0+24, RETURN)])
        self.assertTrue(q.parallel.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(q.parallel.report()['committedQueuedNotifies'], 128)
        self.assertEqual(vm.events['pthread_cond_signal'], 128)
        self.assertEqual(q.parallel.report()['nativeTraps'], 2)
        self.assertEqual(q.main.parallel_service, stub)
        self.assertEqual(vm.uc.reg_read(X0), DATA)
        self.assertEqual(q.ready[0].context.reg_read(X0), DATA)
        self.assertEqual(q.ready[0].parallel_service, stub)
        self.assertIs(q.ready[-1], sleeper)
        self.assertEqual(q.mutex[DATA+64], sleeper.ident)

    def test_empty_notifications_never_swallow_wait_calls(self):
        code = (0xaa1e03f8, 0xd63f0260, 0xd65f0300)
        vm = workers(2, code)
        vm.uc.reg_write(X0+19, vm.stubs['_pthread_cond_signal'])
        values, _, stats = join(vm)
        self.assertEqual(values, [0, 0])
        self.assertEqual(stats['committedEmptyNotifies'], 2)
        self.assertEqual(stats['nativeTraps'], 0)
        self.assertEqual(vm.events['pthread_cond_signal'], 2)
        self.assertNotIn('pthread_cond_wait', vm.scheduler.parallel.imports.entries.values())

    def test_shared_unlock_after_handoff_and_condition_reacquire(self):
        # Preserve LR, get the thread ID, select its mutex and unlock.
        vm = workers(2, (0xaa1e03f8, 0xd63f0280, 0x8b003260, 0xd63f02a0, 0xd65f0300), same=False)
        q = vm.scheduler
        vm.native_gate.begin_slice()
        q.ready.clear()
        q.threads[2].wait = ('lock', DATA)
        q.mutex[DATA] = 1
        q.unlock(DATA)
        second = q.threads[3]
        second.wait = ('cond', 11, DATA+4096)
        q._wake_condition(second, 0)
        vm.uc.reg_write_batch([(X0+19, DATA-8192), (X0+20, vm.stubs['_pthread_self']),
                               (X0+21, vm.stubs['_pthread_mutex_unlock'])])
        values, _, stats = join(vm)
        self.assertEqual(values, [0, 0])
        self.assertFalse(q.mutex)
        self.assertEqual(stats['committedMutexCalls'], 2)
        self.assertEqual(stats['nativeTraps'], 0)
        self.assertEqual(vm.events['pthread_mutex_unlock'], 2)

    def test_shared_readers_promote_without_losing_owners_or_waiters(self):
        # Each CPU stops with a read lock still held, even when other lanes
        # have already finished. No timing assumptions about the host pool.
        for native in (False, True):
            vm = workers(4, (0xd63f0260, 0xd65f0300), native=native)
            q = vm.scheduler
            self.addCleanup(q.parallel.close)
            vm.native_gate.begin_slice()
            def rw(op):
                return q.call('pthread_rwlock_'+op, DATA, 0, 0, 0)
            self.assertEqual(rw('init'), 0)
            vm.uc.reg_write_batch([(X0, DATA), (X0+19, vm.stubs['_pthread_rwlock_rdlock']),
                                   (X0+24, RETURN)])
            self.assertTrue(q.parallel.step(q, CODE+512, RETURN, 100_000))
            stats = q.parallel.report()
            self.assertEqual(stats['committedRWLockCalls'], 4)
            self.assertEqual(stats['committedReaderJoins'], 3)
            self.assertEqual(stats['nativeTraps'], 0)
            self.assertEqual(vm.events['pthread_rwlock_rdlock'], 4)
            # A fifth thread cannot release a reader's lock. Its miss must
            # materialize all four reader identities before queueing a writer.
            q.ready.clear()
            q.current = q.threads[5]
            self.assertEqual(rw('unlock'), 1)
            self.assertEqual(q.rwlocks[DATA], dict.fromkeys(range(1, 5), 1))
            self.assertEqual(rw('trywrlock'), 16)
            rw('wrlock')
            self.assertTrue(q.threads[5].wait)
            for ident in (4, 1, 3, 2):
                q.current = q.threads[ident]
                self.assertFalse(q.ready)
                self.assertEqual(rw('unlock'), 0)
            self.assertIs(q.ready.pop(), q.threads[5])
            self.assertEqual(rw('tryrdlock'), 16)
            q.current = q.threads[5]
            self.assertEqual(rw('unlock'), 0)
            self.assertEqual(rw('destroy'), 0)

    def test_shared_reader_release_and_boundary_ids(self):
        from lock_owners import RWSlots
        vm = workers(4, (0xd63f0260, 0xd65f0300))
        q = vm.scheduler
        self.addCleanup(q.parallel.close)
        vm.native_gate.begin_slice()
        table = q.rw_slots
        owners = {1: 1, 2: 1, 3: 1, 4: 1, 63: 1}
        table.handoff(DATA, owners)
        self.assertFalse(owners)
        vm.uc.reg_write_batch([(X0, DATA), (X0+19, vm.stubs['_pthread_rwlock_unlock']),
                               (X0+24, RETURN)])
        self.assertTrue(q.parallel.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(q.parallel.report()['committedRWLockCalls'], 4)
        self.assertEqual(q.parallel.report()['nativeTraps'], 0)
        table.promote(DATA, owners)
        self.assertEqual(owners, {63: 1})
        for pending in ({1: 1, 64: 1}, {1: 2}, {2: -1, 3: 1}):
            table.handoff(DATA, pending)
            self.assertTrue(pending)
            self.assertEqual(table.words[RWSlots.index(DATA)], 0)

    def test_shared_lock_contention_and_hash_collisions(self):
        from lock_owners import LockOwners, RWSlots

        # Exercise both table sizes with different keys in the same slot.
        # Hold the first key in the parent, release a colliding address and
        # attempt trylock from two guests, then release the first key.
        for rw, table in ((False, LockOwners), (True, RWSlots)):
            a = DATA
            b = next(p for p in range(a+4, a+(1 << 18), 4) if table.index(a) == table.index(p))
            attempt = 'rwlock_trywrlock' if rw else 'mutex_trylock'
            release = 'rwlock_unlock' if rw else 'mutex_unlock'
            for native in (False, True):
                with self.subTest(rw=rw, native=native):
                    code = (0xaa1e03f8, 0xd63f0260, 0xd65f0300)  # preserve LR, blr x19, ret
                    vm = workers(2, code, native=native)
                    q = vm.scheduler
                    gate = vm.native_gate
                    gate.begin_slice()
                    if rw:
                        q.rw_slots.publish_free(a)
                        slots = q.rw_slots.words
                    else:
                        q.mutex[a] = 1
                        q.unlock(a)
                        slots = q.mutex.slots
                    index = table.index(a)
                    slots[index+1] = 3 if rw else 1
                    if rw:
                        q.rw_slots.publish_free(b)
                    else:
                        q.mutex[b] = 1
                        q.unlock(b)
                    self.assertEqual(slots[index], a)
                    vm.scheduler.threads[3].arg = b
                    vm.uc.reg_write(X0+19, vm.stubs['_pthread_'+attempt])
                    values, _, stats = join(vm)
                    self.assertEqual(values, [16, 0])  # EBUSY and uncontended success
                    self.assertEqual(stats['committedMutexCalls'] + stats['committedRWLockCalls'], 0)
                    self.assertEqual(stats['replayedSlices'], 0)
                    self.assertEqual(q.call('pthread_'+release, a, 0, 0, 0), 0)
                    if rw:
                        self.assertEqual(q.rwlocks[b], {3: -1})
                    else:
                        self.assertEqual(q.mutex[b], 3)

    def test_lock_loop_shared_and_speculative(self):
        # Repeated guest loads and stores inside mutex-protected sections.
        # A speculative execution must keep all lock transitions on the parent.
        for shared, native, n in ((False, False, 4), (True, True, 1000), (True, False, 1000)):
            code = (0xaa1e03f8, 0xaa0003f5, 0xd2800017 | n << 5,
                    0xaa1503e0, 0xd63f0260, 0xf94006b6, 0x910006d6, 0xf90006b6,
                    0xaa1503e0, 0xd63f0280, 0xf10006f7, 0x54ffff01, 0xd65f0300)
            vm = machine(1, 4, code, 0, shared=True, native=True)
            vm.scheduler.parallel = Parallel(4, shared=shared, native=native)
            vm.native_gate.begin_slice()
            vm.scheduler.mutex[DATA] = 1
            vm.scheduler.unlock(DATA)
            vm.uc.reg_write_batch([(X0+19, vm.stubs['_pthread_mutex_lock']),
                                   (X0+20, vm.stubs['_pthread_mutex_unlock'])])
            values, _, stats = join(vm)
            self.assertEqual(values, [0]*4)
            self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+8, 8))[0], 4*n)
            self.assertEqual(vm.events['pthread_mutex_lock'], 4*n)
            self.assertEqual(vm.events['pthread_mutex_unlock'], 4*n)
            self.assertNotIn(DATA, vm.scheduler.mutex)
            if shared:
                self.assertGreater(stats['committedMutexCalls'], 0)
                self.assertEqual(stats['replayedSlices'], 0)
            else:
                self.assertEqual(stats['committedMutexCalls'], 0)

    def test_shared_clock_queries_and_timeval_publication(self):
        import clocks
        if not clocks.counter_scale():
            self.skipTest('requires nanosecond QPC scale')
        # Preserve the caller LR. The guest starts with its own DATA slot in x0.
        for native in (True, False):
            for name in ('mach_absolute_time', 'mach_continuous_time', 'clock_gettime_nsec_np',
                         'gettimeofday', 'clock_gettime'):
                with self.subTest(name=name, native=native):
                    args = ()
                    if name == 'clock_gettime':
                        args = (0xaa0003e1, 0xd2800080)  # x1=slot, x0=CLOCK_MONOTONIC
                    if name == 'clock_gettime_nsec_np':
                        args = (0xd2800120,)  # CLOCK_UPTIME_RAW
                    code = (0xaa1e03f8, *args, 0xd63f0260, 0xd65f0300)
                    vm = workers(4, code, same=False, native=native)
                    vm.uc.reg_write(X0+19, vm.stubs['_'+name])
                    tv = name == 'gettimeofday'
                    stores = tv or name == 'clock_gettime'
                    fast = not stores or vm.native_gate.short_writes
                    clock = clocks.realtime_ns if tv else clocks.uptime_ns
                    start = clock()
                    values, _, report = join(vm)
                    stop = clock()
                    if stores:
                        self.assertEqual(values, [0]*4)
                        values = []
                        for i in range(4):
                            sec, part, canary = struct.unpack('<3Q', vm.uc.mem_read(DATA + i*4096, 24))
                            self.assertEqual(canary, 0)
                            self.assertLess(part, 1_000_000 if tv else 1_000_000_000)
                            values.append(sec*1_000_000_000 + part*(1000 if tv else 1))
                    self.assertTrue(all(start-(999 if tv else 0) <= v <= stop for v in values))
                    self.assertEqual(report['committedClockCalls'], 4*int(fast))
                    self.assertEqual(report['committedTimevalCalls'], 4*int(tv and fast))
                    self.assertEqual(report['committedScalarImports'], 4*int(fast))
                    self.assertEqual(report['sharedFallbacks'], 0)
                    if fast and native:
                        self.assertEqual(report['nativeTraps'], 0)
                    vm.native_gate.collect()
                    self.assertEqual(vm.events[name], 4)
                    self.assertEqual(vm.events['sys.116'], 4 if tv else 0)
                    self.assertEqual(vm.native_gate.clock_calls, 4*int(fast))
                    self.assertEqual(vm.native_gate.math_calls, 0)

    def test_isolated_workers_never_sample_host_time(self):
        vm = workers(2, INC)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        spec = parallel._imports(vm)
        self.assertTrue(spec.clocks)
        thread = vm.scheduler.threads[2]
        worker = spec.worker(thread, vm.scheduler)
        self.assertTrue(all(not worker.entries[i].kind for i in spec.clocks))
        self.assertEqual(worker.calls(), 0)

    def test_ready_peer_after_service_keeps_fifo_and_commits_once(self):
        # First peer must enter the host. A later independent ADD/STR can
        # overlap the caller, without dequeuing the service or repeating it.
        vm = workers(2, INC, 8, same=False)
        s = vm.scheduler
        self.addCleanup(s.parallel.close)
        first, last = s.ready
        first.pc = vm.stubs['_probe']
        vm.uc.reg_write(X0, DATA)
        self.assertTrue(s.parallel.step(s, CODE+512, RETURN, 100_000))
        self.assertEqual(list(s.ready), [first, last])
        self.assertFalse(first.parallel_done)
        self.assertTrue(last.parallel_done)
        self.assertEqual(last.pc, RETURN)
        self.assertEqual(s.parallel.report()['selectedPastHead'], 1)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+4096, 8))[0], 10)
        self.assertFalse(s.parallel.step(s, CODE+512, RETURN, 100_000))
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+4096, 8))[0], 10)
        self.assertEqual(s.parallel.report()['committedSlices'], 2)

    def test_shared_nonprefix_never_falls_back_to_speculation(self):
        vm = workers(2, INC, 2, same=False)
        s = vm.scheduler
        self.addCleanup(s.parallel.close)
        first, last = s.ready
        first.suspensions = 1
        s.parallel.shared.disabled = True
        vm.uc.reg_write(X0, DATA)
        self.assertFalse(s.parallel.step(s, CODE+512, RETURN, 100_000))
        self.assertEqual(s.parallel.report()['sharedFallbacks'], 1)
        self.assertEqual(s.parallel.report()['rounds'], 0)
        self.assertFalse(last.parallel_done)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+4096, 8))[0], 3)

    def test_long_overlap_ignores_short_slices_hint_exits_and_touching_intervals(self):
        vm = workers(4, INC, 3, same=False)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)

        def interval(start, end, blocks=4096, hints=0):
            return SimpleNamespace(start=start, end=end, cpu_ns=0, blocks=blocks, yields=hints)

        p._record([interval(0, 100), interval(100, 200), interval(1, 150, 8), interval(40, 80, hints=1)])
        self.assertEqual((p.busy_ns, p.busy_rounds, p.overlap_ns, p.max_overlap), (0, 0, 149, 3))
        p._record([interval(0, 100), interval(50, 120), interval(60, 90)])
        self.assertEqual((p.busy_ns, p.busy_rounds, p.overlap_ns), (50, 1, 199))
        self.assertEqual(p.width_ns[1:5], [121, 129, 70, 0])
        self.assertEqual(p.large_width_ns[1:5], [270, 20, 30, 0])
        p._record([interval(0, 100), interval(0, 100), interval(0, 100), interval(0, 100)])
        self.assertEqual(p.report()['engineWidthNanoseconds'], [121, 129, 70, 100])
        self.assertEqual(p.report()['largeEngineWidthNanoseconds'], [270, 20, 30, 100])

    def test_short_return_prediction_distinguishes_callers_of_one_stub(self):
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR
        vm = workers(2, INC, 3, same=False)
        q = vm.scheduler
        p = q.parallel
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        pc = vm.stubs['_probe'] + 4
        p.short_starts[CODE+64] = 123
        vm.uc.reg_write_batch([(X0, DATA), (LR, CODE+64)])
        self.assertFalse(p.step(q, pc, RETURN, 100_000))
        self.assertEqual(p.short_skips, 1)
        # Same gate, independent code address. No service is replayed.
        vm.code(1024, 0xd65f0300)  # RET x24, preserving the stub LR
        vm.uc.reg_write_batch([(LR, CODE+1024), (X0+24, RETURN)])
        self.assertTrue(p.step(q, pc, RETURN, 100_000))
        self.assertEqual(vm.events['probe'], 0)
        self.assertEqual(q.ready[0].pc, RETURN)

    def test_short_service_prediction_is_bounded_and_local(self):
        vm = workers(2, INC, 3, same=False)
        s = vm.scheduler
        p = s.parallel
        self.addCleanup(p.close)
        row = SimpleNamespace(blocks=3, imports=SimpleNamespace(trapped=True), fault=None)
        p._sample_start(CODE+512, row)
        self.assertTrue(p._short_start(CODE+512))
        self.assertFalse(p._short_start(CODE+516))
        p.runnable += 128
        self.assertFalse(p._short_start(CODE+512))
        p._sample_start(CODE+512, row)
        row.blocks = 8192
        p._sample_start(CODE+512, row)
        self.assertFalse(p._short_start(CODE+512))

    def test_repeated_wait_backoff_resamples_and_clears_after_work(self):
        vm = workers(2, INC, same=False)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        start, wait = CODE+512, vm.stubs['_probe']
        row = SimpleNamespace(blocks=7, imports=SimpleNamespace(trapped=True), fault=None, pc=wait)
        names = {wait: '_pthread_cond_timedwait', wait+8: '_usleep'}
        for delay in (128, 256, 512, 1024, 2048, 2048):
            p._sample_start(start, row, names)
            self.assertTrue(p._short_start(start))
            p.runnable += delay-1
            self.assertTrue(p._short_start(start))
            p.runnable += 1
            self.assertFalse(p._short_start(start))
        self.assertEqual(p.report()['repeatedWaitBackoffs'], 5)
        row.pc += 8
        p._sample_start(start, row, names)
        self.assertEqual(p.short_starts[start], p.runnable + 128)
        p._sample_start(wait, row, names)
        self.assertNotIn(wait, p.wait_samples)
        row.blocks = 8192
        p._sample_start(start, row, names)
        self.assertFalse(p._short_start(start))
        self.assertNotIn(start, p.wait_samples)

    def test_only_repeated_immediate_unlock_traps_extend_service_delay(self):
        vm = workers(2, INC, same=False)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        start, lock = CODE+512, vm.stubs['_pthread_mutex_unlock']
        row = SimpleNamespace(blocks=4, imports=SimpleNamespace(trapped=True), fault=None, pc=lock)
        for name in ('_pthread_mutex_unlock', '_pthread_rwlock_unlock', '_os_unfair_lock_unlock'):
            names = {lock: name}
            for span in (128, 256, 512, 1024, 1024):
                p._sample_start(start, row, names)
                self.assertEqual(p.short_starts[start], p.runnable + span)
                p.runnable += span
                self.assertFalse(p._short_start(start))
            # A later unlock after real work is not a continuation that
            # always stops at the same service. Clear the learned pattern.
            row.blocks = 64
            p._sample_start(start, row, names)
            self.assertNotIn(start, p.wait_samples)
            self.assertEqual(p.short_starts[start], p.runnable + 128)
            row.blocks = 4
            p._sample_start(lock, row, names)
            self.assertNotIn(lock, p.wait_samples)
        self.assertEqual(p.report()['repeatedUnlockBackoffs'], 12)
        self.assertEqual(p.report()['repeatedWaitBackoffs'], 0)
        # A new address or enough guest work restores normal sampling.
        row.pc += 8
        p._sample_start(start, row, {row.pc: '_pthread_mutex_unlock'})
        self.assertEqual(p.short_starts[start], p.runnable + 128)
        row.blocks = 512
        p._sample_start(start, row, names)
        self.assertNotIn(start, p.wait_samples)
        self.assertFalse(p._short_start(start))

    def test_long_pair_selection_preserves_fifo_and_new_peers(self):
        vm = workers(4, INC, 4, same=False)
        q = vm.scheduler
        q.parallel.close()
        p = q.parallel = Parallel(3, shared=True)
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        first, second, third, fourth = q.ready
        q.main.parallel_blocks = third.parallel_blocks = fourth.parallel_blocks = 8192
        second.parallel_blocks = 40
        # A peer without a prior sample still gets its first opportunity.
        self.assertEqual(first.parallel_blocks, -1)
        vm.uc.reg_write(X0, DATA)
        self.assertTrue(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(list(q.ready), [first, second, third, fourth])
        self.assertEqual([t.parallel_done for t in q.ready], [True, False, True, False])
        self.assertEqual(p.report()['preferredLongPeers'], 1)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+4096, 8))[0], 5)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA+8192, 8))[0], 7)

    def test_submission_avoids_short_peers_without_starving_new_or_ready_work(self):
        from submission_wait import WaitStats
        vm = workers(3, INC, 3, same=False)
        s = vm.scheduler
        p = s.parallel
        self.addCleanup(p.close)
        a, b, c = s.ready
        a.parallel_blocks, b.parallel_blocks = 4095, 4096
        stats = WaitStats()
        self.assertEqual(p.wait_group(s, RETURN, stats), [(b, b.pc), (c, c.pc)])
        self.assertEqual(stats.report()['skippedShortPeers'], 1)
        a.parallel_blocks = 8192
        b.parallel_done = True
        self.assertEqual(p.wait_group(s, RETURN, stats), [(a, a.pc), (c, c.pc)])
        self.assertEqual(list(s.ready), [a, b, c])
        self.assertIsNone(a.context)

    def test_wait_defers_only_stale_views_after_costly_refreshes(self):
        from command_queue import Queue
        from submission_wait import WaitStats
        vm = workers(3, INC, 3, same=False)
        s = vm.scheduler
        self.addCleanup(s.parallel.close)
        a, b, c = s.ready
        for t in s.ready:
            t.parallel_blocks, t.compute_ready = 8192, True
        vm.metal_abi = SimpleNamespace(worker_epoch=12)
        shared = s.parallel.shared
        shared.mappings = ((0, 0, 0),)
        shared.generation = uclib.congeal_generation_v1(vm.uc._uch)
        shared.table_key = (vm.metal_abi, 12)
        shared.fresh = 2
        stats, queue = WaitStats(), Queue(64)
        group = s.parallel.wait_group(s, RETURN, stats)
        self.assertEqual(group, [(a, a.pc), (b, b.pc)])
        stats.feedback(queue, False, 1, 7, 4)
        stats.feedback(queue, False, 2, 8, 5)
        self.assertEqual(stats.limit_refresh(queue, group, shared, vm), group[:1])
        self.assertEqual(stats.limit_refresh(queue, group, shared, vm), group)
        stats.feedback(queue, False, 2, 12, 6)
        vm.metal_abi.worker_epoch += 1
        b.parallel_blocks = -1
        self.assertEqual(stats.limit_refresh(queue, group, shared, vm), group)
        b.parallel_blocks = 8192
        self.assertFalse(stats.limit_refresh(queue, group, shared, vm))
        stats.feedback(queue, False, 8, 11, 7)
        self.assertEqual(stats.limit_refresh(queue, group, shared, vm), group)
        self.assertEqual(stats.report()['deferredColdPeers'], 3)
        self.assertEqual(stats.report()['refreshNanoseconds'], 22)
        self.assertEqual(list(s.ready), [a, b, c])
        self.assertTrue(all(t.context is None and t.compute_ready for t in s.ready))

    def test_submission_uses_warm_views_without_relying_on_them_for_safety(self):
        from submission_wait import WaitStats
        vm = workers(3, INC, 3, same=False)
        s = vm.scheduler
        p = s.parallel
        self.addCleanup(p.close)
        a, b, c = s.ready
        a.parallel_blocks, b.parallel_blocks = 8192, 8192
        b.compute_ready = True
        vm.metal_abi = SimpleNamespace(worker_epoch=3)
        shared = p.shared
        shared.mappings = ((0, 0, 0),)
        shared.generation = uclib.congeal_generation_v1(vm.uc._uch)
        shared.table_key = (vm.metal_abi, 3)
        shared.fresh = 2
        stats = WaitStats()
        self.assertEqual(p.wait_group(s, RETURN, stats), [(a, a.pc), (b, b.pc)])
        vm.metal_abi.worker_epoch += 1
        self.assertEqual(p.wait_group(s, RETURN, stats), [(b, b.pc), (c, c.pc)])
        shared.table_key = (vm.metal_abi, 4)
        vm.uc.mem_map(0x8000000, 4096, 3)
        self.assertEqual(p.wait_group(s, RETURN, stats), [(b, b.pc), (c, c.pc)])
        self.assertEqual(stats.report()['skippedColdPeers'], 2)
        self.assertEqual(list(s.ready), [a, b, c])
        self.assertTrue(all(peer.context is None for peer in s.ready))

    @unittest.skipUnless(hasattr(uclib, 'congeal_generation_hint_v1'), 'requires live map hints')
    def test_live_parent_can_only_predict_warm_lanes(self):
        vm = workers(2, INC, 5)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        shared, spec = p.shared, p._imports(vm)
        vm.metal_abi = SimpleNamespace(worker_epoch=4, buffers={})
        # Read from a running parent like the commit import does. Even
        # matching versions cannot authorize an actual shared group here.
        seen = []
        def observe(cpu, pc, size, _):
            seen.append((shared.warm_lanes(vm), shared.prepare(vm, spec, 2), shared.last_rejection))
        hook = vm.uc.hook_add(u.UC_HOOK_CODE, observe, begin=CODE+64, end=CODE+64)
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertEqual(uclib.congeal_generation_hint_v1(shared.views[1].uc._uch), 0)
        for _ in range(2):
            vm.uc.emu_start(CODE+64, CODE+68)
            if len(seen) == 1:
                vm.uc.mem_map(0x91000, 4096, 3)
        vm.uc.hook_del(hook)
        self.assertEqual(seen, [(1, False, 'generation'), (0, False, 'generation')])
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertEqual(shared.warm_lanes(vm), 1)

    def test_compute_probe_uses_one_interval_only_for_an_available_partner(self):
        from slice_clock import SliceClock
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        vm = workers(2, (0xf1000400, 0x54ffffe1, 0xd65f03c0))
        q = vm.scheduler
        p = q.parallel
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        first, second = q.ready
        first.parallel_blocks = 8192
        second.compute_ready = True
        clock = q.clock or SliceClock(vm.uc)
        entry = CODE + 512
        for waiting, intervals in ((False, 1), (True, 2)):
            second.parallel_done = waiting
            period = 4096 if waiting else 2048
            clock.state.probe_period = period
            clock.state.quiet_target = p.probe_compute(q, q.main, 10_000)
            self.assertEqual(clock.state.quiet_target, intervals)
            read = vm.uc.reg_read
            vm.uc.reg_write(X0, 10000)
            before = clock.blocks
            clock.state.interrupts = vm.native_gate.interrupt_count
            clock.run(vm.uc, entry, RETURN, 1_000_000)
            self.assertEqual((clock.blocks-before, read(X0), read(PC)),
                             (period*intervals, 10001-period*intervals, entry))
            self.assertTrue(clock.state.compute_stop)
            clock.state.interrupts = None
            clock.run(vm.uc, entry, RETURN, 1_000_000)
            self.assertEqual((read(X0), read(PC)), (0, RETURN))
            self.assertEqual(clock.state.period, 4096)
            self.assertEqual(clock.blocks-before, 10002)

    def test_probed_slice_uses_one_long_fallback_after_excluding_pending_services(self):
        vm = workers(3, INC, 3, same=False)
        q = vm.scheduler
        p = q.parallel
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        a, b, c = q.ready
        q.main.compute_ready = True
        a.parallel_blocks = b.parallel_blocks = c.parallel_blocks = 16384
        a.parallel_service, b.pending_return = a.pc, DATA
        vm.uc.reg_write(X0, DATA)
        self.assertTrue(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(list(q.ready), [a, b, c])
        self.assertEqual([peer.parallel_done for peer in q.ready], [False, False, True])
        self.assertEqual((p.long_partners, p.long_matches), (1, 0))

    def test_probed_slices_prefer_confirmed_work_over_shorter_peers(self):
        vm = workers(3, INC, 3, same=False)
        q = vm.scheduler
        p = q.parallel
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        first, second, last = q.ready
        q.main.compute_ready = True
        q.main.parallel_blocks = first.parallel_blocks = last.parallel_blocks = 8192
        vm.uc.reg_write(X0, DATA)
        self.assertFalse(p.step(q, CODE+512, RETURN, 100_000))
        self.assertTrue(q.main.compute_ready)
        last.compute_ready = True
        self.assertTrue(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(list(q.ready), [first, second, last])
        self.assertEqual([t.parallel_done for t in q.ready], [False, False, True])
        self.assertFalse(q.main.compute_ready or last.compute_ready)
        self.assertEqual(p.report()['computeSlices'], 2)

    def test_repeated_hint_backoff_keeps_guest_instructions_and_deadline(self):
        # 4,096 YIELDs with one ADD each on both guests.
        words = (0xd2820001, 0xd503203f, 0x91000400, 0xf1000421, 0x54ffffa1, 0xd65f03c0)
        vm = workers(2, words)
        q = vm.scheduler
        p = q.parallel
        p.shared.mappings = ((0, 0, 0),)
        for t in q.ready:
            t.spin_streak = 2
            t.parallel_spin = True
            self.assertEqual(p.spin_budget(q, t, 100), 32)
        values, _, stats = join(vm)
        self.assertEqual(values, [DATA + 4096]*2)
        self.assertGreater(stats['extendedSpinTurns'], 0)
        self.assertLess(q.hint_yields, 40)
        self.assertEqual(stats['sharedRounds'], 0)

    def test_spin_to_compute_rechecks_busy_code_without_advancing_a_hint_loop(self):
        # Two idle threads execute every YIELD and ADD before going straight
        # into their independent compute loops. No import wakes either one.
        words = (0xd2820001, 0xd503203f, 0x91000400, 0xf1000421, 0x54ffffa1,
                 0xd2a00081, 0x91000400, 0xf1000421, 0x54ffffc1, 0xd65f03c0)
        vm = workers(2, words)
        q = vm.scheduler
        q.parallel.shared.mappings = ((0, 0, 0),)
        for t in q.ready:
            t.parallel_spin, t.spin_streak = True, 2
        values, _, stats = join(vm)
        self.assertEqual(values, [DATA + 4096 + 4*65536]*2)
        self.assertEqual(stats['spinComputeStops'], 2)
        self.assertEqual(stats['spinComputeLongSlices'], 2)
        self.assertGreater(stats['spinComputeBlocks'], 400000)
        self.assertEqual(stats['replayedSlices'], 0)

    def test_compute_service_continues_with_own_return_and_redirect(self):
        # Both guests reach an unhandled call on their private CPU. The
        # continuation belongs to the caller, including a host tail redirect.
        code = (0xaa1e03f8, 0xd2800020, 0xd63f02c0, 0xd65f0300)
        vm = workers(2, code)
        vm.n, vm.tail = 1, True
        s = vm.scheduler
        memory = (ct.c_ubyte*4112)()
        ptr = (ct.addressof(memory)+15) & -16
        vm.uc.mem_map_ptr(0x90000, 4096, 3, ptr)
        entry = dict(address=0x90000, size=4096, handle=1, _worker_storage=(1, None),
                     _worker_mapping=(0x90000, 4096, ptr))
        vm.metal_abi = SimpleNamespace(buffers={2: entry})
        vm.encoder = SimpleNamespace()
        for t in s.ready:
            t.compute_ready = True
        values, _, stats = join(vm)
        self.assertEqual(values, [108, 108])
        self.assertEqual([vm.results[i] for i in (2, 3)], [[1], [1]])
        self.assertEqual(stats['computeServices'], 2)
        self.assertEqual(stats['replayedSlices'], 0)

    def test_wake_continuation_needs_fresh_work_before_group_selection(self):
        vm = workers(3, INC, 3, same=False)
        q = vm.scheduler
        p = q.parallel
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        a, b, c = q.ready
        for t in (q.main, a, b, c):
            t.parallel_blocks = 32000
            t.probe_after_wait = True
        vm.uc.reg_write(X0, DATA+4096)
        self.assertFalse(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(p.wake_turns, 1)
        self.assertEqual(p.probe_compute(q, q.main, 100_000), 2)
        q.main.probe_after_wait = False
        self.assertFalse(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(p.wake_peers, 3)
        self.assertEqual(list(q.ready), [a, b, c])
        self.assertFalse(any(t.parallel_done for t in q.ready))
        a.compute_ready = q.main.compute_ready = True
        a.probe_after_wait = False
        self.assertTrue(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(bytes(vm.uc.mem_read(DATA, 8)), struct.pack('<Q', 4))
        self.assertEqual(bytes(vm.uc.mem_read(DATA+4096, 8)), struct.pack('<Q', 5))
        self.assertEqual([t.parallel_done for t in q.ready], [True, False, False])
        self.assertEqual(list(q.ready), [a, b, c])

    def test_spinners_run_together_only_when_others_can_progress(self):
        vm = workers(2, INC, 3, same=False)
        s = vm.scheduler
        p = s.parallel
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        s.main.parallel_spin = s.ready[-1].parallel_spin = True
        vm.uc.reg_write(X0, DATA)
        self.assertFalse(p.step(s, CODE+512, RETURN, 100_000))
        self.assertEqual(p.report()['skippedSpinSlices'], 1)
        # With no third runnable guest the peers can satisfy each other.
        s.ready.popleft()
        self.assertTrue(p.step(s, CODE+512, RETURN, 100_000))
        self.assertTrue(s.ready[0].parallel_done)
        self.assertEqual(p.report()['committedSlices'], 2)

    def test_partial_pool_drops_spinners_only_after_checking_actual_eligibility(self):
        vm = workers(3, INC, 3, same=False)
        q = vm.scheduler
        q.parallel.close()
        p = q.parallel = Parallel(4, shared=True)
        self.addCleanup(p.close)
        p.shared.mappings = ((0, 0, 0),)
        first, spinner, last = q.ready
        first.pc = vm.stubs['_probe']
        spinner.parallel_spin = q.main.parallel_spin = True
        vm.uc.reg_write(X0, DATA)
        self.assertFalse(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(p.report()['skippedPartialSpins'], 1)
        self.assertEqual(p.report()['committedSlices'], 0)
        q.main.parallel_spin = False
        self.assertTrue(p.step(q, CODE+512, RETURN, 100_000))
        self.assertEqual(p.report()['skippedPartialSpins'], 2)
        self.assertEqual(p.report()['committedSlices'], 2)
        self.assertEqual(list(q.ready), [first, spinner, last])
        self.assertFalse(first.parallel_done or spinner.parallel_done)
        self.assertTrue(last.parallel_done)

    def test_long_pair_can_pass_service_backoff(self):
        vm = workers(2, INC, 3, same=False)
        s = vm.scheduler
        p = s.parallel
        self.addCleanup(p.close)
        p.tiny_groups, p.cooldown = 4, 16
        p.shared.mappings = ((0, 0, 0),)
        s.main.parallel_blocks = s.ready[1].parallel_blocks = 8192
        s.ready[0].parallel_blocks = 32
        vm.uc.reg_write(X0, DATA)
        self.assertTrue(p.step(s, CODE+512, RETURN, 100_000))
        self.assertEqual(p.report()['selectedPastHead'], 1)
        self.assertTrue(s.ready[1].parallel_done)
        self.assertFalse(s.ready[0].parallel_done)
        self.assertLess(s.main.parallel_blocks, 4096)

    def test_concurrent_byref_disposal_keeps_one_final_guest_destructor(self):
        from guest_arena import fixture
        from swift_abi import SwiftABI
        for native in (False, True):
            vm = fixture(True, blocks=True)
            vm.cg = SimpleNamespace(functions=set())
            vm.abi = SimpleNamespace(get=SwiftABI.get.__get__(vm), put=SwiftABI.put.__get__(vm), functions=set())
            q = vm.extension.threads
            q.parallel = Parallel(2, shared=True, native=native)
            self.addCleanup(q.parallel.close)
            cell, source = vm.alloc(64), vm.alloc(24)
            vm.callbacks.byrefs[cell] = 2
            vm.abi.put(source+8, 'Q', cell)
            vm.abi.put(cell+8, 'QI', cell, 0x3000000)
            vm.abi.put(cell+32, 'Q', CODE+128)
            entry = vm.stubs['__Block_object_dispose']
            vm.uc.mem_write(CODE, struct.pack('<II', 0xd63f0260, 0xd65f0300))
            # The destroy helper increments [x0+40] once and returns.
            vm.uc.mem_write(CODE+128, struct.pack('<4I', 0xf9401401, 0x91000421, 0xf9001401, 0xd65f03c0))
            vm.uc.reg_write_batch([(X0, source), (X0+1, 8), (X0+19, entry), (X0+24, RETURN)])
            peer = q.start(CODE, cell)
            peer.initial_args = (8,)
            self.assertTrue(q.parallel.step(q, CODE, RETURN, 1_000_000))
            self.assertEqual(vm.callbacks.byrefs[cell], 1)
            self.assertEqual(q.parallel.report()['committedBlockDisposals'], 1)
            self.assertEqual(vm.events['_Block_object_dispose'], 1)
            self.assertEqual(vm.abi.get(cell+40), 0)
            # Run the actual faulting SVC on the parent. No guest work is replayed.
            self.assertEqual(sum(t.parallel_service == entry for t in (q.main, peer)), 1)
            if peer.parallel_service:
                q.main.context = vm.uc.context_save()
                q.main.pc = RETURN
                q.ready.popleft()
                q.ready.append(q.main)
                vm.uc.context_restore(peer.context)
                q.current = peer
                peer.parallel_done = False
            q.run(entry, RETURN, 1_000_000)
            self.assertFalse(vm.callbacks.byrefs)
            self.assertEqual(vm.events['_Block_object_dispose'], 2)
            self.assertEqual(vm.abi.get(cell+40), 1)

    def test_bulk_copy_in_shared_ram_and_no_partial_write_on_miss(self):
        from guest_arena import fixture
        from runtime import HEAP
        vm = fixture(True, memory=True)
        s = vm.extension.threads
        s.parallel = Parallel(2, shared=True)
        self.addCleanup(s.parallel.close)
        count = 8193
        source, first, second = HEAP+32768, HEAP+65536, HEAP+98304
        data = bytes(i%251 for i in range(count))
        vm.uc.mem_write(source, data)
        vm.uc.mem_write(second, b'Z'*count)
        vm.uc.mem_write(CODE, struct.pack('<II', 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write_batch([(X0, first), (X0+1, source), (X0+2, count),
                               (X0+19, vm.stubs['_memcpy']), (X0+24, RETURN)])
        peer = s.start(CODE, second)
        peer.initial_args = (HEAP+vm.heap_size-4096, count)
        self.assertTrue(s.parallel.step(s, CODE, RETURN, 1_000_000))
        self.assertEqual(vm.uc.mem_read(first, count), data)
        self.assertEqual(vm.uc.mem_read(second, count), b'Z'*count)
        self.assertEqual(vm.uc.reg_read(X0), first)
        self.assertEqual(peer.context.reg_read(X0), second)
        self.assertEqual(peer.parallel_service, vm.stubs['_memcpy'])
        self.assertEqual(s.parallel.report()['committedBulkCalls'], 1)
        self.assertEqual(vm.events['memcpy'], 1)
        self.assertEqual(vm.native_gate.bulk_calls, 1)
        spec = s.parallel._imports(vm)
        self.assertFalse(spec.worker(peer, s).entries[next(iter(spec.bulk))].kind)

    def test_shared_resource_sends_stop_before_final_release(self):
        from guest_arena import pool_fixture, call
        vm = pool_fixture()
        q, gate = vm.extension.threads, vm.native_gate
        retain, release = vm.selectors['retain'], vm.selectors['release']
        texture = vm.obj('MTLTexture', dict(device=1))
        slot = vm.alloc(8)
        vm.objc.store_weak(slot, texture)
        self.assertEqual(call(vm, 'objc_msgSend', texture, retain), texture)
        self.assertEqual(call(vm, 'objc_msgSend', texture, release), 0)
        self.assertEqual(gate.resource_calls, 0)
        # A pending encoder reference must still force a checked call.
        obj = vm.objects[texture]
        obj.slot.pending = 1
        self.assertEqual(call(vm, 'objc_msgSend', texture, retain), texture)
        self.assertEqual(gate.resource_calls, 0)
        obj.slot.pending = 0
        self.assertEqual(call(vm, 'objc_msgSend', texture, retain), texture)
        self.assertEqual(call(vm, 'objc_msgSend', texture, release), 0)
        self.assertEqual(gate.resource_calls, 2)
        self.assertEqual(obj[2], 2)
        q.parallel = Parallel(2, shared=True)
        self.addCleanup(q.parallel.close)
        vm.uc.mem_write(CODE, struct.pack('<2I', 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write_batch([(X0, texture), (X0+1, release), (X0+19, vm.stubs['_objc_msgSend']),
                               (X0+24, RETURN)])
        peer = q.start(CODE, texture)
        peer.initial_args = (release,)
        self.assertTrue(q.parallel.step(q, CODE, RETURN, 1_000_000))
        self.assertEqual(q.parallel.report()['committedResourceSends'], 1)
        self.assertEqual(q.parallel.report()['nativeTraps'], 1)
        self.assertEqual(obj[2], 1)
        self.assertEqual(vm.uc.mem_read(slot, 8), struct.pack('<Q', texture))
        self.assertEqual(sorted([vm.uc.reg_read(X0), peer.context.reg_read(X0)]), [0, texture])
        self.assertEqual(vm.events['objc_msgSend'], 6)
        self.assertEqual(vm.events['msg.retain'], vm.events['msg.release'])
        self.assertEqual(list(vm.last_selectors), ['retain', 'release', 'retain', 'retain', 'release', 'release'])
        self.assertEqual(gate.objc_calls, 6)
        self.assertEqual(gate.resource_calls, 3)
        # The final owner still runs through Darwin.ref and clears weak slots.
        self.assertEqual(vm.dispatch(False, texture, release), 0)
        self.assertNotIn(texture, vm.objects)
        self.assertIsNone(obj.slot)
        self.assertEqual(vm.uc.mem_read(slot, 8), bytes(8))
        gate.invalidate_host_sends()
        self.assertFalse(gate.state.resources)
        self.assertFalse(q.parallel._imports(vm).worker(peer, q, shared=True).state.resources)

    def test_borrowed_texture_links_follow_construction_and_detachment(self):
        from guest_arena import pool_fixture, call
        from metal_abi import MetalABI, TEXTURE_DEFAULTS
        vm = pool_fixture()
        vm.abi.layout, vm.abi.ref_offsets = {}, {}
        q, gate = vm.extension.threads, vm.native_gate
        metal = vm.metal_abi = MetalABI(vm)
        metal.lib = SimpleNamespace(rm_buffer_texture=lambda *a: 11, rm_texture_view=lambda *a: 12,
                                    rm_texture_typed=lambda *a: 13)
        metal._linear_api = lambda: None
        destroyed = []
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=destroyed.append)
        device = vm.obj('MTLDevice', 1)
        buf = vm.obj('MTLBuffer', dict(device=device, length=256, storageMode=0))
        metal.buffers[buf] = dict(handle=2)
        desc = vm.obj('MTLTextureDescriptor', TEXTURE_DEFAULTS.copy())
        root = metal._texture(device, desc, linear=(buf, 0, 4))
        view = metal._texture_view(root, 70, 2, 0, 1, 0, 1)
        plain = metal._texture(device, desc)
        buffer, parent = (vm.objc.sel(name) for name in ('buffer', 'parentTexture'))
        vm.objc._selector_names.update({buffer: 'buffer', parent: 'parentTexture'})
        self.assertEqual(call(vm, 'objc_msgSend', root, buffer), buf)
        self.assertEqual(call(vm, 'objc_msgSend', root, parent), 0)
        self.assertEqual(gate.texture_links, 0)
        self.assertEqual(call(vm, 'objc_msgSend', plain, buffer), 0)
        self.assertEqual(call(vm, 'objc_msgSend', view, parent), root)
        self.assertEqual(gate.texture_links, 2)
        q.parallel = Parallel(2, shared=True)
        self.addCleanup(q.parallel.close)
        vm.uc.mem_write(CODE, struct.pack('<2I', 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write_batch([(X0, view), (X0+1, buffer), (X0+19, vm.stubs['_objc_msgSend']),
                               (X0+24, RETURN)])
        peer = q.start(CODE, view)
        peer.initial_args = (parent,)
        self.assertTrue(q.parallel.step(q, CODE, RETURN, 1_000_000))
        self.assertEqual((vm.uc.reg_read(X0), peer.context.reg_read(X0)), (buf, root))
        self.assertEqual(q.parallel.report()['committedTextureLinks'], 2)
        self.assertEqual(q.parallel.report()['committedResourceSends'], 0)
        self.assertEqual(q.parallel.report()['nativeTraps'], 0)
        self.assertEqual(vm.events['msg.buffer'], vm.events['msg.parentTexture'])
        self.assertEqual(gate.texture_links, 4)
        self.assertEqual((vm.objects[buf][2], vm.objects[root][2]), (2, 2))
        slot = vm.objects[view].slot
        vm.ref(root, -1)
        self.assertEqual(vm.objects[root][2], 1)
        vm.ref(view, -1)
        self.assertEqual(destroyed, [12, 11])
        self.assertEqual((slot.token, slot.texture_buffer, slot.texture_parent), (0, 0, 0))
        self.assertEqual(vm.objects[buf][2], 1)
        self.assertNotIn(root, vm.objects)

    def test_texture_dimensions_follow_the_live_view_across_worker_lanes(self):
        from guest_arena import pool_fixture, call
        from metal_abi import MetalABI, TEXTURE_DEFAULTS
        vm = pool_fixture()
        vm.abi.layout, vm.abi.ref_offsets = {}, {}
        q, gate = vm.extension.threads, vm.native_gate
        metal = vm.metal_abi = MetalABI(vm)
        metal.lib = SimpleNamespace(rm_texture_view=lambda *args: 12, rm_texture_typed=lambda *args: 13)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda _: None)
        device = vm.obj('MTLDevice', 1)
        data = dict(TEXTURE_DEFAULTS, width=128, height=32, mipmapLevelCount=4)
        desc = vm.obj('MTLTextureDescriptor', data)
        root = metal._texture(device, desc)
        view = metal._texture_view(root, 71, 2, 2, 1, 0, 1)
        selectors = [vm.objc.sel(name) for name in ('width', 'height', 'pixelFormat')]
        vm.objc._selector_names.update(zip(selectors, ('width', 'height', 'pixelFormat')))
        self.assertEqual([call(vm, 'objc_msgSend', root, sel) for sel in selectors], [128, 32, 70])
        vm.uc.mem_write(CODE, struct.pack('<2I', 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write_batch([(X0, view), (X0+1, selectors[0]), (X0+19, vm.stubs['_objc_msgSend']),
                               (X0+24, RETURN)])
        q.parallel = Parallel(3, shared=True)
        self.addCleanup(q.parallel.close)
        peers = [q.start(CODE, view) for _ in range(2)]
        for peer, sel in zip(peers, selectors[1:]):
            peer.initial_args = (sel,)
        self.assertTrue(q.parallel.step(q, CODE, RETURN, 1_000_000))
        self.assertEqual([vm.uc.reg_read(X0), *(peer.context.reg_read(X0) for peer in peers)], [32, 8, 71])
        report = q.parallel.report()
        self.assertEqual((report['committedTextureQueries'], report['committedStorageQueries'],
                          report['committedResourceSends'], report['nativeTraps']), (3, 0, 0, 0))
        self.assertEqual(list(vm.last_selectors)[-3:], ['width', 'height', 'pixelFormat'])
        slot = vm.objects[view].slot
        self.assertTrue(slot.storage_info)
        vm.objects[view][1] = dict(vm.objects[view][1], width=2)
        self.assertEqual((slot.texture_buffer, slot.storage_info), (0, 0))
        self.assertEqual(call(vm, 'objc_msgSend', view, selectors[0]), 2)
        vm.ref(view, -1)
        self.assertFalse(slot.token)

    def test_buffer_getters_only_publish_live_guest_mapping_and_exact_length(self):
        from guest_arena import pool_fixture, call
        from metal_abi import MetalABI
        vm = pool_fixture()
        vm.abi.layout, vm.abi.ref_offsets, vm.trace = {}, {}, []
        q, gate = vm.extension.threads, vm.native_gate
        metal = vm.metal_abi = MetalABI(vm)
        memory = (ct.c_ubyte*(metal.page_size+16))()
        host = (ct.addressof(memory)+15) & -16
        maps, locations = [], []
        metal.lib = SimpleNamespace(rm_buffer=lambda *a: 13, rm_buffer_device_local=lambda h: locations.append(h) or False,
                                    rm_contents=lambda h: maps.append(h) or host)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda _: None)
        device = vm.obj('MTLDevice', 1)
        buf = metal._buffer(device, 77, 0)
        private = metal._buffer(device, 9, 32)
        slot = vm.objects[buf].slot
        contents, length = (vm.objc.sel(name) for name in ('contents', 'length'))
        vm.objc._selector_names.update({contents: 'contents', length: 'length'})
        self.assertEqual((slot.device, slot.length, slot.binding_epoch), (device, 77, 0))
        self.assertEqual(slot.guest_address, 0)
        addr = call(vm, 'objc_msgSend', buf, contents)
        self.assertNotEqual(addr, host)
        self.assertEqual(slot.guest_address, addr)
        self.assertEqual(call(vm, 'objc_msgSend', buf, length), 77)
        self.assertEqual(call(vm, 'objc_msgSend', private, contents), 0)
        self.assertEqual(gate.storage_queries, 0)
        vm.uc.mem_write(CODE, struct.pack('<2I', 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write_batch([(X0, buf), (X0+1, contents), (X0+19, vm.stubs['_objc_msgSend']),
                               (X0+24, RETURN)])
        q.parallel = Parallel(2, shared=True)
        self.addCleanup(q.parallel.close)
        peer = q.start(CODE, buf)
        peer.initial_args = (length,)
        self.assertTrue(q.parallel.step(q, CODE, RETURN, 200_000))
        self.assertEqual((vm.uc.reg_read(X0), peer.context.reg_read(X0)), (addr, 77))
        self.assertEqual(q.parallel.report()['committedStorageQueries'], 2)
        self.assertEqual((maps, locations), ([13], [13]))
        vm.ref(buf, -1)
        self.assertEqual((slot.token, slot.guest_address, slot.guest_length), (0, 0, 0))
        self.assertEqual((slot.device, slot.length, slot.binding_epoch), (0, 0, 0))
        with self.assertRaises(u.UcError):
            vm.uc.mem_read(addr, 1)

    def test_buffer_storage_getters_require_live_constructor_metadata(self):
        from guest_arena import pool_fixture, call
        from metal_abi import MetalABI
        vm = pool_fixture()
        vm.abi.layout, vm.abi.ref_offsets, vm.trace = {}, {}, []
        q, gate = vm.extension.threads, vm.native_gate
        metal = vm.metal_abi = MetalABI(vm)
        destroyed = []
        def requirements(device, length, options, out):
            out[:] = 4096, 256
            return 1
        metal.lib = SimpleNamespace(rm_private_heap=lambda *args: 11, rm_heap_buffer=lambda *args: 12,
                                    rm_buffer=lambda *args: 13, rm_buffer_requirements=requirements)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=destroyed.append)
        device = vm.obj('MTLDevice', 1)
        desc = vm.obj('MTLHeapDescriptor', dict(size=32768, type=1, storageMode=2,
                                                 cpuCacheMode=0, hazardTrackingMode=0))
        heap = metal.send(device, 'newHeapWithDescriptor:', (desc,))
        buf = metal.send(heap, 'newBufferWithLength:options:offset:', (77, 32, 256))
        plain = metal._buffer(device, 64, 0)
        selectors = {name: vm.objc.sel(name) for name in ('heap', 'storageMode', 'size')}
        vm.objc._selector_names.update({sel: name for name, sel in selectors.items()})
        def send(ptr, name):
            return call(vm, 'objc_msgSend', ptr, selectors[name])
        self.assertEqual((send(buf, 'heap'), send(buf, 'storageMode'), send(heap, 'size')), (heap, 2, 32768))
        self.assertEqual(gate.storage_queries, 0)
        self.assertEqual((send(plain, 'heap'), send(plain, 'storageMode')), (0, 0))
        self.assertEqual(gate.storage_queries, 2)
        # An object created outside the constructor must still take the normal path.
        unknown = vm.obj('MTLBuffer', dict(heap=0))
        self.assertEqual(send(unknown, 'heap'), 0)
        self.assertEqual(gate.storage_queries, 2)
        vm.uc.mem_write(CODE, struct.pack('<2I', 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write_batch([(X0, buf), (X0+1, selectors['heap']), (X0+19, vm.stubs['_objc_msgSend']),
                               (X0+24, RETURN)])
        q.parallel = Parallel(3, shared=True)
        self.addCleanup(q.parallel.close)
        buf_peer, heap_peer = q.start(CODE, buf), q.start(CODE, heap)
        buf_peer.initial_args = (selectors['storageMode'],)
        heap_peer.initial_args = (selectors['size'],)
        self.assertTrue(q.parallel.step(q, CODE, RETURN, 200_000))
        self.assertEqual((vm.uc.reg_read(X0), buf_peer.context.reg_read(X0),
                          heap_peer.context.reg_read(X0)), (heap, 2, 32768))
        self.assertEqual(list(vm.last_selectors)[-3:], ['heap', 'storageMode', 'size'])
        stats = q.parallel.report()
        self.assertEqual((stats['committedStorageQueries'], stats['committedTextureLinks'],
                          stats['committedResourceSends'], stats['nativeTraps']), (3, 0, 0, 0))
        self.assertEqual(gate.storage_queries, 5)
        self.assertEqual(vm.objects[heap][2], 2)
        slots = [vm.objects[p].slot for p in (buf, heap, plain)]
        vm.objects[plain][1] = dict(vm.objects[plain][1])
        self.assertFalse(slots[2].storage_info)
        vm.ref(heap, -1)
        vm.ref(buf, -1)
        self.assertEqual(destroyed, [12, 11])
        self.assertTrue(all(not slot.storage_info for slot in slots))

    def test_placement_reuses_only_a_matching_device_query(self):
        from guest_arena import pool_fixture, call
        from metal_abi import MetalABI
        from native_gate import HEAP_QUERY
        vm = pool_fixture()
        vm.abi.layout, vm.abi.ref_offsets, vm.trace = {}, {}, []
        metal = vm.metal_abi = MetalABI(vm)
        calls = []
        def requirements(device, length, options, out):
            calls.append((device, length, options))
            out[:] = length, 256
            return 1
        metal.lib = SimpleNamespace(rm_shared_heap=lambda *_: 11, rm_heap_buffer=lambda *_: 12,
                                    rm_buffer_requirements=requirements)
        vm.metal = SimpleNamespace(checked=lambda p: p)
        device = vm.obj('MTLDevice', 1)
        desc = vm.obj('MTLHeapDescriptor', dict(size=32768, type=1, storageMode=0,
                                                 cpuCacheMode=0, hazardTrackingMode=0))
        heap = metal.send(device, 'newHeapWithDescriptor:', (desc,))
        selector = vm.objc.sel(HEAP_QUERY)
        vm.objc._selector_names[selector] = HEAP_QUERY
        vm.uc.reg_write_batch([(X0+2, 77), (X0+3, 0)])
        vm.kit.message = lambda *_: self.fail('unrelated framework probe')
        page = metal.page_size
        self.assertEqual(call(vm, 'objc_msgSend', device, selector), page)
        def place(n, flags, offset):
            return vm.dispatch(False, heap, 'newBufferWithLength:options:offset:', n, flags, offset)
        ptr = place(77, 0, page)
        self.assertEqual(vm.handle(ptr, 'MTLBuffer')['allocatedSize'], page)
        self.assertEqual(metal.reused_requirements, 1)
        self.assertEqual(calls, [(1, 77, 0)])
        self.assertFalse(place(77, 0, 32768))
        with self.assertRaisesRegex(ValueError, 'unaligned'):
            place(77, 0, 256)
        self.assertIsNone(vm.native_gate.placement_requirements(vm.obj('MTLDevice', 2), 77, 0))
        self.assertTrue(place(77, 256, 2*page))
        self.assertTrue(place(78, 0, 3*page))
        vm.native_gate.invalidate_host_sends()
        self.assertTrue(place(77, 0, 4*page))
        self.assertEqual(calls[1:], [(1, 77, 256), (1, 78, 0), (1, 77, 0)])

    def test_checked_heap_query_returns_both_registers_and_private_counts(self):
        from guest_arena import pool_fixture
        from metal_abi import MetalABI
        from native_gate import HEAP_QUERY

        vm = pool_fixture()
        s, gate = vm.extension.threads, vm.native_gate
        selector = vm.objc.sel(HEAP_QUERY)
        vm.objc._selector_names[selector] = HEAP_QUERY
        device = vm.obj('MTLDevice', 123)
        backend = []

        def requirements(handle, length, options, out):
            backend.append((handle, length, options))
            out[0], out[1] = length+11, 128
            return 1

        metal = vm.metal_abi = MetalABI.__new__(MetalABI)
        metal.vm, metal.page_size, metal.buffers = vm, 4096, {}
        metal.lib = SimpleNamespace(rm_buffer_requirements=requirements)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda p: None)
        # MOV x0..x3,x19..x22, BLR x25, RET x24
        code = (0xaa1303e0, 0xaa1403e1, 0xaa1503e2, 0xaa1603e3, 0xd63f0320, 0xd65f0300)
        vm.uc.mem_write(CODE, struct.pack('<6I', *code))
        for i, value in enumerate((device, selector, 4000, 0, 0, RETURN, vm.stubs['_objc_msgSend'])):
            vm.uc.reg_write(X0+19+i, value)

        def send(length, options, pair):
            vm.uc.reg_write(X0+21, length)
            vm.uc.reg_write(X0+22, options)
            s.run(CODE, RETURN, 1_000_000)
            self.assertEqual((vm.uc.reg_read(X0), vm.uc.reg_read(X0+1)), pair)

        send(4000, 0, (4096, 4096))
        send(4000, 0, (4096, 4096))
        send(4000, 32, (4011, 128))
        send(4001, 32, (4012, 128))
        self.assertEqual(gate.heap_hits, 1)
        self.assertEqual(len(backend), 3)
        # Invalidation affects both the parent and an existing worker table.
        gate.invalidate_host_sends()
        send(4001, 32, (4012, 128))
        self.assertEqual(len(backend), 4)
        s.parallel = Parallel(2, shared=True)
        self.addCleanup(s.parallel.close)
        peer = s.start(CODE, 0)
        self.assertTrue(s.parallel.step(s, CODE, RETURN, 1_000_000))
        for cpu in (vm.uc, peer.context):
            self.assertEqual((cpu.reg_read(X0), cpu.reg_read(X0+1)), (4012, 128))
        self.assertEqual(s.parallel.report()['committedHeapQueries'], 2)
        self.assertEqual(gate.heap_hits, 3)
        self.assertEqual(len(backend), 4)
        self.assertEqual(vm.events['objc_msgSend'], 7)
        self.assertEqual(vm.events['msg.' + HEAP_QUERY], 7)
        self.assertEqual(list(vm.last_selectors), [HEAP_QUERY]*7)
        spec = s.parallel._imports(vm)
        self.assertFalse(spec.worker(peer, s).state.heap)
        vm.ref(device, -1)
        self.assertFalse(gate.state.heap)
        self.assertFalse(spec.worker(peer, s, shared=True).state.heap)

    def test_heap_reservations_share_limits_and_publish_after_join(self):
        from guest_arena import pool_fixture, call
        from metal_abi import MetalABI
        from native_gate import HEAP_QUERY, PLACE_BUFFER
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        import threading

        for case in ('valid', 'address', 'properties', 'bytes', 'handles', 'unaligned', 'invalidate'):
            with self.subTest(case=case):
                vm = pool_fixture()
                vm.abi.layout, vm.abi.ref_offsets, vm.trace = {}, {}, []
                s, gate = vm.extension.threads, vm.native_gate
                vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda p: None)
                metal = vm.metal_abi = MetalABI(vm)
                device = vm.obj('MTLDevice', 12)
                cpu = case == 'address'
                mode = 0 if cpu else 2
                opts = (mode << 4) | 512
                page = metal.page_size
                desc = dict(device=device, size=page*8, type=1, storageMode=mode, cpuCacheMode=0, ranges={})
                heap = vm.obj('MTLHeap', desc)
                metal.heaps[heap] = 23
                gate.publish_storage(heap)
                handles = []
                def requirements(handle, n, options, out):
                    out[:] = n, 128
                    return 1
                def allocate(handle, off, n):
                    handles.append((threading.get_ident(), handle, off, n))
                    return len(handles)+30
                metal.lib = SimpleNamespace(rm_buffer_requirements=requirements, rm_heap_buffer=allocate)
                q, place, contents = (vm.objc.sel(k) for k in (HEAP_QUERY, PLACE_BUFFER, 'contents'))
                vm.objc._selector_names.update({q: HEAP_QUERY, place: PLACE_BUFFER, contents: 'contents'})
                vm.uc.reg_write_batch([(X0+2, 128), (X0+3, opts), (X0+4, 0)])
                call(vm, 'objc_msgSend', device, q)
                seed = call(vm, 'objc_msgSend', heap, place)
                self.assertEqual(gate.placement_selector, place)
                if case == 'properties':
                    selectors = []
                    for name, expected in (('heap', heap), ('storageMode', mode), ('length', 128)):
                        selector = vm.objc.sel(name)
                        vm.objc._selector_names[selector] = name
                        self.assertEqual(call(vm, 'objc_msgSend', seed, selector), expected)
                        selectors.append(selector)
                    vm.uc.reg_write_batch([(X0+12+i, x) for i, x in enumerate(selectors)])
                vm.ref(seed, -1)
                if case == 'bytes':
                    metal.buffer_limit = page
                if case == 'handles':
                    metal.buffer_handle_limit = 1
                if case == 'invalidate':
                    gate.invalidate_host_sends()
                # Both engines send newBuffer at the offset in X0.
                # A shared buffer still traps at its first contents request.
                words = [0xaa0003e4, 0xaa1303e0, 0xaa1403e1, 0xaa1503e2, 0xaa1603e3, 0xd63f0320]
                if cpu:
                    words.extend((0xaa1703e1, 0xd63f0320))
                if case == 'properties':
                    words.append(0xaa0003ef)  # preserve the new buffer
                    for i in range(3):
                        words.extend((0xaa0f03e0, 0xaa0c03e1 + (i << 16), 0xd63f0320, 0xaa0003e8+i))
                    words.append(0xaa0f03e0)
                words.append(0xd65f0300)
                vm.uc.mem_write(CODE, struct.pack('<%dI' % len(words), *words))
                vm.uc.reg_write_batch([(X0+19+i, x) for i, x in enumerate((
                    heap, place, 128, opts, contents, RETURN, vm.stubs['_objc_msgSend']))])
                vm.uc.reg_write(X0, page)
                s.parallel = Parallel(2, shared=True)
                self.addCleanup(s.parallel.close)
                peer = s.start(CODE, page*2 + int(case == 'unaligned'))
                self.assertTrue(s.parallel.step(s, CODE, RETURN, 1_000_000))
                count = 0 if case == 'invalidate' else 2 if case in ('valid', 'address', 'properties') else 1
                self.assertEqual(s.parallel.report()['committedHeapPlacements'], count)
                self.assertEqual(vm.events['msg.'+PLACE_BUFFER], count + 1)
                self.assertEqual(len(handles), count+1)
                self.assertTrue(all(h[0] == threading.get_ident() for h in handles))
                self.assertEqual(metal.buffer_bytes, page*count)
                self.assertEqual(vm.objects[heap][2], 1+count)
                self.assertEqual(len(desc['ranges']), count)
                for ctx in (vm.uc, peer.context):
                    p = ctx.reg_read(X0)
                    if case == 'properties':
                        self.assertEqual([ctx.reg_read(X0+i) for i in (8, 9, 10)], [heap, mode, 128])
                        self.assertEqual(list(vm.last_selectors)[-4:], [PLACE_BUFFER, 'heap', 'storageMode', 'length'])
                    if p == heap or cpu:
                        self.assertEqual(ctx.reg_read(PC), vm.stubs['_objc_msgSend'])
                        self.assertEqual(ctx.reg_read(X0+1), contents if cpu else place)
                    if p != heap:
                        self.assertEqual(vm.sizes[p], 32)
                        self.assertEqual(vm.handle(p, 'MTLBuffer')['length'], 128)
                        self.assertEqual(metal.buffers[p]['address'], 0)
                        vm.ref(p, -1)
                self.assertFalse(desc['ranges'] or metal.buffers or metal.buffer_bytes)

    def test_render_pass_workers_claim_attachments_and_invalidate_replacements(self):
        from encoder_abi import EncoderABI, PASS
        from guest_arena import pool_fixture, call
        from native_gate import ATTACHMENT_OPS, PASS_SLOTS

        vm = pool_fixture()
        vm.encoder = EncoderABI(vm)
        s = vm.extension.threads
        selectors = {name: vm.objc.sel(name) for name in ATTACHMENT_OPS + ('setObject:atIndexedSubscript:',)}
        vm.objc._selector_names.update({p: name for name, p in selectors.items()})

        def send(ptr, name, a=0, b=0):
            vm.uc.reg_write_batch([(X0+2, a), (X0+3, b)])
            return call(vm, 'objc_msgSend', ptr, selectors[name])

        root = vm.encoder._pass(vm.obj(PASS))
        colors = send(root, 'colorAttachments')
        child = send(colors, 'objectAtIndexedSubscript:', 3)
        self.assertEqual(send(child, 'setLoadAction:', 2), 0)
        self.assertEqual(send(child, 'loadAction'), 2)
        self.assertEqual(vm.native_gate.pass_calls, 1)
        # Both lanes walk the pass and array, then attempt to write the same
        # child. Exactly one lane may finish. The other still owns its SVC.
        vm.uc.reg_write_batch([(X0+19+i, x) for i, x in enumerate((
            root, selectors['colorAttachments'], selectors['objectAtIndexedSubscript:'],
            selectors['setLoadAction:'], selectors['loadAction'], RETURN, vm.stubs['_objc_msgSend']))])
        send_reg = 0xd63f0320
        code = [0xaa1303e0, 0xaa1403e1, send_reg, 0xaa1503e1, 0xd2800062, send_reg,
                0xaa0003fa, 0xaa1603e1, 0xd2800022, send_reg, 0xaa1a03e0, 0xaa1703e1, send_reg, 0xd65f0300]
        vm.uc.mem_write(CODE+512, struct.pack('<%dI' % len(code), *code))
        s.parallel = Parallel(2, shared=True)
        self.addCleanup(s.parallel.close)
        peer = s.start(CODE+512, 0)
        before = vm.events['objc_msgSend']
        self.assertTrue(s.parallel.step(s, CODE+512, RETURN, 1_000_000))
        self.assertEqual(sorted(cpu.reg_read(X0) for cpu in (peer.context, vm.uc)), [1, child])
        self.assertEqual(s.parallel.report()['committedPassSends'], 6)
        self.assertEqual(vm.events['objc_msgSend'] - before, 6)
        self.assertEqual(vm.objects[child][1]['loadAction'], 1)
        slot = vm.native_gate.pass_table.slots[(child >> 4) & (PASS_SLOTS-1)]
        self.assertEqual((slot.token, slot.lane), (child, 0))
        # Host-side replacement releases the old child. A later indexed
        # lookup must materialize a fresh, default attachment.
        self.assertEqual(vm.encoder.send(colors, 'setObject:atIndexedSubscript:', (0, 3)), 0)
        self.assertFalse(slot.token)
        self.assertNotIn(child, vm.objects)
        self.assertNotEqual(vm.encoder.send(colors, 'objectAtIndexedSubscript:', (3,)), child)
        self.assertFalse(vm.native_gate.pass_table.slots[(colors >> 4) & (PASS_SLOTS-1)].token)

    def test_worker_pass_extents_serialize_mutations_and_keep_attachment_ownership(self):
        from encoder_abi import EncoderABI, PASS
        from guest_arena import pool_fixture, call
        from native_gate import PASS_SETTERS

        vm = pool_fixture()
        vm.encoder = EncoderABI(vm)
        s = vm.extension.threads
        sels = [vm.objc.sel(k) for k in PASS_SETTERS]
        vm.objc._selector_names.update(zip(sels, PASS_SETTERS))
        root = vm.encoder._pass(vm.obj(PASS))
        data = vm.objects[root][1]
        def send(i, value):
            vm.uc.reg_write(X0+2, value)
            self.assertEqual(call(vm, 'objc_msgSend', root, sels[i]), 0)

        send(0, 960)
        send(1, 540)
        send(2, 7)
        send(3, 4)
        send(4, 0)
        self.assertEqual(vm.native_gate.pass_calls, 4)
        self.assertEqual([data[k] for k in ('renderTargetWidth', 'renderTargetHeight',
                                            'renderTargetArrayLength', 'defaultRasterSampleCount')],
                         [960, 540, 7, 4])
        buf = vm.obj('MTLBuffer', {})
        send(4, buf)
        self.assertEqual(vm.objects[buf][2], 2)
        send(4, buf)
        self.assertEqual(vm.native_gate.pass_calls, 5)
        send(4, 0)
        self.assertEqual((vm.objects[buf][2], data['visibilityResultBuffer']), (1, 0))
        self.assertEqual(vm.native_gate.pass_calls, 5)
        self.assertEqual(list(vm.last_selectors)[-4:], [PASS_SETTERS[-1]]*4)

        # Both lanes update the same pass width. The winner must stop
        # before a following out-of-range height. Both SVCs stay intact.
        vm.uc.reg_write_batch([(X0+19+i, v) for i, v in enumerate((
            root, sels[0], sels[1], 123, 8193, RETURN, vm.stubs['_objc_msgSend']))])
        words = (0xaa1303e0, 0xaa1403e1, 0xaa1603e2, 0xd63f0320,
                 0xaa1303e0, 0xaa1503e1, 0xaa1703e2, 0xd63f0320, 0xd65f0300)
        vm.uc.mem_write(CODE+512, struct.pack('<9I', *words))
        s.parallel = Parallel(2, shared=True)
        self.addCleanup(s.parallel.close)
        peer = s.start(CODE+512, 0)
        self.assertTrue(s.parallel.step(s, CODE+512, RETURN, 1_000_000))
        self.assertEqual(sorted(cpu.reg_read(X0+2) for cpu in (peer.context, vm.uc)), [123, 8193])
        self.assertEqual(s.parallel.report()['committedPassSends'], 1)
        self.assertEqual((data['renderTargetWidth'], data['renderTargetHeight']), (123, 540))
        self.assertEqual(vm.objects[root].pass_slot.lane, 0)

    def test_worker_keeps_metal_messages_in_pool_order(self):
        from guest_arena import pool_fixture, call, pools
        from native_gate import HEAP_QUERY, POOL_ROWS
        from metal_abi import MetalABI
        from shared_workers import Outcome

        vm = pool_fixture()
        s = vm.extension.threads
        device = vm.obj('MTLDevice', 123)
        texture = vm.obj('MTLTexture', dict(device=1))
        retain, release = vm.selectors['retain'], vm.selectors['release']
        selector = vm.objc.sel(HEAP_QUERY)
        vm.objc._selector_names[selector] = HEAP_QUERY
        backend = []

        def requirements(handle, length, options, out):
            backend.append((handle, length, options))
            out[0], out[1] = length+11, 128
            return 1

        metal = vm.metal_abi = MetalABI.__new__(MetalABI)
        metal.vm, metal.page_size, metal.buffers = vm, 4096, {}
        metal.lib = SimpleNamespace(rm_buffer_requirements=requirements)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda p: None)
        vm.uc.reg_write_batch([(X0+2, 4001), (X0+3, 32)])
        self.assertEqual(call(vm, 'objc_msgSend', device, selector), 4012)
        self.assertEqual(call(vm, 'objc_msgSend', texture, retain), texture)
        self.assertEqual(call(vm, 'objc_msgSend', texture, release), 0)
        pools(vm, 1)
        before = vm.events['objc_msgSend']
        # x19..22, x24 and x25 still hold the pool fixture's constants.
        # x28 saves the open pool. Return the cached pair in x0 and x1.
        send = 0xd63f0320
        query = [0xaa1a03e0, 0xaa1b03e1, 0xd281f422, 0xd2800403, send]
        code = ([0xaa1303e0, 0xaa1403e1, send, 0xaa1503e1, send, 0xaa0003fc]
                + query + [0xaa1703e0, 0xaa1103e1, send, 0xaa1703e0, 0xaa1603e1, send,
                           0xaa1c03e0, 0xaa1603e1, send] + query + [0xd65f0300])
        vm.uc.reg_write_batch([(X0+17, retain), (X0+23, texture), (X0+26, device), (X0+27, selector)])
        vm.uc.mem_write(CODE+512, struct.pack('<%dI' % len(code), *code))
        s.parallel = Parallel(2, shared=True)
        self.addCleanup(s.parallel.close)
        peer = s.start(CODE+512, 0)
        self.assertTrue(s.parallel.step(s, CODE+512, RETURN, 1_000_000))
        for cpu in (vm.uc, peer.context):
            self.assertEqual((cpu.reg_read(X0), cpu.reg_read(X0+1)), (4012, 128))
        self.assertFalse(vm.pools or peer.pools)
        self.assertEqual(vm.objects[texture][2], 1)
        self.assertEqual(len(backend), 1)
        stats = s.parallel.report()
        self.assertEqual(stats['nativeTraps'], 0)
        self.assertEqual(stats['committedPoolImports'], 6)
        self.assertEqual(stats['committedHeapQueries'], 4)
        self.assertEqual(stats['committedResourceSends'], 4)
        self.assertEqual(stats['committedScalarImports'], 14)
        self.assertEqual(vm.events['objc_msgSend'] - before, 14)
        expected = ['alloc', 'init', HEAP_QUERY, 'retain', 'release', 'release', HEAP_QUERY]*2
        self.assertEqual(list(vm.last_selectors)[-14:], expected)
        self.assertEqual([i.split()[1] for i in list(vm.recent)[-14:]], expected)
        # The order log must fill before a release or retain takes effect.
        # Force a full log on just the first worker in the next group.
        spec = s.parallel._imports(vm)
        dispatch = spec.worker(peer, s, shared=True)
        dispatch.pools.used = 3*POOL_ROWS
        view = s.parallel.shared.views[0]
        ctx = vm.uc.context_save()
        # Begin precisely at the retain pair. Only this lane has a full log.
        other = spec.worker(s.main, s, shared=True)
        req = [(view, ctx, CODE+512+4*11, None, dispatch, None),
               (s.parallel.shared.views[1], vm.uc.context_save(), CODE+512+4*20, None, other, None)]
        first, second = s.parallel.shared.pool.run(req, RETURN, 100_000, Outcome)
        self.assertTrue(first.imports.trapped)
        self.assertEqual(first.pc, vm.stubs['_objc_msgSend'])
        self.assertEqual(vm.objects[texture][2], 1)
        self.assertEqual(first.imports.state.resource_count, 0)
        self.assertFalse(second.imports.trapped)

    def test_worker_uptime_read_inside_autorelease_pool(self):
        import clocks
        from guest_arena import pool_fixture
        if not clocks.counter_scale():
            self.skipTest('uptime counter scale unavailable')
        vm = pool_fixture()
        q = vm.extension.threads
        q.parallel = Parallel(2, shared=True)
        self.addCleanup(q.parallel.close)
        # Save the pool, read time, pop the original pool, return the clock.
        code = (0xd63f0260, 0xaa0003f6, 0xd63f0280, 0xaa0003f7,
                0xaa1603e0, 0xd63f02a0, 0xaa1703e0, 0xd65f0300)
        vm.uc.mem_write(CODE, struct.pack('<8I', *code))
        vm.uc.reg_write_batch([(X0+19, vm.stubs['_objc_autoreleasePoolPush']),
                               (X0+20, vm.stubs['_mach_absolute_time']),
                               (X0+21, vm.stubs['_objc_autoreleasePoolPop']), (X0+24, RETURN)])
        peer = q.start(CODE, 0)
        start = clocks.uptime_ns()
        self.assertTrue(q.parallel.step(q, CODE, RETURN, 100_000))
        end = clocks.uptime_ns()
        for context in (vm.uc, peer.context):
            self.assertTrue(start <= context.reg_read(X0) <= end)
        stats = q.parallel.report()
        self.assertEqual(stats['committedPoolImports'], 4)
        self.assertEqual(stats['committedClockCalls'], 2)
        self.assertEqual(stats['nativeTraps'], 0)
        self.assertEqual(vm.events['mach_absolute_time'], 2)
        self.assertFalse(vm.pools or peer.pools)

    def test_parent_render_batches_cross_only_empty_autorelease_pools(self):
        from guest_arena import pool_fixture, pools
        from encoder_abi import EncoderABI, ENC, CMD
        from metal_abi import MetalABI

        for empty in (True, False):
            vm = pool_fixture()
            vm.encoder = enc = EncoderABI(vm)
            vm.abi.layout, vm.abi.ref_offsets = {}, {}
            gate = vm.native_gate
            metal = vm.metal_abi = MetalABI(vm)
            buf = vm.obj('MTLBuffer', dict(device=1, length=113, storageMode=0))
            metal.buffers[buf] = dict(handle=42)
            gate.publish_storage(buf)
            name = 'setVertexBuffer:offset:atIndex:'
            bind = vm.objc.sel(name)
            vm.objc._selector_names[bind] = name
            state = dict(device=1, pipeline=0, status=0, retainedReferences=0, data=[], records=[],
                         draws=[], buffers={}, textures={}, samplers={}, uniforms={})
            cmd = vm.obj(CMD, state)
            receiver = state['encoder'] = vm.obj(ENC, cmd)
            enc.active[cmd], enc.borrowed[cmd] = set(), {}
            outer = pools(vm, 1, steps=2)
            if not empty:
                vm.autorelease(vm.ref(buf, 1))
            start = vm.events['objc_msgSend']
            # Bind twice, close the old pool, allocate a new one, bind
            # twice, then close that pool. The bind borrows the same token.
            send = 0xd63f0320
            binding = [0xaa1a03e0, 0xaa1b03e1, 0xaa1c03e2, 0xd2800023, 0xd2800044, send]
            close = [0xaa1703e0, 0xaa1603e1, send]
            begin = [0xaa1303e0, 0xaa1403e1, send, 0xaa1503e1, send, 0xaa0003f7]
            code = binding*2 + close + begin + binding*2 + close + [0xd65f0300]
            vm.uc.mem_write(CODE+512, struct.pack('<%dI' % len(code), *code))
            vm.uc.reg_write_batch([(X0+23, outer), (X0+26, receiver), (X0+27, bind), (X0+28, buf)])
            vm.extension.threads.run(CODE+512, RETURN, 2_000_000)
            self.assertEqual(vm.events['objc_msgSend'] - start, 8)
            self.assertEqual(list(vm.last_selectors)[-8:], [name]*2 + ['release', 'alloc', 'init', name, name, 'release'])
            self.assertFalse(vm.pools or gate.pools.render or gate.pools.outer or gate.pools.used)
            self.assertNotIn(outer, vm.objects)
            self.assertEqual((vm.objects[buf][2], len(state['records'])), (1, 4))
            self.assertIs(enc.borrowed[cmd][buf], vm.objects[buf])
            self.assertEqual(gate.render_pool_sends, 3 if empty else 1)
            self.assertEqual(gate.parent_pool_closes, 1)

    def test_checked_getters_keep_render_batch_and_order(self):
        from guest_arena import pool_fixture, call
        from encoder_abi import EncoderABI, ENC, CMD
        from metal_abi import MetalABI
        vm = pool_fixture()
        vm.encoder = enc = EncoderABI(vm)
        vm.abi.layout, vm.abi.ref_offsets = {}, {}
        gate = vm.native_gate
        metal = vm.metal_abi = MetalABI(vm)
        buf = vm.obj('MTLBuffer', dict(device=1, length=113, storageMode=0))
        metal.buffers[buf] = dict(handle=42)
        gate.publish_storage(buf)
        ops = ('setVertexBuffer:offset:atIndex:', 'length', 'retain', 'release')
        bind, length, retain, release = sels = [vm.objc.sel(name) for name in ops]
        vm.objc._selector_names.update(zip(sels, ops))
        self.assertEqual(call(vm, 'objc_msgSend', buf, length), 113)
        self.assertEqual(call(vm, 'objc_msgSend', buf, retain), buf)
        self.assertEqual(call(vm, 'objc_msgSend', buf, release), 0)
        state = dict(device=1, pipeline=0, status=0, retainedReferences=0, data=[], records=[],
                     draws=[], buffers={}, textures={}, samplers={}, uniforms={})
        cmd = vm.obj(CMD, state)
        receiver = state['encoder'] = vm.obj(ENC, cmd)
        enc.active[cmd], enc.borrowed[cmd] = set(), {}
        # Interleaved reads must keep the next bind on the fast path. A
        # later reference change must drain the journal in order.
        send = 0xd63f0200
        bind_code = [0xaa1303e0, 0xaa1403e1, 0xaa1503e2, 0xd2800023, 0xd2800044, send]
        get = [0xaa1503e0, 0xaa1603e1, send, 0x8b000339]  # add x25,x25,x0
        code = bind_code + (get + bind_code)*4 + [0xaa1503e0, 0xaa1703e1, send, 0xaa1803e1, send, 0xd65f0360]
        vm.uc.mem_write(CODE, struct.pack('<%dI' % len(code), *code))
        vm.uc.reg_write_batch([(X0+16, vm.stubs['_objc_msgSend']), (X0+19, receiver), (X0+20, bind),
                               (X0+21, buf), (X0+22, length), (X0+23, retain), (X0+24, release),
                               (X0+25, 0), (X0+27, RETURN)])
        vm.extension.threads.run(CODE, RETURN, 2_000_000)
        self.assertEqual(vm.uc.reg_read(X0+25), 4*113)
        self.assertEqual(gate.interleaved_queries, 4)
        self.assertEqual(gate.render_bindings, 4)
        self.assertEqual(len(state['records']), 5)
        self.assertEqual(vm.objects[buf][2], 1)
        tail = [ops[0]] + [ops[1], ops[0]]*4 + [ops[2], ops[3]]
        self.assertEqual(list(vm.last_selectors)[-len(tail):], tail)
        self.assertEqual(gate.host.used, 0)

    def test_parallel_blend_constants_use_the_owning_cpu_registers(self):
        from guest_arena import pool_fixture, call
        from encoder_abi import EncoderABI, ENC, CMD
        from native_gate import FLOAT_OPS
        from unicorn.arm64_const import UC_ARM64_REG_S0 as S0
        vm = pool_fixture()
        vm.encoder = enc = EncoderABI(vm)
        gate, q = vm.native_gate, vm.extension.threads
        name = FLOAT_OPS[1]
        op = vm.objc.sel(name)
        vm.objc._selector_names[op] = name
        items = []
        for _ in range(2):
            state = dict(device=1, pipeline=0, status=0, retainedReferences=0, data=[], records=[],
                         draws=[], buffers={}, textures={}, samplers={}, uniforms={})
            cmd = vm.obj(CMD, state)
            receiver = state['encoder'] = vm.obj(ENC, cmd)
            enc.active[cmd], enc.borrowed[cmd] = set(), {}
            self.assertEqual(call(vm, 'objc_msgSend', receiver, op), 0)
            items.append((q.main.render_target, state))
        # fmov s0, w0. Each context starts with different bits in w0.
        # Keep the receivers in x19 and x20 and choose one using cbnz.
        words = (0x1e270000, 0x35000060, 0xaa1303e0, 0x14000002, 0xaa1403e0,
                 0xaa1503e1, 0xd63f02c0, 0xd65f0300)
        vm.uc.mem_write(CODE, struct.pack('<8I', *words))
        (left, a), (right, b) = items
        vm.uc.reg_write_batch([(X0, 0), (X0+19, left[0]), (X0+20, right[0]), (X0+21, op),
                               (X0+22, vm.stubs['_objc_msgSend']), (X0+24, RETURN), (S0+3, 0x3f000000)])
        q.main.render_target = left
        peer = q.start(CODE, 0x3f800000)
        peer.render_target = right
        b['_bindingOwner'] = peer.ident
        q.parallel = p = Parallel(2, shared=True)
        self.addCleanup(p.close)
        self.assertTrue(p.step(q, CODE, RETURN, 1_000_000))
        self.assertEqual((p.report()['committedRenderSends'], p.report()['nativeTraps']), (2, 0))
        self.assertEqual(gate.float_sends, 2)
        self.assertEqual(a['records'][-1].floats[:4], [0., 0., 0., .5])
        self.assertEqual(b['records'][-1].floats[:4], [1., 0., 0., .5])

    def test_borrowed_render_workers_isolate_slots_and_publish_bytes_after_join(self):
        from guest_arena import pool_fixture, call
        from encoder_abi import EncoderABI, ENC, CMD
        vm = pool_fixture()
        vm.encoder = enc = EncoderABI(vm)
        vm.abi.layout, vm.abi.ref_offsets = {}, {}
        gate, q = vm.native_gate, vm.extension.threads
        buffers = [vm.obj('MTLBuffer', dict(device=1, length=1024)) for _ in range(3)]
        vm.metal_abi = SimpleNamespace(buffers={b: dict(handle=100+i) for i, b in enumerate(buffers)})
        ops = ('setVertexBuffer:offset:atIndex:', 'setVertexBufferOffset:atIndex:', 'setVertexBytes:length:atIndex:')
        bind, offset, upload = [vm.objc.sel(name) for name in ops]
        vm.objc._selector_names.update(zip((bind, offset, upload), ops))
        data = vm.alloc(848)
        vm.uc.mem_write(data, bytes(range(128))*6+b'Z'*80)
        contexts = []
        # Reserve a third resource that neither encoder has seen. As in a
        # real constructor the backing handle and logical size are live.
        fresh = vm.objects[buffers[2]]
        fresh.data['storageMode'] = 0
        gate.publish_storage(buffers[2])
        self.assertEqual((fresh.slot.device, fresh.slot.length, fresh.slot.binding_epoch), (1, 1024, 0))
        for token in buffers[:2]:
            state = dict(device=1, pipeline=0, status=0, retainedReferences=0, data=[], records=[],
                         draws=[], buffers={}, textures={}, samplers={}, uniforms={})
            cmd = vm.obj(CMD, state)
            receiver = state['encoder'] = vm.obj(ENC, cmd)
            enc.active[cmd], enc.borrowed[cmd] = set(), {}
            for op, args in ((bind, (token, 12, 1)), (offset, (4, 1)), (upload, (data, 16, 3))):
                vm.uc.reg_write_batch([(X0+i+2, a) for i, a in enumerate(args)])
                self.assertEqual(call(vm, 'objc_msgSend', receiver, op), 0)
            contexts.append((q.main.render_target, state, cmd))
        # Preserve the receiver in x19. Upload private bytes, update the
        # offset, switch to a common resource twice and stop on a bad offset.
        code = [0xaa0003f3]
        for selector, args in ((20, (21, 22, 23)), (24, (25, 26)), (27, (28, 25, 26)),
                               (27, (28, 25, 26)), (24, (17, 26))):
            for i, src in enumerate((19, selector, *args)):
                code.append(0xaa0003e0 | src << 16 | i)
            code.append(0xd63f0200)  # blr x16
        code.append(0xd65f03c0)
        vm.uc.mem_write(CODE, struct.pack('<%dI' % len(code), *code))
        (a, left, c1), (b, right, c2) = contexts
        q.main.render_target = a
        vm.uc.reg_write_batch([(X0, a[0]), (X0+16, vm.stubs['_objc_msgSend']), (X0+17, 1024),
                               (X0+20, upload), (X0+21, data), (X0+22, 779), (X0+23, 2),
                               (X0+24, offset), (X0+25, 40), (X0+26, 1), (X0+27, bind), (X0+28, buffers[2])])
        peer = q.start(CODE, b[0])
        peer.render_target = b
        right['_bindingOwner'] = peer.ident
        q.parallel = p = Parallel(2, shared=True)
        self.addCleanup(p.close)
        self.assertTrue(p.step(q, CODE, RETURN, 200000))
        self.assertEqual(p.report()['committedRenderSends'], 8)
        self.assertEqual(p.report()['nativeTraps'], 2)
        self.assertEqual(gate.reused_bindings, 2)
        self.assertIsNone(gate.slot_owner)
        self.assertEqual(list(vm.last_selectors)[-8:], [ops[2], ops[1], ops[0], ops[0]]*2)
        self.assertEqual(vm.objects[buffers[2]][2], 1)
        self.assertFalse(vm.objects[buffers[2]].slot.pending)
        vm.uc.mem_write(data, b'Z'*80)
        for state, cmd in ((left, c1), (right, c2)):
            self.assertEqual([r.op for r in state['records'][-4:]], [24, 25, 23, 23])
            self.assertEqual(ct.string_at(state['records'][-4].data, 779), bytes(range(128))*6+b'Z'*11)
            self.assertEqual(state['buffers'][23, 1], buffers[2])
            self.assertIs(enc.borrowed[cmd][buffers[2]], vm.objects[buffers[2]])
        for cpu in (vm.uc, peer.context):
            self.assertEqual((cpu.reg_read(X0+1), cpu.reg_read(X0+2)), (offset, 1024))
        left['_bindingOwner'] = peer.ident
        self.assertIsNone(gate.worker_render(q.main))
        right['encoder'] = 0
        self.assertIsNone(gate.worker_render(peer))
        fresh[1] = dict(fresh.data, device=2)
        self.assertEqual((fresh.slot.device, fresh.slot.length, fresh.slot.binding_epoch), (0, 0, 0))

    def test_command_descriptor_worker_reservation_and_final_release(self):
        from guest_arena import pool_fixture, call
        from native_gate import COMMAND_CLASS, COMMAND_OPS
        from pipeline_abi import PipelineABI
        vm = pool_fixture()
        vm.pipeline = PipelineABI(vm)
        gate = vm.native_gate
        cls = vm.objc.cls(COMMAND_CLASS)
        ops = [vm.objc.sel(name) for name in COMMAND_OPS]
        vm.objc._selector_names.update(zip(ops, COMMAND_OPS))
        first = call(vm, 'objc_msgSend', cls, ops[0])
        self.assertEqual(gate.command_template, (cls, tuple(ops)))
        vm.ref(first, -1)
        # alloc, save x0, init, setRetainedReferences:NO, setErrorOptions:5.
        # The last send is a final release, which must stop before execution.
        send = 0xd63f0320
        words = [send, 0xaa0003fc, 0xaa1503e1, send, 0xaa1603e1, 0xd2800002, send,
                 0xaa1c03e0, 0xaa1703e1, 0xd28000a2, send, 0xaa1c03e0, 0xaa1b03e1, send, 0xd65f0300]
        vm.uc.mem_write(CODE, struct.pack('<%dI' % len(words), *words))
        vm.uc.reg_write_batch([(X0, cls), (X0+1, ops[0]), (X0+21, ops[1]), (X0+22, ops[2]),
                               (X0+23, ops[3]), (X0+24, RETURN), (X0+25, vm.stubs['_objc_msgSend']),
                               (X0+27, vm.selectors['release'])])
        s = vm.extension.threads
        s.parallel = p = Parallel(2, shared=True)
        self.addCleanup(p.close)
        # Keep the second lane away from the reservation so this test is
        # deterministic even with the intentional single-attempt CAS.
        vm.uc.mem_write(CODE+128, struct.pack('<I', 0xd65f03c0))
        s.start(CODE+128, 0)
        self.assertTrue(p.step(s, CODE, RETURN, 200000))
        ptr = vm.uc.reg_read(X0)
        self.assertEqual(vm.uc.reg_read(X0+1), vm.selectors['release'])
        self.assertEqual(int.from_bytes(vm.uc.mem_read(ptr, 8), 'little'), cls)
        self.assertEqual(vm.sizes[ptr], 16)
        self.assertEqual(vm.handle(ptr, COMMAND_CLASS), dict(retainedReferences=0, errorOptions=5))
        self.assertEqual(vm.objects[ptr][2], 1)
        self.assertEqual(p.report()['commandDescriptorSends'], 4)
        self.assertEqual(list(vm.last_selectors)[-4:], list(COMMAND_OPS))
        self.assertEqual(p.report()['nativeTraps'], 1)
        vm.ref(ptr, -1)
        self.assertNotIn(ptr, vm.objects)
        gate.invalidate_host_sends()
        self.assertIsNone(gate.command_template)

    def test_worker_closes_only_its_empty_top_pool_before_publishing_new_rows(self):
        from guest_arena import pool_fixture, call, pools
        for block in ('', 'weak', 'child', 'retain', 'override', 'nested'):
            with self.subTest(block=block):
                vm = pool_fixture()
                gate = vm.native_gate
                s = vm.extension.threads
                pools(vm, 1)
                ptr = pools(vm, 1, steps=2, offset=256)
                token = vm.objects[ptr][1]
                self.assertEqual(gate.empty_pool(vm.pools), ptr)
                if block == 'weak':
                    weak = vm.alloc(8)
                    vm.objc.store_weak(weak, ptr)
                elif block == 'child':
                    child = vm.obj('NSObject', auto=True)
                elif block == 'retain':
                    vm.ref(ptr, 1)
                elif block == 'override':
                    gate.invalidate_host_sends()
                elif block == 'nested':
                    inner = call(vm, 'objc_autoreleasePoolPush', 0)
                before = vm.events.copy()
                # release the existing object then open a new one on lane zero.
                send = 0xd63f0320
                code = [0xaa1603e1, send, 0xaa1303e0, 0xaa1403e1, send, 0xaa1503e1, send, 0xd65f0300]
                vm.uc.mem_write(CODE+512, struct.pack('<8I', *code))
                vm.uc.mem_write(CODE+640, struct.pack('<I', 0xd65f03c0))
                vm.uc.reg_write(X0, ptr)
                peer = s.start(CODE+640, 0)
                s.parallel = p = Parallel(2, shared=True)
                self.addCleanup(p.close)
                self.assertTrue(p.step(s, CODE+512, RETURN, 200000))
                self.assertEqual(p.report()['committedEmptyPools'], int(not block))
                self.assertEqual(p.report()['nativeTraps'], int(bool(block)))
                self.assertFalse(peer.pools)
                if block:
                    self.assertEqual(vm.events, before)
                    self.assertIn(ptr, vm.objects)
                    self.assertEqual(vm.uc.reg_read(X0), ptr)
                    if block == 'nested':
                        vm.service('objc_autoreleasePoolPop', inner, 0, 0, 0)
                    elif block == 'retain':
                        vm.ref(ptr, -1)
                    vm.ref(ptr, -1)
                    if block == 'weak':
                        self.assertEqual(bytes(vm.uc.mem_read(weak, 8)), bytes(8))
                    elif block == 'child':
                        self.assertNotIn(child, vm.objects)
                else:
                    new = vm.uc.reg_read(X0)
                    self.assertNotEqual(new, ptr)
                    self.assertEqual(gate.empty_pool(vm.pools), new)
                    self.assertEqual(list(vm.last_selectors)[-3:], ['release', 'alloc', 'init'])
                    self.assertEqual(vm.events['objc_msgSend'] - before['objc_msgSend'], 3)
                    self.assertEqual(vm.events['msg.release'] - before['msg.release'], 1)
                    vm.ref(new, -1)
                self.assertNotIn(ptr, vm.objects)
                self.assertNotIn(token, gate.pool_owners)
                self.assertFalse(vm.pools)

    def test_shared_private_pool_journals(self):
        from guest_arena import pool_fixture, pools
        for native in (False, True):
            vm = pool_fixture()
            pools(vm, 1)  # Learn the stable class and selector addresses.
            s = vm.extension.threads
            s.parallel = Parallel(2, shared=True, native=native)
            self.addCleanup(s.parallel.close)
            # Push an outer pool, save token to x28, then open a nested object
            # pool. A non-null retain forces publication at the original SVC.
            code = [0xd63f0340, 0xaa0003fc, 0xaa1303e0, 0xaa1403e1, 0xd63f0320,
                    0xaa1503e1, 0xd63f0320, 0xaa1703e1, 0xd63f0320, 0xd65f0300]
            vm.uc.mem_write(CODE+512, struct.pack('<10I', *code))
            vm.uc.reg_write(X0+23, vm.selectors['retain'])
            peer = s.start(CODE+512, 0)
            before = vm.top
            self.assertTrue(s.parallel.step(s, CODE+512, RETURN, 1_000_000))
            stats = s.parallel.report()
            self.assertEqual(stats['committedPoolImports'], 6)
            self.assertEqual(stats['committedNilImports'], 0)
            self.assertEqual(stats['replayedSlices'], 0)
            self.assertEqual(stats['nativeTraps'], 2 if native else 0)
            reservations = []
            for thread, cpu in ((s.main, vm.uc), (peer, peer.context)):
                ptr, token = cpu.reg_read(X0), cpu.reg_read(X0+28)
                self.assertEqual(cpu.reg_read(X0+1), vm.selectors['retain'])
                self.assertEqual(thread.parallel_service, vm.stubs['_objc_msgSend'])
                self.assertEqual(vm.objects[ptr][0::2], ['NSAutoreleasePool', 1])
                self.assertEqual(thread.pools, [(token, []), (vm.objects[ptr][1], [])])
                for p, size in ((token, 8), (ptr, 32), (vm.objects[ptr][1], 8)):
                    self.assertEqual(vm.sizes[p], size)
                    reservations.append((p, p+size))
            end = before
            for p, after in sorted(reservations):
                self.assertEqual(p, (end+15) & -16)
                end = after
            self.assertEqual(vm.top, end)
            self.assertEqual(vm.events['objc_autoreleasePoolPush'], 2)
            self.assertEqual(vm.events['objc_msgSend'], 7)
            self.assertFalse(vm.events['msg.retain'])
            # A registry change must invalidate even a previously built table.
            vm.native_gate.invalidate_host_sends()
            spec = s.parallel._imports(vm)
            self.assertFalse(spec.worker(peer, s, shared=True).pools.receiver)
            self.assertIsNone(spec.worker(peer, s).pools)

    def test_worker_nil_messages_and_arc(self):
        # Preserve LR and supply an invalid selector. Sending to nil
        # must not inspect it or touch the parent's object table.
        code = (0xaa1e03f8, 0xd2800000, 0xd2800021, 0xd63f0260, 0xd65f0300)
        for symbol in ('objc_msgSend', 'objc_retain', 'objc_release', 'objc_retainAutoreleasedReturnValue'):
            with self.subTest(symbol=symbol):
                vm = workers(4, code)
                vm.uc.reg_write(X0+19, vm.stubs['_'+symbol])
                vm.dispatch = lambda *_: self.fail('nil escaped to dispatch')
                values, _, report = join(vm)
                self.assertEqual(values, [0]*4)
                self.assertEqual(report['committedNilImports'], 4)
                self.assertEqual(report['committedScalarImports'], 4)
                self.assertEqual(report['nativeTraps'], 0)
                gate = vm.native_gate
                gate.collect()
                self.assertEqual(vm.events[symbol], 4)
                self.assertEqual(gate.objc_calls, 4)
                self.assertEqual(gate.nil_messages, 4 if symbol == 'objc_msgSend' else 0)
                self.assertEqual(gate.nil_arc_calls, 0 if symbol == 'objc_msgSend' else 4)

    def test_pending_return_only_traps_the_affected_worker(self):
        # Lane 0 must route the first nil call to the parent to consume its
        # pending ARC return. All three peers may complete it independently.
        for native in (True, False):
            vm = workers(4, (0xaa1e03f8, 0xd2800000, 0xd63f0260, 0xd65f0300), native=native)
            vm.extension.arc_returns = True
            vm.uc.reg_write(X0+19, vm.stubs['_objc_release'])
            vm.scheduler.threads[2].pending_return = DATA
            values, _, report = join(vm)
            self.assertEqual(values, [0]*4)
            self.assertEqual(vm.scheduler.threads[2].pending_return, 0)
            self.assertEqual(report['pendingArcSlices'], 1)
            self.assertEqual(report['committedNilImports'], 3)
            self.assertEqual(report['sharedFallbacks'], 0)
            self.assertEqual(report['replayedSlices'], 0)
            self.assertEqual(vm.events['objc_release'], 4)
            if native:
                self.assertEqual(report['nativeTraps'], 1)

    def test_pending_return_stays_with_its_owner_until_claim(self):
        for native in (True, False):
            vm = workers(2, (0xaa1e03f8, 0xd63f0260, 0xd65f0300), same=False, native=native)
            vm.extension.arc_returns = True
            vm.uc.reg_write(X0+19, vm.stubs['_objc_retainAutoreleasedReturnValue'])
            for ident in (2, 3):
                peer = vm.scheduler.threads[ident]
                peer.pending_return = peer.arg
            vm.ref = lambda *_: self.fail('claim retained twice')
            values, _, report = join(vm)
            self.assertEqual(values, [DATA, DATA+4096])
            self.assertFalse(any(t.pending_return for t in vm.scheduler.threads.values()))
            self.assertEqual(report['pendingArcSlices'], 2)
            self.assertEqual(report['sharedFallbacks'], 0)
            self.assertEqual(vm.events['objc_retainAutoreleasedReturnValue'], 2)

    def test_worker_objc_miss_traps_once(self):
        code = (0xaa1e03f8, 0xd63f0260, 0xd65f0300)
        for symbol in ('objc_msgSend', 'objc_msgSendSuper2'):
            with self.subTest(symbol=symbol):
                vm = workers(2, code, same=False)
                calls = []
                def send(super_call, arg, *_):
                    calls.append((super_call, arg))
                    return arg+7
                vm.dispatch = send
                vm.uc.reg_write(X0+19, vm.stubs['_'+symbol])
                values, _, report = join(vm)
                self.assertEqual(values, [DATA+7, DATA+4103])
                self.assertEqual(calls, [('Super' in symbol, addr) for addr in (DATA, DATA+4096)])
                self.assertEqual(report['committedNilImports'], 0)
                self.assertEqual(report['nativeTraps'], 2)
                self.assertEqual(vm.events[symbol], 2)
                self.assertEqual(vm.native_gate.nil_messages, 0)

    def test_joined_wait_runs_once_with_its_own_return_value(self):
        # Each worker calls usleep(0), or a relative wait with an invalid
        # timespec. Both the blocked and the immediate return must use the
        # original caller's LR and x0. No peer may run the wait twice.
        for invalid in (False, True):
            code = (0xaa1e03f8, 0xaa0003e2, 0xd2800000, 0xd63f0260,
                    0x91001c00, 0xd65f0300)
            vm = workers(2, code)
            name = 'pthread_cond_timedwait_relative_np' if invalid else 'usleep'
            vm.uc.reg_write(X0+19, vm.stubs['_'+name])
            if invalid:
                vm.uc.mem_write(DATA, struct.pack('<qq', -1, 0))
            values, _, stats = join(vm)
            self.assertEqual(values, [29 if invalid else 7]*2)
            self.assertEqual(vm.events[name], 2)
            self.assertEqual(stats['joinedWaitTurns'], 1)
            self.assertEqual(stats['nativeTraps'], 2)
            self.assertEqual(stats['replayedSlices'], 0)

    def test_long_service_pair_resumes_once_and_keeps_redirected_pc(self):
        # Give two workers a compute loop on both sides of a host call.
        # MOV x24,lr / MOV x23,16384 / SUBS / B.NE / MOV x0,1 /
        # BLR x22 / MOV x23,16384 / SUBS / B.NE / RET x24
        words = (0xaa1e03f8, 0xd2880017, 0xf10006f7, 0x54ffffe1, 0xd2800020,
                 0xd63f02c0, 0xd2880017, 0xf10006f7, 0x54ffffe1, 0xd65f0300)
        for redirect in (False, True):
            vm = workers(2, words)
            vm.n, vm.tail = 1, redirect
            values, _, stats = join(vm)
            self.assertEqual(values, [108 if redirect else 101]*2)
            self.assertEqual([vm.results[i] for i in (2, 3)], [[1], [1]])
            self.assertEqual(vm.events['probe'], 2)
            self.assertEqual(stats['shortServiceTurns'], 2)
            self.assertEqual(stats['joinedServiceTurns'], 1)
            self.assertEqual(stats['nativeTraps'], 2)
            self.assertGreaterEqual(stats['sharedRounds'], 2)
            self.assertEqual(stats['replayedSlices'], 0)

    def test_same_service_semantics_in_both_pools(self):
        for native in (False, True):
            with self.subTest(native=native):
                vm = workers(2, (0xaa1e03f8, 0xd2800021, 0xf8e10002, 0xd2800020,
                                 0xd63f02c0, 0xd65f0300), 9, native=native)
                vm.n = 1
                values, _, result = join(vm)
                self.assertEqual(values, [101]*2)
                self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 11)
                self.assertEqual([vm.results[i] for i in range(2, 4)], [[1]]*2)
                self.assertEqual(result['sharedSlices'], 2)
                self.assertEqual(result['replayedSlices'], 0)
                self.assertEqual(result['nativeTraps'], 2 if native else 0)
                self.assertEqual(result['nativeRounds'], int(native))

    def test_native_worker_preference_visits_only_private_threads(self):
        from unittest.mock import patch
        import shared_pool
        plan = ((0, 1, 42),)
        handles = []

        def record(sets, handle):
            self.assertEqual(sets, plan)
            self.assertTrue(handle)
            handles.append(handle)
            return len(handles) < 3

        with patch('shared_pool.worker_sets', return_value=plan), patch('shared_pool.place_worker', record):
            pool = shared_pool.NativePool(4)
            self.addCleanup(pool.close)
            self.assertTrue(pool.handle)
            self.assertEqual(len(set(handles)), 3)
            self.assertEqual(pool.placed, 2)
            thread = pool.dll.congeal_lane_thread
            self.assertFalse(thread(pool.handle, 0))
            self.assertFalse(thread(pool.handle, 4))
            self.assertFalse(thread(None, 1))
            self.assertEqual(handles, [thread(pool.handle, i) for i in range(1, 4)])
            before = pool.worker_times()
            self.assertEqual(len(before), 3)
            pool.close()
            self.assertTrue(all(a <= b for a, b in zip(before, pool.worker_times(), strict=True)))
        with patch('shared_pool.worker_sets', return_value=()), patch('shared_pool.place_worker') as unexpected:
            pool = shared_pool.NativePool(2)
            self.addCleanup(pool.close)
            self.assertTrue(pool.handle)
            self.assertEqual(pool.placed, 0)
            unexpected.assert_not_called()

    def test_pool_creation_failure_uses_threaded_path(self):
        from unittest.mock import patch
        with patch('shared_pool.NativePool', return_value=SimpleNamespace(handle=None)):
            vm = workers(2, INC, 9, same=False)
            values, _, report = join(vm)
        self.assertEqual(values, [10, 11])
        self.assertEqual(report['nativeRounds'], 0)
        self.assertEqual(report['sharedRounds'], 1)
        self.assertEqual(report['sharedFallbacks'], 0)

    def test_bad_service_fails_after_all_writes(self):
        vm = workers(2, (0xd2800021, 0xf8e10002, 0xd4001021, 0xd65f03c0))
        with self.assertRaisesRegex(ValueError, 'invalid shared ARM64 service trap'):
            join(vm)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 2)

    def test_engine_reuse_preserves_guest_order_when_group_changes(self):
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR
        # Save LR, call pthread_self, return. One moved task traps at probe.
        for native in (True, False):
            with self.subTest(native=native):
                vm = workers(4, (0xaa1e03f8, 0xd63f0260, 0xd65f0300), native=native)
                vm.code(640, 0xd63f02c0, 0xd65f0300)
                vm.uc.reg_write_batch([(X0+19, vm.stubs['_pthread_self']), (LR, RETURN)])
                scheduler = vm.scheduler
                parallel = scheduler.parallel
                self.addCleanup(parallel.close)
                shared, spec = parallel.shared, parallel._imports(vm)
                for ids, slots, trap in (
                    ((2, 3, 4, 5), (0, 1, 2, 3), None),
                    ((4, 2, 5, 3), (2, 0, 3, 1), 4),
                    ((5, 2), (1, 0), 2),
                    ((4, 5, 3, 2), (2, 1, 3, 0), 3),
                ):
                    if len(ids) == 2:
                        vm.uc.mem_map(0x94000, 4096, 3)  # Park two stale views.
                    group = [(scheduler.threads[t], CODE + (640 if t == trap else 512)) for t in ids]
                    jobs = [(vm.uc.context_save(), pc, 100 + t.ident) for t, pc in group]
                    rows = shared.run(scheduler, spec, group, jobs, RETURN, 200_000)
                    self.assertEqual(tuple(shared.locations[t] for t in ids), slots)
                    for tid, row, job in zip(ids, rows, jobs, strict=True):
                        self.assertEqual(bool(row.imports.trapped), tid == trap)
                        self.assertEqual(row.pc, vm.stubs['_probe'] if tid == trap else RETURN)
                        self.assertEqual(row.context.reg_read(X0), 100 + tid if tid == trap else tid)
                        if native:
                            self.assertIs(row.context, job[0])
                self.assertEqual(shared.report()['sameEngineSlices'], 8)
                self.assertEqual(shared.report()['reassignedSlices'], 9)
                self.assertEqual(vm.events['probe'], 0)
                vm.code(640, 0xd65f03c0)
                self.assertTrue(shared.prepare(vm, spec, 4))
                self.assertEqual(shared.locations, {})

    def test_shutdown_joins_private_view_closes_before_returning(self):
        import threading
        from unittest.mock import patch
        from shared_workers import View
        vm = workers(3, INC, 3, same=False)
        q = vm.scheduler
        p = q.parallel
        self.addCleanup(p.close)
        vm.uc.reg_write(X0, DATA)
        self.assertTrue(p.step(q, CODE+512, RETURN, 100_000))
        shared = p.shared
        self.assertEqual(len(shared.views), 3)
        entered = threading.Barrier(3, timeout=5)
        owner = threading.get_ident()
        finished = []
        original = View.close
        def close(view):
            self.assertFalse(shared.pool.handle)
            self.assertIsNone(view.hook.current)
            entered.wait()
            original(view)
            finished.append(threading.get_ident())
        with patch.object(View, 'close', close):
            shared.close()
            shared.close()
        self.assertIn(owner, finished)
        self.assertEqual(len(set(finished)), 3)
        self.assertFalse(shared.views)
        self.assertEqual(shared.report()['parallelViewCloses'], 3)
        self.assertGreater(shared.report()['sharedCloseNanoseconds'], 0)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 5)

    def test_native_group_validation_and_context_reuse(self):
        from shared_workers import Outcome
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR
        vm = workers(4, INC, same=False)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        spec = parallel._imports(vm)
        shared = parallel.shared
        self.assertTrue(shared.prepare(vm, spec, 4))
        pool = shared.pool
        self.assertIsNotNone(pool)
        contexts = [vm.uc.context_save() for _ in shared.views]
        for ctx in contexts:
            ctx.reg_write(LR, RETURN)

        def submit(count, duplicate=False):
            reqs = []
            for i, view in enumerate(shared.views[:count]):
                thread = vm.scheduler.threads[2+i]
                dispatch = spec.worker(thread, vm.scheduler, shared=True)
                ctx = contexts[0 if duplicate else i]
                reqs.append((view, ctx, CODE+512, DATA+4096*i, dispatch, None))
            return pool.run(reqs, RETURN, 100_000, Outcome)

        with self.assertRaisesRegex(ValueError, 'failed to submit'):
            submit(4, duplicate=True)
        self.assertTrue(all(v.hook.current is None for v in shared.views))
        self.assertEqual(pool.rounds, 0)
        counts = list(range(4))
        for i in range(36):
            n = 2+i % 3
            result = submit(n)
            for j in range(n):
                counts[j] += 1
                self.assertIs(result[j].context, contexts[j])
                self.assertEqual(result[j].pc, RETURN)
                self.assertEqual(contexts[j].reg_read(X0), counts[j])
        self.assertEqual(pool.rounds, 36)
        self.assertEqual(pool.traps, 0)
        self.assertTrue(all(v.hook.current is None for v in shared.views))
        shared.close()
        shared.close()
        self.assertFalse(pool.handle)
        self.assertFalse(shared.prepare(vm, spec, 4))

    def test_worker_rebinds_frozen_local_tables_on_each_submission(self):
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR
        from shared_workers import Outcome

        vm = workers(2, (0xaa1e03f8, 0xd63f0260, 0xd65f0300))
        s = vm.scheduler
        self.addCleanup(s.parallel.close)
        spec = s.parallel._imports(vm)
        if not spec.allow_data:
            self.skipTest('requires checked worker transfers')
        shared = s.parallel.shared
        self.assertTrue(shared.prepare(vm, spec, 2))
        s.publish_tsd = True
        s.active_keys[0] = 1
        address = lambda ptr: ct.addressof(ptr.contents)
        journals = [address(view.hook.empty_draws) for view in shared.views]
        self.assertEqual(len(set(journals)), 2)
        for ident in (2, 3):
            t = s.threads[ident]
            t.tsd = DATA + 4096 * (ident - 2)
            vm.native_gate.remember_tlv(t, DATA, 0, DATA + 16*ident)
        for ids in ((2, 3), (3, 2)):
            requests = []
            for view, ident in zip(shared.views, ids):
                t = s.threads[ident]
                ctx = vm.uc.context_save()
                ctx.reg_write(LR, RETURN)
                ctx.reg_write(X0+19, vm.stubs['__tlv_bootstrap'])
                dispatch = spec.worker(t, s, shared=True)
                self.assertEqual(address(dispatch.state.tlv), ct.addressof(t._tlv_cache))
                self.assertEqual(address(dispatch.state.tsd_keys), ct.addressof(s.active_keys))
                requests.append((view, ctx, CODE+512, DATA, dispatch, None))
            result = shared.pool.run(requests, RETURN, 100_000, Outcome)
            self.assertEqual([r.context.reg_read(X0) for r in result], [DATA + 16*i for i in ids])
            self.assertEqual([r.imports.calls() for r in result], [1, 1])
            for r, view, journal in zip(result, shared.views, journals):
                state = r.imports.state
                self.assertFalse(state.tlv or state.tsd_keys or state.draws)
                self.assertEqual(address(view.hook.empty_draws), journal)
                self.assertEqual(view.hook.empty_draws.contents.limit, 0)

    def test_independent_tls_imports(self):
        vm = workers(4, (0xaa1e03f8, 0xd63f0260, 0xd65f0300))
        vm.uc.reg_write(X0+19, vm.stubs['_pthread_self'])
        values, _, result = join(vm)
        self.assertEqual(values, [2, 3, 4, 5])
        self.assertEqual(vm.events['pthread_self'], 4)
        self.assertEqual(result['committedScalarImports'], 4)
        self.assertEqual(result['sharedSlices'], 4)

    def test_parked_views_catch_up_on_reentry_without_another_parent_edit(self):
        vm = workers(4, INC, 5)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        shared, spec = p.shared, p._imports(vm)
        address = 0x91000
        vm.uc.mem_map(address, 4096, 3)
        self.assertTrue(shared.prepare(vm, spec, 4))
        other = workers(2, INC)
        self.addCleanup(other.scheduler.parallel.close)
        self.assertFalse(shared.prepare(other, spec, 2))
        self.assertEqual(shared.last_rejection, 'identity')
        old = shared.generation
        for value in (3, 4):
            vm.uc.mem_unmap(address, 4096)
            vm.uc.mem_map(address, 4096, 3)
            vm.uc.mem_write(address, bytes([value]))
            self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertEqual(shared.fresh, 2)
        self.assertEqual(shared.report()['deferredViewSyncs'], 4)
        if hasattr(uclib, 'congeal_refresh_v1'):
            self.assertEqual(shared.report()['parallelRefreshViews'], 4)
            self.assertEqual(shared.report()['parallelRefreshes'], 2)
        self.assertEqual([v.generation for v in shared.views], [shared.generation]*2 + [old]*2)
        # The engine itself refuses entry, even if given an unrelated PC.
        with self.assertRaises(u.UcError):
            shared.views[3].uc.emu_start(CODE+64, CODE+68)
        self.assertTrue(shared.prepare(vm, spec, 3))
        self.assertEqual(shared.views[2].generation, shared.generation)
        self.assertEqual(shared.views[3].generation, old)
        self.assertTrue(shared.prepare(vm, spec, 4))
        self.assertEqual(shared.fresh, 4)
        for view in shared.views:
            self.assertEqual(view.generation, shared.generation)
            self.assertEqual(view.uc.mem_read(address, 1), bytes([4]))
        self.assertEqual(shared.rebuilds, 1)

    @unittest.skipUnless(hasattr(uclib, 'congeal_refresh_v1'), 'requires read-only parent refresh')
    def test_native_mapping_group_rejects_mismatched_storage_before_publication(self):
        vm = workers(4, INC, 5)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        shared, spec = p.shared, p._imports(vm)
        self.assertTrue(shared.prepare(vm, spec, 4))
        old = shared.generation
        address = 0x91000
        memory = (ct.c_ubyte*4112)()
        ptr = (ct.addressof(memory)+15) & -16
        vm.uc.mem_map_ptr(address, 4096, 3, ptr)
        generation = uclib.congeal_generation_v1(vm.uc._uch)
        wrong = (ct.c_uint64*3)(address, 4096, ptr + 16)
        self.assertFalse(shared.pool.refresh(shared.views, 0, 4, generation, wrong))
        self.assertTrue(all(view.generation == old for view in shared.views))
        for view in shared.views:
            with self.assertRaises(u.UcError):
                view.uc.emu_start(CODE+64, CODE+68)
        # Recovery and two parked lanes joining the refreshed pair. A failed
        # group must leave no events or borrowed pointers on the pool.
        vm.metal_abi = SimpleNamespace(buffers={2: dict(address=address, size=4096,
            handle=1, _worker_storage=(1, None), _worker_mapping=(address, 4096, ptr))})
        vm.uc.mem_write(address, b'current')
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertTrue(shared.prepare(vm, spec, 4))
        for view in shared.views:
            self.assertEqual(view.uc.mem_read(address, 7), b'current')
        self.assertEqual(shared.report()['parallelRefreshViews'], 4)
        self.assertEqual(shared.report()['sharedRounds'], 0)

    def test_interleaved_mapping_refresh(self):
        # Change the first, middle and last ranges at once. The middle
        # ranges straddle the gate and repeatedly become non-readable.
        vm = workers(2, INC, 11)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        imports = parallel._imports(vm)
        shared = parallel.shared
        gate = vm.native_gate.state.gate
        addresses = [0x1000, 0x500000, gate-8192, gate+65536, gate+81920, gate+0x8000000]
        self.assertTrue(shared.prepare(vm, imports, 2))
        engines = [view.uc for view in shared.views]
        previous = [None]*len(addresses)
        for epoch, modes in enumerate(((3, 0, 1, 3, 0, 1), (0, 1, 3, None, 1, 3),
                                        (1, None, 0, 3, 3, 0), (3, 1, 3, 0, 1, 3), (None,)*6)):
            for i, (address, old, new) in enumerate(zip(addresses, previous, modes)):
                if old is not None:
                    vm.uc.mem_unmap(address, 4096)
                if new is not None:
                    vm.uc.mem_map(address, 4096, 3)
                    vm.uc.mem_write(address, bytes([epoch+1, i]))
                    if new != 3:
                        vm.uc.mem_protect(address, 4096, new)
            previous = modes
            self.assertTrue(shared.prepare(vm, imports, 2))
            self.assertEqual([v.uc for v in shared.views], engines)
            expected = sorted(row for row in vm.uc.mem_regions() if row[2])
            for engine in engines:
                self.assertEqual(sorted(engine.mem_regions()), expected)
                for i, (addr, mode) in enumerate(zip(addresses, modes)):
                    if mode:
                        self.assertEqual(engine.mem_read(addr, 2), bytes([epoch+1, i]))
                    else:
                        with self.assertRaises(u.UcError):
                            engine.mem_read(addr, 1)
        self.assertEqual(shared.rebuilds, 1)
        self.assertEqual(shared.refreshes, 5)

    @unittest.skipUnless(hasattr(uclib, 'congeal_worker_text_v1'), 'requires shared direct edges')
    def test_worker_direct_edges_follow_only_validated_parent_text(self):
        from slice_clock import link_text

        vm = workers(2, INC)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        shared, spec = p.shared, p._imports(vm)
        base, size = 0x94000, 16384
        target = base + 8192

        def load(n):
            vm.uc.mem_map(base, size, 5)
            # B target / ADD x0,#1 / B end. The second edge returns
            # directly to the ADD on the first page.
            vm.uc.mem_write(base, struct.pack('<3I', 0x14000800, 0x91000400, 0x14000001))
            vm.uc.mem_write(target, struct.pack('<2I', 0x91000000 | n << 10, 0x17fff800))
            self.assertEqual(link_text(vm.uc, [(base, size), (DATA, 8192)]), 1)

        def execute(value, regions):
            self.assertTrue(shared.prepare(vm, spec, 2))
            self.assertEqual(p.report()['workerTextRegions'], [regions]*2)
            for v in shared.views:
                for _ in range(3):
                    v.uc.reg_write(X0, 30)
                    v.clock.run(v.uc, base, base+12, 100_000)
                    self.assertEqual(v.uc.reg_read(X0), 31 + value)
                self.assertFalse(uclib.congeal_worker_text_v1(v.uc._uch))

        load(7)
        execute(7, 1)
        first = shared.views[0].uc
        # A caller with a worker handle must not silently rewrite the
        # parent's registered code or bypass another engine's invalidation.
        with self.assertRaises(u.UcError) as exc:
            first.mem_write(target, bytes(4))
        self.assertEqual(exc.exception.errno, u.UC_ERR_WRITE_PROT)
        vm.uc.mem_protect(DATA, 8192, 1)
        execute(7, 1)
        self.assertIs(shared.views[0].uc, first)
        vm.uc.mem_write(target, struct.pack('<I', 0x91003400))
        with self.assertRaises(u.UcError):
            first.emu_start(base, base+12)
        execute(13, 0)
        self.assertIsNot(shared.views[0].uc, first)
        vm.uc.mem_unmap(base, size)
        load(16)
        execute(16, 1)
        vm.uc.mem_protect(base, size, 1)
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertEqual(p.report()['workerTextRegions'], [0, 0])
        with self.assertRaises(u.UcError) as exc:
            shared.views[0].uc.emu_start(base, base+12)
        self.assertEqual(exc.exception.errno, u.UC_ERR_FETCH_PROT)

    def test_remap_generation_and_code(self):
        vm = workers(2, INC, 11)
        p = vm.scheduler.parallel
        self.addCleanup(p.close)
        imports = p._imports(vm)
        shared = p.shared
        self.assertTrue(shared.prepare(vm, imports, 2))
        first = shared.views[0].uc
        vm.uc.mem_unmap(DATA, 8192)
        vm.uc.mem_map(DATA, 8192, 3)
        vm.uc.mem_write(DATA, b'changed!')
        with self.assertRaises(u.UcError):
            first.emu_start(CODE+512, RETURN)
        self.assertTrue(shared.prepare(vm, imports, 2))
        self.assertIs(shared.views[0].uc, first)
        self.assertEqual(first.mem_read(DATA, 8), b'changed!')
        first.mem_write(DATA, b'visible!')
        self.assertEqual(vm.uc.mem_read(DATA, 8), b'visible!')
        vm.uc.mem_protect(DATA, 8192, 1)
        self.assertTrue(shared.prepare(vm, imports, 2))
        self.assertIn((DATA, DATA+8191, 1), list(first.mem_regions()))
        vm.code(512, 0xd65f03c0)
        self.assertTrue(shared.prepare(vm, imports, 2))
        self.assertIsNot(shared.views[0].uc, first)
        self.assertEqual(shared.views[0].uc.mem_read(CODE+512, 4), bytes.fromhex('c0035fd6'))
        self.assertEqual(shared.rebuilds, 2)
        self.assertEqual(shared.refreshes, 2)

    def test_refresh_after_private_stack_bound_updates(self):
        from runtime import GATE
        vm = workers(2, INC, 11)
        vm.stack_bounds_address = GATE+0xb000
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        spec = parallel._imports(vm)
        shared = parallel.shared
        self.assertTrue(shared.prepare(vm, spec, 2))
        lanes = list(shared.views)
        for i in range(8):
            addr = 0x100000 + i*4096
            vm.uc.mem_map(addr, 4096, 3)
            vm.uc.mem_write(addr, bytes([i+1]))
            vm.uc.mem_write(GATE+0xb000, struct.pack('<QQ', i, i+4096))
            for lane in lanes:
                lane.uc.mem_write(GATE+0xb000, struct.pack('<QQ', 0, i))
            self.assertTrue(shared.prepare(vm, spec, 2))
            self.assertEqual(lanes, shared.views)
            for lane in lanes:
                self.assertEqual(lane.uc.mem_read(addr, 1), bytes([i+1]))
        self.assertEqual(shared.rebuilds, 1)
        self.assertEqual(shared.refreshes, 8)
        # Every other executable write, even a partial cell write, revokes it.
        vm.uc.mem_write(GATE+0xb000, bytes(8))
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertEqual(shared.rebuilds, 2)

    def test_inaccessible_tail_is_not_borrowed(self):
        vm = workers(2, INC, 30, same=False)
        shared = vm.scheduler.parallel.shared
        self.addCleanup(vm.scheduler.parallel.close)
        spec = vm.scheduler.parallel._imports(vm)
        addr = 0x90000
        vm.uc.mem_map(addr, 65536, 0)
        for mode in (0, 3, 0):
            vm.uc.mem_protect(addr, 4096, mode)
            self.assertTrue(shared.prepare(vm, spec, 2))
            for lane in shared.views:
                self.assertEqual(any(a <= addr <= b for a, b, _ in lane.uc.mem_regions()), bool(mode))
                self.assertFalse(any(a <= addr+4096 <= b for a, b, _ in lane.uc.mem_regions()))
                if not mode:
                    with self.assertRaises(u.UcError):
                        lane.uc.mem_read(addr, 1)

    def test_missed_key_must_run_on_parent(self):
        vm = workers(2, (0xaa1e03f8, 0xd2802000, 0xd63f0260, 0xd65f0300))
        pc = vm.stubs['_pthread_getspecific']
        vm.uc.reg_write(X0+19, pc)
        scheduler = vm.scheduler
        self.addCleanup(scheduler.parallel.close)
        t = scheduler.threads[2]
        self.assertEqual(scheduler.parallel._start(scheduler, t, pc, RETURN), pc)
        t.parallel_service = pc
        self.assertIsNone(scheduler.parallel._start(scheduler, t, pc, RETURN))
        t.parallel_service = 0
        values, _, report = join(vm)
        self.assertEqual(values, [0, 0])
        self.assertEqual(vm.events['pthread_getspecific'], 2)
        self.assertEqual(report['committedScalarImports'], 0)

    @unittest.skipUnless(hasattr(uclib, 'congeal_sync_v2'), 'requires idle buffer support')
    def test_serial_import_bursts_leave_long_continuations_for_native_workers(self):
        # Force a short-start prediction for two guest callbacks. Verify
        # the host call happens once each and that the compute loop continues
        # from its actual PC, including NZCV and nonvolatile registers.
        words = (0xaa1e03f8, 0xd2800020, 0xd63f02c0, 0xd2a00097, 0x91000400,
                 0xf10006f7, 0x54ffffc1, 0xd65f0300)
        vm = workers(2, words)
        vm.n = 1
        s = vm.scheduler
        addr = 0x90000
        memory = (ct.c_ubyte*4112)()
        ptr = (ct.addressof(memory)+15) & -16
        vm.uc.mem_map_ptr(addr, 4096, 3, ptr)
        entry = dict(address=addr, size=4096, handle=1, _worker_storage=(1, None),
                     _worker_mapping=(addr, 4096, ptr))
        vm.metal_abi = SimpleNamespace(buffers={2: entry})
        vm.encoder = SimpleNamespace()
        p = s.parallel
        self.assertTrue(p.shared.prepare(vm, p._imports(vm), 2))
        for t in s.ready:
            t.parallel_blocks = 32768
            p.short_starts[t.pc] = 128
        results, _, stats = join(vm)
        self.assertEqual(results, [101 + 4*65536]*2)
        self.assertEqual(vm.events['probe'], 2)
        self.assertEqual(stats['computeStops'], 2)
        self.assertEqual(stats['computeLongSlices'], 2)
        self.assertGreater(stats['computeBlocks'], 400000)
        self.assertEqual(stats['replayedSlices'], 0)
        self.assertFalse(s.clock.state.interrupts)

    def live_parent(self, words):
        from shared_pool import enable_caller
        from slice_clock import SliceClock
        from guest_scheduler import LR
        vm = workers(2, words)
        s = vm.scheduler
        self.addCleanup(s.parallel.close)
        vm.parallel_caller = enable_caller(vm.uc)
        self.assertTrue(vm.parallel_caller)
        s.clock = SliceClock(vm.uc)
        addr = 0x90000
        vm.storage = (ct.c_ubyte*4112)()
        ptr = (ct.addressof(vm.storage)+15) & -16
        vm.uc.mem_map_ptr(addr, 4096, 3, ptr)
        vm.metal_abi = SimpleNamespace(worker_epoch=1, buffers={2: dict(address=addr, size=4096, handle=1,
            _worker_storage=(1, None), _worker_mapping=(addr, 4096, ptr))})
        vm.encoder = SimpleNamespace()
        self.assertTrue(s.parallel.shared.prepare(vm, s.parallel._imports(vm), 2))
        peer = s.threads[2]
        peer.context = vm.uc.context_save()
        peer.context.reg_write_batch([(X0, DATA), (LR, RETURN)])
        peer.compute_ready = True
        vm.uc.reg_write_batch([(X0, DATA), (LR, RETURN)])
        return vm, s, peer

    @unittest.skipUnless(hasattr(uclib, 'congeal_window_v1'), 'requires parallel caller support')
    def test_live_parent_prefers_warm_metal_turn_to_wakes_or_publication(self):
        vm, s, peer = self.live_parent(INC)
        p = s.parallel
        vm.objc = SimpleNamespace(records={}, classes={}, _selector_names={1: 'endEncoding', 2: 'commit'})
        vm.objects[123] = ['MTLRenderCommandEncoder', 1, 1]
        vm.uc.reg_write_batch([(X0, 123), (X0+1, 1)])
        svc = vm.stubs['_objc_msgSend']
        self.assertTrue(p.can_pair_service(s, svc))
        vm.uc.reg_write(X0+1, 2)
        self.assertFalse(p.can_pair_service(s, svc))
        vm.uc.reg_write(X0+1, 1)
        s.current.probe_after_wait = True
        self.assertFalse(p.can_pair_service(s, svc))
        s.current.probe_after_wait = False
        s.threads[3].compute_ready = True
        self.assertFalse(p.can_pair_service(s, svc))
        s.threads[3].compute_ready = False
        vm.metal_abi.worker_epoch += 1
        self.assertFalse(p.can_pair_service(s, svc))

    @unittest.skipUnless(hasattr(uclib, 'congeal_window_v1'), 'requires parallel caller support')
    def test_live_parent_atomic_join_and_exact_stopped_pc(self):
        # Both the canonical CPU and a private CPU atomically increment
        # one shared word, in separate translations. No lost update, no
        # spin, and complete the remainder from the exact stopped PC.
        from shared_pool import enable_caller
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        words = (0xd2800021, 0xd2a00083, 0xf8e10002, 0xf1000463, 0x54ffffc1, 0xd65f03c0)
        vm, s, peer = self.live_parent(words)
        p = s.parallel
        vm.native_gate.begin_slice()
        try:
            self.assertTrue(p.run_with_peers(s, CODE+512, RETURN, 500000))
        finally:
            vm.native_gate.collect()
        self.assertFalse(enable_caller(vm.uc))
        self.assertEqual(vm.uc.reg_read(PC), RETURN)
        self.assertTrue(peer.parallel_done)
        self.assertGreater(p.window_long_ns, 0)
        self.assertEqual(p.window_slices, 1)
        self.assertEqual(p.window_traps, 0)
        self.assertEqual(p.window_service_stops + p.window_map_stops, 0)
        self.assertLessEqual(p.window_long_ns, p.window_ns)
        vm.uc.context_restore(peer.context)
        self.assertEqual(vm.uc.reg_read(PC), peer.pc)
        if peer.pc != RETURN:
            s.clock.run(vm.uc, peer.pc, RETURN, 500000)
        self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 2 * (4 << 16))

    @unittest.skipUnless(hasattr(uclib, 'congeal_window_v1'), 'requires parallel caller support')
    def test_live_parent_drains_before_unmap_and_on_exception(self):
        # A mapping edit inside a synchronous host callback must complete
        # the worker before dropping the backing, even with a hot TLB.
        vm, s, peer = self.live_parent((0xf9400001, 0x17ffffff))
        p = s.parallel
        original = s.clock.run
        def edit(*args, **kwargs):
            self.assertTrue(vm.native_gate.window.live)
            vm.uc.mem_unmap(DATA, 4096)
            self.assertFalse(vm.native_gate.window.live)
            self.assertTrue(vm.native_gate.window.success)
            self.assertEqual(vm.native_gate.window.barrier, 1)
            raise ValueError('after drain')
        s.clock.run = edit
        try:
            with self.assertRaisesRegex(ValueError, 'after drain'):
                p.run_with_peers(s, CODE+512, RETURN, 500000)
        finally:
            s.clock.run = original
        self.assertIsNone(vm.native_gate.window)
        view = p.shared.views[1]
        self.assertIsNone(view.hook.current)
        self.assertFalse(view.clock.state.joined)
        # The old worker cannot restart on a stale view after the drain.
        with self.assertRaises(u.UcError) as caught:
            view.uc.emu_start(CODE+512, RETURN, count=1)
        self.assertEqual(caught.exception.errno, u.UC_ERR_ARG)

    def test_idle_map_identity_and_retirement(self):
        vm = workers(2, INC, same=False)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        shared = parallel.shared
        spec = parallel._imports(vm)
        addr = 0x90000
        memory = (ct.c_ubyte*8208)()
        ptr = (ct.addressof(memory)+15) & -16
        vm.uc.mem_map_ptr(addr, 4096, 3, ptr)
        entry = dict(address=addr, size=4096, handle=1, _worker_storage=(1, None),
                     _worker_mapping=(addr, 4096, ptr))
        vm.metal_abi = SimpleNamespace(buffers={2: entry})
        vm.encoder = SimpleNamespace()
        vm.metal_abi._transfer = object()
        self.assertFalse(shared.prepare(vm, spec, 2))
        vm.metal_abi._transfer = None
        for key in ('_presenting', 'readback_executor'):
            setattr(vm.encoder, key, object())
            self.assertFalse(shared.prepare(vm, spec, 2))
            setattr(vm.encoder, key, None)
        for key in ('borrowed', 'staging', 'localSharedDevice'):
            entry[key] = True
            self.assertFalse(shared.prepare(vm, spec, 2))
            del entry[key]
        self.assertTrue(shared.prepare(vm, spec, 2))
        first = shared.views[0].uc
        vm.uc.mem_write(addr, b'changed!')
        self.assertEqual(first.mem_read(addr, 8), b'changed!')
        first.mem_write(addr, b'visible!')
        self.assertEqual(vm.uc.mem_read(addr, 8), b'visible!')
        entry['_worker_mapping'] = (addr, 4096, ptr+4096)
        self.assertFalse(shared.prepare(vm, spec, 2))
        vm.uc.mem_unmap(addr, 4096)
        with self.assertRaises(u.UcError):
            first.emu_start(CODE+512, RETURN)
        vm.uc.mem_map_ptr(addr, 4096, 3, ptr+4096)
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertEqual(first.mem_read(addr, 8), bytes(8))
        vm.uc.mem_unmap(addr, 4096)
        vm.metal_abi.buffers.clear()
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertFalse(shared.mappings)
        with self.assertRaises(u.UcError):
            first.mem_read(addr, 1)

    @unittest.skipUnless(hasattr(uclib, 'congeal_sync_v2'), 'requires idle buffer support')
    def test_mismatched_or_aliasing_host_spans(self):
        for mode in ('length', 'address', 'host', 'readonly', 'alias', 'extra', 'omitted'):
            with self.subTest(mode=mode):
                vm = workers(2, INC, same=False)
                parallel = vm.scheduler.parallel
                self.addCleanup(parallel.close)
                addr = 0x90000
                memory = (ct.c_ubyte*12304)()
                ptr = (ct.addressof(memory)+15) & -16
                vm.uc.mem_map_ptr(addr, 4096, 1 if mode == 'readonly' else 3, ptr)
                entry = dict(address=addr, size=4096, handle=1, _worker_storage=(1, None))
                if mode == 'address':
                    entry['address'] += 4096
                if mode == 'length':
                    entry['size'] *= 2
                entry['_worker_mapping'] = (entry['address'], entry['size'], ptr+16 if mode == 'host' else ptr)
                vm.metal_abi = SimpleNamespace(buffers={2: entry})
                if mode in ('extra', 'alias', 'omitted'):
                    other = ptr+(1024 if mode == 'alias' else 4096)
                    if mode != 'extra':
                        vm.uc.mem_map_ptr(addr+8192, 4096, 3, other)
                    if mode != 'omitted':
                        vm.metal_abi.buffers[3] = dict(address=addr+8192, size=4096, handle=2,
                                                       _worker_storage=(2, None),
                                                       _worker_mapping=(addr+8192, 4096, other))
                self.assertFalse(parallel.shared.prepare(vm, parallel._imports(vm), 2))
                self.assertEqual(parallel.shared.views, [])

    @unittest.skipUnless(hasattr(uclib, 'congeal_sync_v2'), 'requires idle buffer views')
    def test_incremental_views_validate_edits_and_unmapped_aliases(self):
        from metal_abi import MetalABI, _worker_change
        from shared_workers import buffer_views

        vm = workers(2, INC, 30, same=False)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        shared, spec = parallel.shared, parallel._imports(vm)
        vm.metal_abi = metal = MetalABI.__new__(MetalABI)
        metal.page_size = 4096
        metal.buffers, metal.placements, metal.heaps = {}, {}, {77: 55}
        desc = dict(storageMode=0, size=12288, ranges={})
        vm.objects[77] = ['MTLHeap', desc, 1]
        backing = (ct.c_ubyte*12304)()
        data = (ct.addressof(backing)+15) & -16
        vm.encoder = SimpleNamespace()

        def add(i):
            addr, host = 0x90000 + 8192*i, data + 4096*i
            vm.uc.mem_map_ptr(addr, 4096, 3, host)
            span = desc['ranges'][i] = (4096*i, 4096*(i+1))
            metal.placements[i] = 77
            metal.buffers[i] = dict(address=addr, size=4096, handle=1+i,
                                    _worker_storage=(1+i, None), _worker_heap=(77, 55, span),
                                    _worker_mapping=(addr, 4096, host))
            _worker_change(metal, i)

        def check(accepted=True):
            self.assertEqual(shared.prepare(vm, spec, 2), accepted)
            if accepted:
                self.assertEqual(shared.mappings, buffer_views(vm))
                self.assertEqual(list(shared.table), [x for row in shared.mappings for x in row])
                self.assertEqual(shared.heap_views, len(metal.buffers))
            else:
                self.assertIsNone(buffer_views(vm))

        add(0)
        check()
        add(1)
        check()
        self.assertEqual(shared.table_updates, 1)
        self.assertEqual(shared.report()['incrementalRangeChecks'], 1)
        # A changed host span must not overlap an unchanged neighbor.
        prior = shared.index
        entry = metal.buffers[1]
        old = entry['_worker_mapping']
        entry['_worker_mapping'] = (*old[:2], data+16)
        _worker_change(metal, 1)
        check(False)
        self.assertIs(shared.index, prior)
        entry['_worker_mapping'] = old
        _worker_change(metal, 1)
        check()
        # An unordered exchange of two placements is safe once both old
        # intervals have been removed, even when a token occurs twice.
        for i in (1, 0):
            span = desc['ranges'][i] = (4096*(1-i), 4096*(2-i))
            metal.buffers[i]['_worker_heap'] = (77, 55, span)
            _worker_change(metal, i)
        _worker_change(metal, 1)
        check()
        self.assertEqual(shared.index.heaps[77][3].spans, [(0, 4096, 1), (4096, 8192, 0)])
        # Never publish partial changes on failure. A texture without a
        # CPU mapping can alias a previously mapped buffer in the same heap.
        prior = shared.table
        desc['ranges'][3] = (256, 1024)
        _worker_change(metal, 3)
        check(False)
        self.assertIs(shared.table, prior)
        del desc['ranges'][3]
        _worker_change(metal, 3)
        check()
        self.assertIs(shared.table, prior)
        metal.buffers[0]['handle'] = 99
        _worker_change(metal, 0)
        check(False)
        vm.uc.mem_unmap(0x90000, 4096)
        del metal.buffers[0], desc['ranges'][0], metal.placements[0]
        _worker_change(metal, 0)
        check()
        updates = shared.table_updates
        # A missing revision and an overflowing journal force full scans.
        add(2)
        metal.worker_epoch += 1
        check()
        for _ in range(4097):
            _worker_change(metal, 2)
        self.assertIsNone(metal._worker_edits)
        check()
        self.assertEqual(shared.table_updates, updates)
        vm.encoder.readback_executor = object()
        check(False)

    def test_disjoint_shared_heap_views(self):
        vm = workers(2, INC, 30, same=False)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        shared, spec = parallel.shared, parallel._imports(vm)
        addr = 0x90000
        memory = (ct.c_ubyte*8208)()
        ptr = (ct.addressof(memory)+15) & -16
        vm.uc.mem_map_ptr(addr, 4096, 3, ptr)
        entry = dict(address=addr, size=4096, handle=1, _worker_storage=(1, None),
                     _worker_mapping=(addr, 4096, ptr))
        desc = dict(storageMode=0, size=8192, ranges={2: (0, 4096), 3: (4096, 8192)})
        heap = 77
        vm.objects[heap] = ['MTLHeap', desc, 1]
        vm.metal_abi = m = SimpleNamespace(buffers={2: entry}, page_size=4096,
                                           heaps={heap: 55}, placements={2: heap, 3: heap})
        vm.encoder = SimpleNamespace()
        self.assertFalse(shared.prepare(vm, spec, 2))
        entry['_worker_heap'] = (heap, 55, (0, 4096))
        self.assertTrue(shared.prepare(vm, spec, 2))
        # No mappings change during these edits. A previous view cannot
        # be reused after an alias appears, even on an unmapped texture.
        for invalid in ((4095, 8192), (4096, 8193), (4096, 4096), (-1, 0)):
            desc['ranges'][3] = invalid
            self.assertFalse(shared.prepare(vm, spec, 2))
        desc['ranges'][3] = (4096, 8192)
        for invalid in ((0, 4095), (1, 4096), (0, 5120)):
            desc['ranges'][2] = invalid
            entry['_worker_heap'] = (heap, 55, invalid)
            self.assertFalse(shared.prepare(vm, spec, 2))
        desc['ranges'][2] = (0, 4096)
        entry['_worker_heap'] = (heap, 55, (0, 4096))
        m.heaps[heap] = 56
        self.assertFalse(shared.prepare(vm, spec, 2))
        m.heaps[heap] = 55
        desc['storageMode'] = 2
        self.assertFalse(shared.prepare(vm, spec, 2))
        desc['storageMode'] = 0
        self.assertTrue(shared.prepare(vm, spec, 2))
        m.worker_epoch = 1
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertGreater(shared.table_hits, 0)
        vm.encoder._presenting = object()
        self.assertFalse(shared.prepare(vm, spec, 2))
        vm.encoder._presenting = None
        desc['ranges'][4] = (1024, 4096)
        m.worker_epoch += 1
        self.assertFalse(shared.prepare(vm, spec, 2))
        del desc['ranges'][4]
        m.worker_epoch += 1
        self.assertTrue(shared.prepare(vm, spec, 2))
        del m.placements[2]
        m.worker_epoch += 1
        self.assertFalse(shared.prepare(vm, spec, 2))

    def test_sealed_jit_refreshes_on_permissions_and_icache(self):
        from unicorn.arm64_const import UC_ARM64_REG_LR as LR
        for native in (True, False):
            vm = workers(2, INC, native=native)
            parallel = vm.scheduler.parallel
            self.addCleanup(parallel.close)
            shared, spec = parallel.shared, parallel._imports(vm)
            jit = 0x94000
            vm.uc.mem_map(jit, 16384, 3)
            system = vm.extension
            system.guest_jit = True
            system.jit_ranges.add(jit)
            system.mapped[jit] = 16384

            def seal(n):
                # MOVZ x0,#n / RET. Only the parked parent may write here.
                vm.uc.mem_write(jit, struct.pack('<II', 0xd2800000 | (n << 5), 0xd65f03c0))
                system.protect_jit(False)

            group = [(vm.scheduler.threads[2+i], jit) for i in range(2)]

            def execute(n):
                jobs = []
                for thread, pc in group:
                    ctx = vm.uc.context_save()
                    ctx.reg_write(LR, RETURN)
                    jobs.append((ctx, pc, None))
                rows = shared.run(vm.scheduler, spec, group, jobs, RETURN, 200_000)
                self.assertEqual([row.context.reg_read(X0) for row in rows], [n, n])
                self.assertTrue(all(row.pc == RETURN for row in rows))

            self.assertFalse(shared.prepare(vm, spec, 2))
            seal(19)
            execute(19)
            old = shared.views[0].uc
            execute(19)
            self.assertIs(shared.views[0].uc, old)
            # No mapping change. An I-cache flush alone must still retire
            # every translated worker copy before another round.
            system.call('sys_icache_invalidate', jit, 8, 0, 0, 0, 0, 0, 0)
            execute(19)
            self.assertIsNot(shared.views[0].uc, old)
            self.assertEqual(shared.report()['jitRetirements'], 1)
            old = shared.views[0].uc
            system.protect_jit(True)
            self.assertFalse(shared.prepare(vm, spec, 2))
            with self.assertRaises(u.UcError):
                old.emu_start(jit, RETURN)
            seal(43)
            execute(43)
            self.assertIsNot(shared.views[0].uc, old)
            self.assertEqual(shared.report()['jitRounds'], 4)
            self.assertEqual(shared.report()['sharedFallbacks'], 0)
            group[1][0].jit_write = True
            self.assertIsNone(shared.run(vm.scheduler, spec, group, (), RETURN, 100_000))
            self.assertEqual(shared.report()['sharedFallbackReasons'], {'jitWriter': 1})
            group[1][0].jit_write = False
            system.threads.current.jit_write = True
            self.assertFalse(shared.prepare(vm, spec, 2))
            system.threads.current.jit_write = False
            vm.uc.mem_protect(jit+4096, 4096, 3)
            self.assertFalse(shared.prepare(vm, spec, 2))
            vm.uc.mem_unmap(jit, 16384)
            self.assertFalse(shared.prepare(vm, spec, 2))

    def test_dynamic_guest_loop_uses_real_shared_threads(self):
        from guest_parallel import SUM
        jit = 0x94000
        # B to a sealed guest loop, four different sum inputs.
        vm = workers(4, (0x14000000 | ((jit-CODE-512)//4),), 2_000_000, same=False)
        system = vm.extension
        system.guest_jit = True
        system.jit_ranges.add(jit)
        system.mapped[jit] = 16384
        vm.uc.mem_map(jit, 16384, 5)
        vm.uc.mem_write(jit, struct.pack('<%dI' % len(SUM), *SUM))
        result, _, stats = join(vm)
        self.assertEqual(result, [n*(n+1)//2 for n in range(2_000_000, 2_000_004)])
        self.assertGreater(stats['jitRounds'], 0)
        self.assertEqual(stats['sharedRounds'], stats['jitRounds'])
        self.assertEqual(stats['nativeRounds'], stats['sharedRounds'])
        self.assertEqual(stats['sharedFallbacks'], 0)
        self.assertEqual(stats['replayedSlices'], 0)
        self.assertGreaterEqual(stats['maxConcurrentEngines'], 2)

    def test_external_buffers_are_not_exposed(self):
        for mode in ('external', 'guestJIT', 'metal'):
            vm = workers(2, INC, 30, same=False)
            if mode == 'external':
                memory = (ct.c_ubyte*4096)()
                vm.uc.mem_map_ptr(0x90000, 4096, 3, ct.addressof(memory))
            elif mode == 'metal':
                vm.metal_abi = SimpleNamespace(buffers={5: dict(address=DATA+4096, size=128)})
            else:
                vm.extension.guest_jit = True
            values, _, report = join(vm)
            self.assertEqual(values, [31, 32])
            self.assertEqual(report['sharedSlices'], 0)
            self.assertGreater(report['sharedFallbacks'], 0)

    @unittest.skipUnless(hasattr(uclib, 'congeal_touch_v1'), 'requires precise shared data faults')
    def test_sparse_access(self):
        from reserved_vm import BASE, CHUNK, SparseVM

        for native in (True, False):
            for op, value in ((0xf9000261, 1), (0xf9400260, 0), (0xb9000261, 1), (0xb9400260, 0),
                              (0xf8000261, 1), (0xf8400260, 0)):
                with self.subTest(native=native, op=hex(op)):
                    # Each lane increments an ordinary counter before the
                    # fault. A replayed prefix would make the sum exceed 2.
                    vm = workers(2, (0xd2800021, 0xf8e10002, op, 0xf9400260, 0xd65f03c0), native=native)
                    sparse = vm.extension.sparse = SparseVM(vm.extension, 128 << 30)
                    self.assertEqual(sparse.reserve(78 << 30, 3), BASE)
                    vm.uc.reg_write(X0+19, BASE+CHUNK+128)
                    values, _, report = join(vm)
                    self.assertEqual(values, [value]*2)
                    self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 2)
                    self.assertEqual(report['sparseTouches'], 2)
                    self.assertEqual(report['sparseRounds'], report['sharedRounds'])
                    self.assertEqual(report['sharedFallbacks'], 0)
                    self.assertEqual(report['replayedSlices'], 0)
                    self.assertEqual(sparse.live, CHUNK)

    @unittest.skipUnless(hasattr(uclib, 'congeal_touch_v1'), 'requires precise shared data faults')
    def test_sparse_rejects_unproven_access(self):
        from reserved_vm import BASE, CHUNK, SparseVM
        for op, delta, prot, limit in (
                (0xf9000261, 0, 1, CHUNK),           # write to read-only
                (0xf9400260, 0, 0, CHUNK),           # read from guard
                (0xf9000261, 0, 3, CHUNK-1),         # backing limit
                (0xf9000261, CHUNK, 3, CHUNK),       # no reservation
                (0xf9000261, 3, 3, CHUNK),           # unaligned
                (0xa9000a61, 0, 3, CHUNK),           # STP can have side effects
                (0xf8e10262, 0, 3, CHUNK)):          # atomic
            with self.subTest(op=hex(op), offset=delta, prot=prot, limit=limit):
                vm = workers(2, (0xd2800021, 0xf8e10002, op, 0xd65f03c0))
                sparse = vm.extension.sparse = SparseVM(vm.extension, 128 << 30)
                vm.extension.map_limit = limit
                self.assertEqual(sparse.reserve(CHUNK, prot), BASE)
                vm.uc.reg_write(X0+19, BASE+delta)
                with self.assertRaises(u.UcError):
                    join(vm)
                self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 2)
                self.assertEqual(sparse.live, 0)

    @unittest.skipUnless(hasattr(uclib, 'congeal_touch_v1'), 'requires precise shared data faults')
    def test_sparse_partial_pair_is_fatal(self):
        from reserved_vm import BASE, CHUNK, SparseVM
        # STP may store the first word before discovering the missing
        # second page. Never reissue the instruction in a shared process.
        vm = workers(2, (0xd2800021, 0xf8e10002, 0xa9000661, 0xd65f03c0))
        sparse = vm.extension.sparse = SparseVM(vm.extension, 128 << 30)
        self.assertEqual(sparse.reserve(2*CHUNK, 3), BASE)
        self.assertTrue(sparse.touch(BASE, 8, 2))
        vm.uc.reg_write(X0+19, BASE+CHUNK-8)
        with self.assertRaises(u.UcError):
            join(vm)
        self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 2)
        self.assertEqual(sparse.live, CHUNK)

    @unittest.skipUnless(hasattr(uclib, 'congeal_wait_guard_v1'), 'requires guarded wait support')
    def test_guarded_wait_serializes_warm_load_store_atomic_and_import(self):
        from guest_scheduler import LR
        from shared_pool import CommandWait
        from submission_wait import Wait, WaitStats
        import time
        # LDR, STR, LDADDAL and an aligned pattern fill after an ordinary RAM store.
        for name, words in [('load', (0xf9400000,)), ('store', (0xf9000001,)),
                            ('atomic', (0xf8e10002,)), ('fill', (0xd61f0060,))]:
            with self.subTest(operation=name):
                vm = workers(2, (0xf9000081, *words, 0xd65f03c0))
                s = vm.scheduler
                self.addCleanup(s.parallel.close)
                shared, spec = s.parallel.shared, s.parallel._imports(vm)
                addr = 0x90000
                memory = (ct.c_ubyte*4112)()
                ptr = (ct.addressof(memory)+15) & -16
                value = ct.c_uint64.from_address(ptr)
                vm.uc.mem_map_ptr(addr, 4096, 3, ptr)
                vm.metal_abi = SimpleNamespace(buffers={2: dict(address=addr, size=4096, handle=1,
                    _worker_storage=(1, None), _worker_mapping=(addr, 4096, ptr))})
                vm.encoder = SimpleNamespace()
                vm.uc.mem_write(DATA+128, b'X'*16)
                self.assertTrue(shared.prepare(vm, spec, 2))
                peer = s.threads[2]
                ctx = vm.uc.context_save()
                marker = DATA+256
                def reset():
                    ctx.reg_write_batch([(X0, addr), (X0+1, DATA+128 if name == 'fill' else 5),
                                         (X0+2, 64), (X0+3, vm.stubs['_memset_pattern16']),
                                         (X0+4, marker), (LR, RETURN)])
                def run(wait):
                    reset()
                    return shared.run(s, spec, [(peer, CODE+512)], [(ctx, CODE+512, None)],
                                      RETURN, 200000, submission=wait)[0]
                # Warm the same worker's TB and TLB before installing a guard.
                reset()
                lane = shared.views[1]
                lane.uc.context_restore(ctx)
                if name != 'fill':
                    lane.clock.run(lane.uc, CODE+512, RETURN, 100000)
                value.value = 13
                vm.uc.mem_write(marker, bytes(8))
                log = []
                def backend(cb, scheduled):
                    time.sleep(.012)
                    log.append((cb, scheduled, value.value))
                    value.value = 41
                    return True
                wait = ct.CFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_bool)(backend)
                work = Wait.__new__(Wait)
                work.enc = SimpleNamespace(vm=SimpleNamespace(metal=SimpleNamespace(checked=self.assertTrue)))
                work.guard = CommandWait(ct.cast(wait, ct.c_void_p), 17, ct.cast(shared.pool.guarded, ct.c_void_p))
                work.stats, work.intervals = WaitStats(), []
                row = run(work)
                self.assertEqual(log, [(17, False, 13)])
                self.assertEqual(row.pc, RETURN)
                self.assertFalse(row.imports.trapped)
                self.assertEqual(work.stats.guards, 1)
                self.assertTrue(int.from_bytes(vm.uc.mem_read(marker, 8), 'little'))
                if name == 'load':
                    self.assertEqual(row.context.reg_read(X0), 41)
                elif name == 'atomic':
                    self.assertEqual(row.context.reg_read(X0+2), 41)
                    self.assertEqual(value.value, 46)
                elif name == 'store':
                    self.assertEqual(value.value, 5)
                else:
                    self.assertEqual(bytes(vm.uc.mem_read(addr, 64)), b'X'*64)

    def test_atomic_cache_rechecks_alignment_bounds_and_new_mappings(self):
        from guest_scheduler import LR
        # Use one non-native lane directly to control every resume. The
        # first LDADDAL primes the lookup. The second uses a different base.
        code = (0xd2800021, 0xf8e10002, 0xf8e10262, 0xd65f03c0)
        vm = workers(2, code, native=False)
        parallel = vm.scheduler.parallel
        self.addCleanup(parallel.close)
        shared, spec = parallel.shared, parallel._imports(vm)
        self.assertTrue(shared.prepare(vm, spec, 2))
        view = shared.views[0]
        uc = view.uc

        def run(second):
            uc.reg_write_batch([(X0, DATA), (X0+19, second), (LR, RETURN)])
            view.clock.run(uc, CODE+512, RETURN, 1_000_000)

        run(DATA+8184)
        self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA+8184, 8), 'little'), 1)
        for second, error in ((DATA+1, u.UC_ERR_WRITE_UNALIGNED),
                              (DATA+8192, u.UC_ERR_WRITE_UNMAPPED)):
            with self.assertRaises(u.UcError) as stop:
                run(second)
            self.assertEqual(stop.exception.errno, error)
        self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 3)
        vm.uc.mem_protect(DATA, 8192, 1)
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertIs(view, shared.views[0])
        with self.assertRaises(u.UcError) as stop:
            run(DATA)
        self.assertEqual(stop.exception.errno, u.UC_ERR_WRITE_PROT)
        self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 3)
        vm.uc.mem_unmap(DATA, 8192)
        vm.uc.mem_map(DATA, 8192, 3)
        vm.uc.mem_write(DATA, struct.pack('<Q', 40))
        self.assertTrue(shared.prepare(vm, spec, 2))
        self.assertIs(view, shared.views[0])
        run(DATA)
        self.assertEqual(int.from_bytes(vm.uc.mem_read(DATA, 8), 'little'), 42)

    def test_fault_does_not_replay_shared_write(self):
        for word in (0x90000, 0x90005, CODE):
            with self.subTest(address=word):
                vm = workers(2, (0xd2800021, 0xf8e10002, 0xf8e10262, 0xd65f03c0))
                if word == 0x90005:
                    vm.uc.mem_map(0x90000, 4096, 3)
                vm.uc.reg_write(X0+19, word)
                with self.assertRaises(u.UcError):
                    join(vm)
                self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 2)


def lock_trial(kind, count):
    """Four independent protected counters. Exclude VM creation and lock setup."""
    code = (0xaa1e03f8, 0xaa0003f5, 0xaa1903f7,                  # preserve LR, p and count
            0xaa1503e0, 0xd63f0260, 0xf94006b6, 0x910006d6, 0xf90006b6,
            0xaa1503e0, 0xd63f0280, 0xf10006f7, 0x54ffff01, 0xd65f0300)
    if kind not in ('mutex', 'rw') or not 1 <= count <= 5_000_000:
        raise ValueError('expected mutex or rw and 1 to 5000000 iterations')
    vm = workers(4, code, same=False)
    vm.native_gate.begin_slice()
    for i in range(4):
        key = DATA+i*4096
        if kind == 'rw':
            if vm.scheduler.call('pthread_rwlock_init', key, 0, 0, 0):
                raise RuntimeError('rwlock init failed')
        else:
            vm.scheduler.mutex[key] = 1
            vm.scheduler.unlock(key)
    prefix = 'pthread_'+('rwlock_' if kind == 'rw' else 'mutex_')
    lock = prefix+('wrlock' if kind == 'rw' else 'lock')
    unlock = prefix+'unlock'
    vm.uc.reg_write_batch([(X0+25, count), (X0+19, vm.stubs['_'+lock]), (X0+20, vm.stubs['_'+unlock])])
    values, elapsed, stats = join(vm)
    if (values != [0]*4 or vm.events[lock] != 4*count or vm.events[unlock] != 4*count
            or stats['sharedFallbacks'] or stats['replayedSlices']
            or any(struct.unpack('<Q', vm.uc.mem_read(DATA+i*4096+8, 8))[0] != count for i in range(4))):
        raise RuntimeError('incomplete shared pthread test')
    return dict(kind=kind, iterations=count, seconds=elapsed, parallel=stats)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--bench-lock':
        import json
        print(json.dumps(lock_trial(sys.argv[2], int(sys.argv[3]))))
    else:
        unittest.main()
