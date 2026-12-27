"""Exercise Metal lifetime imports through real ARM64 call stubs without a GPU."""
import random
import time
from types import SimpleNamespace
import unittest

from guest_scheduler import CODE, LEFT, RETURN, X0, SchedulerGuest
from native_gate import ARC_SLOTS, NativeResource
from runner import host_counters
from runtime import HEAP, LR, STACK, u
from swift_abi import SwiftABI

BUF = HEAP+64
TEX = HEAP+128
SLOT = STACK+32


def resources(native=True):
    vm = SchedulerGuest(native=native, resources=True)
    vm._argument_batch()
    vm.uc.mem_map(HEAP, 4096, 3)
    vm.uc.mem_map(STACK, 4096, 3)
    vm.heap_size = 4096
    vm.extension.put = SwiftABI.put.__get__(vm)
    vm.extension.arc_returns = True
    vm.extension.thread_start_ns = time.thread_time_ns()
    vm.abi.functions = set()
    vm.abi.immortal = set()
    vm.objc.records = {}
    vm.objc.drop_refs = lambda p: None
    vm.swift = {}
    vm.pipeline = vm.encoder = None
    vm.metal_labels = {}
    vm.drop = []
    vm.metal_abi = SimpleNamespace(release_texture=vm.drop.append, release_buffer=vm.drop.append)
    vm.alloc = lambda n: vm.next_id
    vm.next_id = BUF
    vm.obj('MTLBuffer', {})
    vm.next_id = TEX
    vm.obj('MTLTexture', {})
    return vm


def invoke(vm, op, *values):
    regs = [(X0+i, v) for i, v in enumerate(values)]
    vm.uc.reg_write_batch([*regs, (LR, RETURN)])
    vm.scheduler.run(vm.stubs['_objc_'+op], RETURN, 1_000_000)
    return vm.uc.reg_read(X0)


