"""Exercise Metal lifetime imports through real ARM64 call stubs without a GPU."""
import ctypes as ct
import random
import time
from types import SimpleNamespace
import unittest

from guest_scheduler import CODE, LEFT, RETURN, X0, SchedulerGuest
from native_gate import ARC_PROBES, ARC_SLOTS, NativeResource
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
                self.assertEqual(vm.native_gate.ownership_counts(), (0, 1, 9))
                gate = vm.native_gate
                self.assertEqual(gate.state.inline_stores, 9 if gate.inline_data else 0)

    def test_data_transfer_rechecks_page_and_instrumentation(self):
        vm = resources()
        uc, gate = vm.uc, vm.native_gate

        def store(inline):
            before = gate.state.inline_stores
            invoke(vm, 'storeStrong', SLOT, BUF)
            self.assertEqual(vm.extension.get(SLOT), BUF)
            self.assertEqual(gate.state.inline_stores - before, int(gate.inline_data and inline))

        store(True)
        for perms in (1, 7, 3):
            uc.mem_protect(STACK, 4096, perms)
            store(perms == 3)
        for typ in (u.UC_HOOK_MEM_READ, u.UC_HOOK_MEM_WRITE, u.UC_HOOK_CODE, u.UC_HOOK_TLB_FILL):
            handle = uc.hook_add(typ, lambda *args: False)
            store(False)
            uc.hook_del(handle)
            invoke(vm, 'release', 0)  # Unicorn drains deferred hook removals at slice exit.
            store(True)
        # The Python wrapper lacks READ_AFTER support. Register through
        # the same 2.1.4 C ABI used by the launcher's slice counter.
        from unicorn.unicorn_py3.unicorn import uclib
        handle = ct.c_size_t()
        after = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_int, ct.c_uint64, ct.c_int,
                             ct.c_int64, ct.c_void_p)(lambda *args: None)
        self.assertEqual(uclib.uc_hook_add(uc._uch, ct.byref(handle), u.UC_HOOK_MEM_READ_AFTER,
                                           ct.cast(after, ct.c_void_p), None, 1, 0), 0)
        try:
            store(False)
        finally:
            self.assertEqual(uclib.uc_hook_del(uc._uch, handle), 0)
        invoke(vm, 'release', 0)
        store(True)
        # A reused address cannot retain the old page's host storage.
        uc.mem_unmap(STACK, 4096)
        external = (ct.c_ubyte * 4096)()
        uc.mem_map_ptr(STACK, 4096, 3, ct.addressof(external))
        store(False)
        uc.mem_unmap(STACK, 4096)
        uc.mem_map(STACK, 4096, 3)
        store(True)
        self.assertEqual(vm.objects[BUF][2], 4)
        self.assertEqual(bytes(external[32:40]), BUF.to_bytes(8, 'little'))

    def test_data_transfer_preserves_snapshot(self):
        vm = resources()
        uc = vm.uc
        # This stub makes no stack probes. Don't publish bounds to the
        # synthetic chkstk helper page after it has been snapshotted.
        vm.stack_bounds_address = None
        uc.ctl(u.UC_CTL_CONTEXT_MODE, u.UC_CTL_IO_WRITE,
               ct.c_int(u.UC_CTL_CONTEXT_CPU | u.UC_CTL_CONTEXT_MEMORY))
        snapshot = uc.context_save()
        invoke(vm, 'storeStrong', SLOT, BUF)
        self.assertEqual(vm.native_gate.state.inline_stores, 0)
        self.assertEqual(vm.extension.get(SLOT), BUF)
        uc.context_restore(snapshot)
        self.assertEqual(vm.extension.get(SLOT), 0)

    def test_data_transfer_keeps_mmio_on_interrupt(self):
        vm = resources()
        uc = vm.uc
        uc.mem_unmap(STACK, 4096)
        writes = []

        def write(_, offset, size, value, data):
            writes.append((offset, value.to_bytes(size, 'little')))

        uc.mmio_map(STACK, 4096, lambda *args: 0, None, write, None)
        invoke(vm, 'storeStrong', SLOT, BUF)
        self.assertEqual(vm.native_gate.state.inline_stores, 0)
        self.assertEqual(vm.objects[BUF][2], 2)
        self.assertEqual(writes[0][0], SLOT-STACK)
        self.assertEqual(b''.join(chunk for _, chunk in writes), BUF.to_bytes(8, 'little'))

    def test_collision_and_detach(self):
        vm = resources()
        a = vm.objects[BUF]
        self.assertIsInstance(a, NativeResource)
        stride = ARC_SLOTS << 4
        for i in range(1, ARC_PROBES+1):
            vm.next_id = BUF + i * stride
            other = vm.obj('MTLSamplerState', {})
            self.assertIsInstance(vm.objects[other], list if i == ARC_PROBES else NativeResource)
        invoke(vm, 'retain', other)
        self.assertEqual((a[2], vm.objects[other][2]), (1, 2))
        vm.ref(BUF, -1)
        # An empty primary slot must not hide any surviving alias.
        for i in range(1, ARC_PROBES):
            invoke(vm, 'retain', BUF + i * stride)
            self.assertEqual(vm.objects[BUF + i * stride][2], 2)
        vm.next_id += stride
        token = vm.obj('MTLBuffer', {})
        self.assertIsInstance(vm.objects[token], NativeResource)
        self.assertEqual(a[2], 0)
        invoke(vm, 'retain', token)
        vm.native_gate.forget(token)
        invoke(vm, 'release', token)
        self.assertEqual(tuple(vm.objects[token]), ('MTLBuffer', {}, 1))
        self.assertEqual(a[2], 0)
        self.assertEqual(vm.native_gate.ownership_counts(), (ARC_PROBES, 0, 0))

    def test_host_holds_detach_before_count_overflow_and_preserve_dispatch(self):
        vm = resources()
        obj = vm.objects[BUF]
        slot = obj.slot
        vm.objc.records[BUF] = object()
        self.assertEqual(vm.ref(BUF, 1), BUF)
        self.assertEqual(slot.refs, 1)
        vm.objc.records.clear()
        vm.abi.immortal.add(BUF)
        vm.abi.ref = lambda ptr, delta: ptr + delta
        self.assertEqual(vm.ref(BUF, -1), BUF-1)
        self.assertEqual(slot.refs, 1)
        vm.abi.immortal.clear()
        slot.refs = (1 << 64)-2
        vm.ref(BUF, 1)
        self.assertEqual(slot.refs, (1 << 64)-1)
        vm.ref(BUF, 1)
        self.assertIsNone(obj.slot)
        self.assertEqual((obj[2], slot.refs, slot.token), (1 << 64, 0, 0))
        vm.next_id = BUF + (ARC_SLOTS << 4)
        other = vm.obj('MTLBuffer', {})
        self.assertEqual(slot.token, other)
        vm.ref(BUF, -1)
        self.assertEqual((obj[2], slot.refs), ((1 << 64)-1, 1))
        vm.ref(other, -1)
        self.assertEqual(vm.drop, [other])
        self.assertNotIn(other, vm.objects)
        self.assertEqual((slot.token, slot.refs), (0, 0))

    def test_probe_wrap_and_reuse(self):
        vm = resources()
        stride = ARC_SLOTS << 4
        start = (HEAP & ~(stride-1)) + stride-16
        for i in range(ARC_PROBES):
            vm.next_id = start + i * stride
            token = vm.obj('MTLBuffer', {})
            self.assertIsInstance(vm.objects[token], NativeResource)
        vm.ref(start, -1)
        vm.next_id = start
        vm.obj('MTLTexture', {})
        for i in reversed(range(ARC_PROBES)):
            invoke(vm, 'retain', start + i * stride)
        for i in range(ARC_PROBES):
            self.assertEqual(vm.objects[start + i * stride][2], 2)
        self.assertEqual(vm.native_gate.ownership_counts(), (ARC_PROBES, 0, 0))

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
        # LEFT is ordinary, private RW memory outside the heap and stack.
        # The other write was unaligned and must still use the slow path.
        hits = int(vm.native_gate.inline_data)
        self.assertEqual(vm.native_gate.ownership_counts(), (0, 0, hits))
        self.assertEqual(vm.native_gate.state.inline_stores, hits)
        self.assertEqual(vm.objects[BUF][2], 4)

    def test_store_observes_pending_graphics(self):
        vm = resources()
        observed = []
        vm.pending_graphics = SimpleNamespace(
            interrupt=lambda name, *a, **k: observed.append((name, vm.extension.get(SLOT))) or False)
        invoke(vm, 'storeStrong', SLOT, BUF)
        invoke(vm, 'storeStrong', SLOT, 0)
        self.assertEqual([row for row in observed if row[0]], [('objc_storeStrong', 0), ('objc_storeStrong', BUF)])
        self.assertEqual(vm.native_gate.ownership_counts(), (0, 0, 0))
        self.assertEqual(vm.objects[BUF][2], 1)

    def test_store_external_mapping_and_clear(self):
        vm = resources()
        gate = vm.native_gate
        hits = 0

        def write(token, inline):
            nonlocal hits
            self.assertEqual(invoke(vm, 'storeStrong', LEFT, token), 0)
            hits += int(gate.inline_data and inline)
            self.assertEqual(gate.state.inline_stores, hits)
            self.assertEqual(vm.extension.get(LEFT), token)

        write(BUF, True)
        self.assertEqual(vm.objects[BUF][2], 2)
        write(BUF, True)
        self.assertEqual(vm.objects[BUF][2], 2)
        write(0, True)
        self.assertEqual(vm.objects[BUF][2], 1)
        write(0, True)
        # A callback may have retained a pointer even though the VA did not
        # change. The next attempt must classify the new backing again.
        vm.uc.mem_unmap(LEFT, 4096)
        external = (ct.c_ubyte * 4096)()
        vm.uc.mem_map_ptr(LEFT, 4096, 3, ct.addressof(external))
        write(TEX, False)
        self.assertEqual(bytes(external[:8]), TEX.to_bytes(8, 'little'))
        write(0, False)
        vm.uc.mem_unmap(LEFT, 4096)
        vm.uc.mem_map(LEFT, 4096, 3)
        write(TEX, True)
        invoke(vm, 'release', TEX)
        # The final release must observe the already cleared reference.
        vm.metal_abi.release_texture = lambda token: vm.drop.append((token, vm.extension.get(LEFT)))
        write(0, False)
        self.assertEqual(vm.drop, [(TEX, 0)])
        self.assertEqual(vm.events['objc_storeStrong'], 8)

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
            vm.encoder = SimpleNamespace(concurrent_encoders=set(), release_command=lambda cmd, data: None)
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
                self.assertEqual(vm.native_gate.all_arc_counts(), (0, n, 0, n, 0, n))
                self.assertEqual(host_counters(vm)['nativeObjCCalls'], vm.native_gate.objc_calls)

    def test_render_pass_instance_preserves_isa_and_owned_children(self):
        from encoder_abi import EncoderABI, PASS
        from objc_registry import ObjCRegistry, ClassInfo
        for native, host in ((False, True), (True, False), (True, True)):
            vm = resources(native)
            vm.encoder = EncoderABI(vm)
            vm.objc = registry = ObjCRegistry.__new__(ObjCRegistry)
            registry.vm, registry.owned_arrays, registry.classes = vm, {}, {PASS: 500}
            registry.weak_slots, registry.weak_targets = {}, {}
            registry.records = {500: ClassInfo(500, PASS, 504, 0, 16, False, host)}
            addresses = iter(range(HEAP+256, HEAP+1024, 32))
            vm.alloc = lambda n: next(addresses)
            ptr = registry.alloc_instance(500)
            self.assertEqual(vm.extension.get(ptr), 500)
            self.assertEqual(registry.class_of(ptr), 500)
            self.assertEqual(isinstance(vm.objects[ptr], NativeResource), native and host)
            vm.encoder._pass(ptr)
            colors, depth, stencil = registry.owned_arrays[ptr]
            color, = registry.owned_arrays[colors]
            invoke(vm, 'retain', ptr)
            invoke(vm, 'release', ptr)
            self.assertEqual(vm.objects[ptr][2], 1)
            self.assertEqual(vm.extension.get(ptr), 500)
            invoke(vm, 'release', ptr)
            for key in (ptr, color, colors, depth, stencil):
                self.assertNotIn(key, vm.objects)
            self.assertEqual(registry.owned_arrays, {})

    def test_return_pairs_in_one_slice(self):
        from unicorn.arm64_const import UC_ARM64_REG_X19 as X19
        for native in (False, True):
            vm = resources(native)
            calls = 4096
            # Keep the returned token in x0. Alternate offer and claim
            # without a scheduler or Python service between the imports.
            vm.code(512, 0xD63F0260, 0xD63F0280, 0xF10006B5, 0x54FFFFA1, 0xD65F02C0)
            vm.uc.reg_write_batch([(X0, BUF), (X19, vm.stubs['_objc_autoreleaseReturnValue']),
                                   (X19+1, vm.stubs['_objc_retainAutoreleasedReturnValue']),
                                   (X19+2, calls), (X19+3, RETURN)])
            vm.scheduler.run(CODE+512, RETURN, 3_000_000)
            self.assertEqual(vm.uc.reg_read(X0), BUF)
            self.assertEqual(vm.objects[BUF][2], 1)
            self.assertEqual(vm.scheduler.current.pending_return, 0)
            self.assertEqual(vm.events['objc_autoreleaseReturnValue'], calls)
            self.assertEqual(vm.events['objc_retainAutoreleasedReturnValue'], calls)
            if native:
                gate = vm.native_gate
                self.assertEqual(gate.all_arc_counts(), (0, 0, 0, 0, calls, calls))
                self.assertEqual(gate.state.inline_calls, 2*calls if gate.inline else 0)
                self.assertEqual(host_counters(vm)['nativeObjCCalls'], 2*calls)
                self.assertEqual(gate.nil_arc_calls, 0)
            invoke(vm, 'release', BUF)
            self.assertEqual(vm.drop, [BUF])

    def test_return_claim_lifetime_miss_and_pool(self):
        offer, claim = 'autoreleaseReturnValue', 'retainAutoreleasedReturnValue'
        guests = [resources(b) for b in (False, True)]
        for vm in guests:
            thread = vm.scheduler.current
            self.assertEqual(invoke(vm, offer, BUF), BUF)
            self.assertEqual(thread.pending_return, BUF)
            # Mismatch consumes the pending token and retains the other one.
            self.assertEqual(invoke(vm, claim, TEX), TEX)
            self.assertEqual((thread.pending_return, vm.objects[TEX][2]), (0, 2))
            invoke(vm, offer, BUF)
            invoke(vm, 'release', 0)
            self.assertEqual(thread.pending_return, 0)
            invoke(vm, claim, BUF)
            self.assertEqual(vm.objects[BUF][2], 2)
            invoke(vm, offer, BUF)
            invoke(vm, offer, TEX)
            self.assertEqual(thread.pending_return, TEX)
            invoke(vm, claim, TEX)
            self.assertEqual((thread.pending_return, vm.objects[TEX][2]), (0, 2))
            vm.pools.append((123, []))
            invoke(vm, offer, BUF)
            self.assertEqual(thread.pending_return, 0)
            invoke(vm, claim, BUF)
            self.assertEqual(vm.objects[BUF][2], 3)
            self.assertEqual(vm.pools.pop(), (123, [BUF]))
            vm.ref(BUF, -1)
            # A same-slot collision must not claim a different object.
            for i in range(1, ARC_PROBES+1):
                vm.next_id = BUF + i * (ARC_SLOTS << 4)
                other = vm.obj('MTLTexture', {})
            invoke(vm, offer, BUF)
            invoke(vm, claim, other)
            self.assertEqual((thread.pending_return, vm.objects[other][2]), (0, 2))
            invoke(vm, offer, other)
            invoke(vm, claim, other)
            self.assertEqual((thread.pending_return, vm.objects[other][2]), (0, 2))
        self.assertEqual(guests[0].events, guests[1].events)
        self.assertEqual(guests[1].native_gate.all_arc_counts()[4:], (4, 1))

    def test_return_claim_switches_thread_cells(self):
        from threads import Thread
        vm = resources()
        gate = vm.native_gate
        main = vm.scheduler.main
        worker = Thread(2, STACK, 4096, 0)

        # Execute isolated slices at two distinct context boundaries.
        def step(thread, name, token):
            vm.scheduler.current = thread
            vm.pools = thread.pools
            vm.uc.reg_write_batch([(X0, token), (LR, RETURN)])
            gate.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs['_objc_'+name], RETURN)
            finally:
                gate.collect()
            self.assertEqual(vm.uc.reg_read(X0), token)

        step(main, 'autoreleaseReturnValue', BUF)
        step(worker, 'autoreleaseReturnValue', TEX)
        self.assertEqual((main.pending_return, worker.pending_return), (BUF, TEX))
        step(main, 'retainAutoreleasedReturnValue', BUF)
        self.assertEqual((main.pending_return, worker.pending_return), (0, TEX))
        step(worker, 'retainAutoreleasedReturnValue', TEX)
        self.assertEqual((main.pending_return, worker.pending_return), (0, 0))
        self.assertEqual(gate.all_arc_counts(), (0, 0, 0, 0, 2, 2))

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