class ResourceCases(unittest.TestCase):
    def test_count_sharing_and_last_release(self):
        for native in (False, True):
            vm = resources(native)
            for token in (BUF, TEX):
                self.assertEqual(invoke(vm, 'retain', token), token)
                self.assertEqual(vm.objects[token][2], 2)
                self.assertEqual(vm.message(token, 'retainCount', 0, 0), 2)
                vm.ref(token, 1)
                self.assertEqual(invoke(vm, 'release', token), 0)
                self.assertEqual(vm.objects[token][2], 2)
                vm.ref(token, -1)
                self.assertEqual(invoke(vm, 'release', token), 0)
                self.assertNotIn(token, vm.objects)
                with self.assertRaisesRegex(ValueError, 'unrecognized object'):
                    invoke(vm, 'retain', token)
            self.assertEqual(vm.drop, [BUF, TEX])
            if native:
                self.assertEqual(vm.native_gate.ownership_counts(), (2, 2, 0))
                self.assertEqual(vm.native_gate.nil_arc_calls, 0)
                self.assertEqual(vm.native_gate.objc_calls, 8)

    def test_store_order_alias_and_last_release(self):
        for native in (False, True):
            vm = resources(native)
            for p in (SLOT, HEAP+352):
                self.assertEqual(invoke(vm, 'storeStrong', p, BUF), 0)
                self.assertEqual(vm.extension.get(p), BUF)
                self.assertEqual(vm.objects[BUF][2], 2)
                invoke(vm, 'storeStrong', p, BUF)
                self.assertEqual(vm.objects[BUF][2], 2)
                invoke(vm, 'storeStrong', p, TEX)
                self.assertEqual((vm.objects[BUF][2], vm.objects[TEX][2]), (1, 2))
                invoke(vm, 'storeStrong', p, 0)
                self.assertEqual(vm.objects[TEX][2], 1)
            invoke(vm, 'storeStrong', SLOT, BUF)
            invoke(vm, 'release', BUF)
            vm.metal_abi.release_buffer = lambda token: vm.drop.append((token, vm.extension.get(SLOT)))
            invoke(vm, 'storeStrong', SLOT, TEX)
            self.assertEqual(vm.drop, [(BUF, TEX)])
            self.assertEqual(vm.events['objc_storeStrong'], 10)
            if native:
                self.assertEqual(vm.native_gate.ownership_counts(), (0, 1, 7))

    def test_collision_and_detach(self):
        vm = resources()
        a = vm.objects[BUF]
        self.assertIsInstance(a, NativeResource)
        other = BUF + (ARC_SLOTS << 4)
        vm.next_id = other
        vm.obj('MTLSamplerState', {})
        self.assertIs(type(vm.objects[other]), list)
        invoke(vm, 'retain', other)
        self.assertEqual((a[2], vm.objects[other][2]), (1, 2))
        vm.ref(BUF, -1)
        vm.next_id += ARC_SLOTS << 4
        token = vm.obj('MTLBuffer', {})
        self.assertIsInstance(vm.objects[token], NativeResource)
        self.assertEqual(a[2], 0)
        invoke(vm, 'retain', token)
        vm.native_gate.forget(token)
        invoke(vm, 'release', token)
        self.assertEqual(tuple(vm.objects[token]), ('MTLBuffer', {}, 1))
        self.assertEqual(a[2], 0)
        self.assertEqual(vm.native_gate.ownership_counts(), (1, 0, 0))

    def test_bounds_unknown_and_pending_state(self):
        vm = resources()
        vm.extension.threads.current.pending_return = BUF
        invoke(vm, 'retain', BUF)
        self.assertEqual(vm.extension.threads.current.pending_return, 0)
        for addr in (LEFT, SLOT+1):
            invoke(vm, 'storeStrong', addr, BUF)
            self.assertEqual(vm.extension.get(addr), BUF)
        for addr in (HEAP + 4096, STACK + 4096, (1<<64)-8):
            with self.assertRaises(u.UcError):
                invoke(vm, 'storeStrong', addr, TEX)
            self.assertEqual(vm.objects[TEX][2], 1)
        with self.assertRaisesRegex(ValueError, 'unrecognized object'):
            invoke(vm, 'storeStrong', HEAP+256, 0xdead)
        self.assertEqual(vm.extension.get(HEAP+256), 0)
        self.assertEqual(vm.native_gate.ownership_counts(), (0, 0, 0))
        self.assertEqual(vm.objects[BUF][2], 4)

    def test_final_release_can_redirect(self):
        vm = resources()
        vm.metal_abi.release_buffer = lambda p: vm.callbacks.deallocators.append(p)
        def drain():
            self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(vm.callbacks.deallocators.pop(), BUF)
            vm.branch(CODE+64, 5)
        vm.callbacks.drain_deallocators = drain
        self.assertEqual(invoke(vm, 'release', BUF), 12)
        self.assertEqual(vm.native_gate.ownership_counts(), (0, 0, 0))

    def test_autoreleased_returns_and_encoder_lifetimes(self):
        from native_gate import ARC_OBJECTS
        for native in (False, True):
            vm = resources(native)
            vm.encoder = SimpleNamespace(concurrent_encoders=set())
            vm.objc.drop_refs = vm.drop.append
            for i, (kind, factory) in enumerate(ARC_OBJECTS.items()):
                vm.next_id = HEAP + 256 + 32*i
                token = vm.obj(kind, 41 if factory is int else factory())
                obj = vm.objects[token]
                if native:
                    self.assertIsInstance(obj, NativeResource)
                vm.extension.threads.current.pending_return = token
                retain = 'retainAutoreleasedReturnValue'
                self.assertEqual(invoke(vm, retain, token), token)
                self.assertEqual(obj[2], 1)
                self.assertEqual(vm.extension.threads.current.pending_return, 0)
                self.assertEqual(invoke(vm, retain, token), token)
                self.assertEqual(obj[2], 2)
                self.assertEqual(invoke(vm, 'release', token), 0)
                self.assertEqual(obj[2], 1)
                self.assertEqual(invoke(vm, 'release', token), 0)
                self.assertNotIn(token, vm.objects)
                self.assertEqual(vm.drop[-1], token)
                self.assertEqual(obj[2], 0)
                if native:
                    self.assertIsNone(obj.slot)
            n = len(ARC_OBJECTS)
            self.assertEqual(vm.events['objc_retainAutoreleasedReturnValue'], 2*n)
            self.assertEqual(vm.events['objc_release'], 2*n)
            if native:
                self.assertEqual(vm.native_gate.all_arc_counts(), (0, n, 0, n))
                self.assertEqual(host_counters(vm)['nativeObjCCalls'], vm.native_gate.objc_calls)

    def test_randomized_sequence(self):
        rng = random.Random(339)
        guests = [resources(b) for b in (False, True)]
        for _ in range(450):
            p = rng.choice((BUF, TEX))
            if rng.randrange(2):
                op, args = 'storeStrong', (SLOT+8*rng.randrange(16), rng.choice((0, BUF, TEX)))
            elif rng.randrange(2) and guests[0].objects[p][2] > 20:
                op, args = 'release', (p,)
            else:
                op, args = 'retain', (p,)
            results = [invoke(v, op, *args) for v in guests]
            self.assertEqual(*results)
            self.assertEqual(*(tuple(v.objects[k][2] for k in (BUF, TEX)) for v in guests))
            self.assertEqual(*(bytes(v.uc.mem_read(SLOT, 128)) for v in guests))
        left, right = guests
        self.assertEqual(left.events, right.events)
        self.assertGreater(sum(right.native_gate.ownership_counts()), 200)
        self.assertEqual(host_counters(right)['nativeObjCCalls'], right.native_gate.objc_calls)


if __name__ == '__main__':
    unittest.main()
