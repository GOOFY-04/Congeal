"""Run synthetic ARM64 render sends against the checked encoder, without a GPU."""
from collections import deque
from types import SimpleNamespace
import unittest

from guest_scheduler import CODE, LEFT, RETURN, SchedulerGuest, X0
from encoder_abi import BUFFERS, CMD, COMPUTE, ENC, INDEXED_INDIRECT, INDIRECT, OFFSETS, EncoderABI
from objc_registry import ObjCRegistry

RECEIVER, COMMAND, PIPELINE, VERTICES, INDICES, ARGUMENTS = range(100, 106)
INDEXED, SIMPLE, BIND, FRAGMENT, OFFSET, FRAG_OFFSET, END = range(200, 207)
SELECTORS = dict(zip(range(INDEXED, END + 1), (INDEXED_INDIRECT, INDIRECT, *BUFFERS, *OFFSETS, 'endEncoding')))


def fixture(native=True, retained=True, resources=False, *, cpu_model=None):
    vm = SchedulerGuest(native=native, resources=resources, cpu_model=cpu_model)
    vm._argument_batch()
    vm.last_selectors = deque(maxlen=24)
    vm.transitions = []
    vm.abi.immortal = set()
    vm.swift = {}
    vm.objc = registry = ObjCRegistry.__new__(ObjCRegistry)
    registry.vm, registry.registered, registry.records, registry.classes = vm, True, {}, {}
    registry._selector_names, registry._implementations, registry.selectors = SELECTORS.copy(), {}, {}
    vm.metal_functions = {7: 'vertex', 8: 'fragment'}
    state = dict(device=1, encoder=RECEIVER, pipeline=PIPELINE, retainedReferences=int(retained),
                 records=[], draws=[], uniforms={}, buffers={})
    vm.objects.update({
        RECEIVER: [ENC, COMMAND, 1], COMMAND: [CMD, state, 1],
        PIPELINE: ['MTLRenderPipelineState', dict(device=1, topology=3, vertexFunction=7, fragmentFunction=8), 2],
    })
    vm.metal_abi = SimpleNamespace(buffers={})
    for ptr in (VERTICES, INDICES, ARGUMENTS):
        vm.objects[ptr] = ['MTLBuffer', dict(device=1, length=1 << 22), 1]
        vm.metal_abi.buffers[ptr] = dict(handle=ptr + (1 << 34))
    vm.encoder = EncoderABI(vm)
    vm.encoder.active[COMMAND] = {PIPELINE}
    if not retained:
        vm.encoder.borrowed[COMMAND] = {}
    return vm, state


def invoke(vm, calls, count=1, step=0, *, receivers=None):
    # mov x0,#receiver / mov x1,#selector / ... / blr x22
    # Use x20 as the variable offset. Accumulate return codes in x21.
    insns = []
    for j, call in enumerate(calls):
        receiver = RECEIVER if receivers is None else receivers[j]
        for i, arg in enumerate((receiver, *call)):
            if arg is None:
                insns.append(0xAA1403E0 | i)
            elif arg == (1 << 64) - 4:
                insns.append(0x92800060 | i)  # movn xi, #3
            elif arg == LEFT:
                insns.append(0xD2A00020 | i)  # mov xi, #0x10000
            else:
                assert 0 <= arg < 65536
                insns.append(0xD2800000 | (arg << 5) | i)
        insns.extend((0xD63F02C0, 0x8B0002B5))
    insns.extend((0x91000294 | step << 10, 0xF10006F7))  # add x20, x20, #step / subs x23, x23, #1
    insns.extend((0x54000001 | ((-len(insns) & 0x7FFFF) << 5), 0xD65F0300))  # b.ne loop / ret x24
    # Rewriting a previously translated loop at the same PC must also
    # invalidate its cached blocks, especially when the new sequence shrinks.
    capacity = getattr(vm, '_render_code_size', 4096)
    required = (640 + 4*len(insns) + 4095) & ~4095
    if required > capacity:
        vm.uc.mem_map(CODE+capacity, required-capacity, 5)
        capacity = vm._render_code_size = required
    # Each newly appended mapping can have non-contiguous backing RAM.
    # The stock engine translates only the start of a removal request.
    for pos in range(0, capacity, 4096):
        vm.uc.ctl_remove_cache(CODE+max(640, pos), CODE+pos+4096)
    vm.code(640, *insns)
    vm.uc.reg_write_batch([(X0+20, 0), (X0+21, 0), (X0+22, vm.stubs['_objc_msgSend']),
                           (X0+23, count), (X0+24, RETURN)])
    vm.scheduler.run(CODE+640, RETURN, 60_000_000)
    return vm.uc.reg_read(X0+21)


DRAW = (INDEXED, 3, 1, INDICES, 4, ARGUMENTS, None)
DRAW_SIMPLE = (SIMPLE, 3, ARGUMENTS, None)
BIND_VERTEX = (BIND, VERTICES, None, 2)
BIND_FRAGMENT = (FRAGMENT, VERTICES, None, 3)


def snapshot(vm, state):
    return (b''.join(bytes(r) for r in state['records']), state['draws'], state['buffers'], state['uniforms'],
            vm.encoder.active[COMMAND], {k: v[2] for k, v in vm.objects.items()}, vm.events, vm.last_selectors)


BIND_COMPUTE, UPDATE_COMPUTE = 301, 302
BUF_A, BUF_B, BUF_C = 0x1000, 0x1020, 0x1040
SET_BUFFER = 'setBuffer:offset:atIndex:'
FIRST = (BIND_COMPUTE, BUF_A, None, 1)
SECOND = (BIND_COMPUTE, BUF_B, 8, 3)
THIRD = (BIND_COMPUTE, BUF_C, 151, 2)


def bind_and_release(vm, calls):
    # Keep the sends and a potential final release in the same translated slice.
    code = []
    for call in calls:
        for reg, v in enumerate((RECEIVER, *call)):
            code.append(0xD2800000 | ((v or 0) << 5) | reg)
        code.append(0xD63F02C0)
    code.extend((0xD2800000 | (BUF_A << 5), 0xD63F02E0, 0xD65F0300))
    vm.code(2048, *code)
    vm.uc.reg_write_batch([(X0+22, vm.stubs['_objc_msgSend']),
                           (X0+23, vm.stubs['_objc_release']), (X0+24, RETURN)])
    vm.scheduler.run(CODE+2048, RETURN, 60_000_000)


def compute_fixture(native=True, retained=True, *, cpu_model=None):
    vm, state = fixture(native, retained, resources=True, cpu_model=cpu_model)
    vm.heap_size = 4096
    vm.objects[RECEIVER][0] = COMPUTE
    vm.objc._selector_names.update({BIND_COMPUTE: SET_BUFFER, UPDATE_COMPUTE: 'setBufferOffset:atIndex:'})
    state['computeBindings'] = {}
    for ptr in (BUF_A, BUF_B, BUF_C):
        vm.alloc = lambda size: ptr
        vm.obj('MTLBuffer', dict(device=1, length=4096))
        vm.metal_abi.buffers[ptr] = dict(handle=ptr + (1 << 34))
    return vm, state


# Exercise the same SVC path with combinations of operations. The synthetic
# inputs include full 64-bit MTLSize values, reused offsets and multiple holds.
PIPE_A, PIPE_B, TEX, SAMP = 0x1100, 0x1120, 0x1140, 0x1160
GRID, LANES, LIST = 0x1200, 0x1220, 0x1240
SET_PIPE, SET_TEX, SET_SAMP, GROUPS, THREADS, INDIRECT_GRID, BARRIER, SCOPE = range(303, 311)
MIXED = ((SET_PIPE, PIPE_A), FIRST, SECOND, (UPDATE_COMPUTE, 16, 3),
         (SET_TEX, TEX, 4), (SET_SAMP, SAMP, 3), (GROUPS, GRID, LANES),
         (BARRIER, LIST, 3), (SET_PIPE, PIPE_B), (INDIRECT_GRID, BUF_A, 8, LANES),
         (SCOPE, 2), (THREADS, GRID, LANES))


def mixed_fixture(native=True, retained=True, *, cpu_model=None):
    import struct
    from native_gate import COMPUTE_OPS
    vm, state = compute_fixture(native, retained, cpu_model=cpu_model)
    vm.objc._selector_names.update(dict(enumerate(COMPUTE_OPS, BIND_COMPUTE)))
    vm.uc.mem_map(0x1000, 4096, 3)
    vm.uc.mem_write(GRID, struct.pack('<3Q', 2**34+1, 2, 1))
    vm.uc.mem_write(LANES, struct.pack('<3Q', 4, 2, 1))
    vm.uc.mem_write(LIST, struct.pack('<4Q', BUF_A, BUF_B, TEX, SAMP))
    vm.scheduler.current.stack = 0x1000
    vm.scheduler.current.size = 4096
    vm.metal_abi.textures = {TEX: 0x11110000}
    vm.pipeline = SimpleNamespace(compute={PIPE_A: 0x11112222, PIPE_B: 0x22223333}, native=lambda ptr: ptr+500)
    for token, kind in ((PIPE_A, 'MTLComputePipelineState'), (PIPE_B, 'MTLComputePipelineState'),
                        (TEX, 'MTLTexture'), (SAMP, 'MTLSamplerState')):
        vm.alloc = lambda n: token
        vm.obj(kind, dict(device=1))
    return vm, state


LOCK, UNLOCK, TRY_LOCK, MAX_THREADS, WIDTH = range(510, 515)
NSLOCK = 0x1a00


def host_fixture(native=True, retained=True):
    from appkit import AppKit
    from native_gate import HOST_OPS
    from objc_registry import ClassInfo
    from pipeline_abi import PipelineABI
    vm, state = mixed_fixture(native, retained)
    vm.kit = AppKit.__new__(AppKit)
    vm.kit.vm, vm.kit.objc = vm, vm.objc
    vm.objc._selector_names.update(dict(enumerate(HOST_OPS, LOCK)))
    vm.objc.classes['NSLock'] = 0x1b00
    vm.objc.records[0x1b00] = ClassInfo(0x1b00, 'NSLock', 0, 0, 16, False, True)
    vm.objects[NSLOCK] = ['NSLock', None, 1]
    vm.kit._initialize(NSLOCK)
    vm.metal_abi.send = lambda *_: NotImplemented
    pipeline = PipelineABI.__new__(PipelineABI)
    pipeline.vm, pipeline.compute = vm, vm.pipeline.compute
    vm.pipeline = pipeline
    for token, maximum, width in ((PIPE_A, 512, 32), (PIPE_B, 1024, 64)):
        vm.objects[token][1].update(maxTotalThreadsPerThreadgroup=maximum, threadExecutionWidth=width)
    return vm, state


class ComputeImports(unittest.TestCase):
    def test_inline_host_sends_preserve_interleaved_compute_order(self):
        calls = ((SET_PIPE, PIPE_A), (LOCK,), (TRY_LOCK,), (UNLOCK,), (MAX_THREADS,), (WIDTH,),
                 (SET_PIPE, PIPE_B), (TRY_LOCK,), (UNLOCK,), (WIDTH,), (MAX_THREADS,), FIRST,
                 (GROUPS, GRID, LANES), (SCOPE, 2))
        targets = (RECEIVER, NSLOCK, NSLOCK, NSLOCK, PIPE_A, PIPE_A,
                   RECEIVER, NSLOCK, NSLOCK, PIPE_B, PIPE_B, RECEIVER, RECEIVER, RECEIVER)
        for retained in (True, False):
            vm, state = host_fixture(retained=retained)
            control, checked = host_fixture(False, retained)
            for count in (1, 2, 128):
                for guest in (vm, control):
                    self.assertEqual(invoke(guest, calls, count, receivers=targets), 1633*count)
                self.assertEqual(snapshot(vm, state), snapshot(control, checked))
                # The checked trap also logs raw import tuples. Compare the
                # complete message tail against the actual receiver sequence.
                expected = ['msg ' + vm.objc.selector_name(call[0]) + ' ' + hex(receiver)
                            for call, receiver in zip(calls, targets)]
                self.assertEqual(list(vm.recent), (expected*count)[-vm.recent.maxlen:])
                self.assertEqual(vm.objects[NSLOCK][1]['guard'].owner, 0)
            g = vm.native_gate
            self.assertEqual(g.host.used, 0)
            self.assertEqual(g.objc_calls, len(calls)*131)
            if g.inline:
                self.assertGreater(g.host.queries, 500)
                self.assertGreater(g.host.locks, 635)
            self.assertEqual(vm.events['msg.tryLock'], 262)
            self.assertEqual(vm.events['msg.unlock'], 262)
            self.assertEqual(vm.events['msg.maxTotalThreadsPerThreadgroup'], 262)

    def test_inline_lock_contends_yields_and_hands_off(self):
        from guest_scheduler import Thread, LR
        import time
        vm, state = host_fixture()
        g, s = vm.native_gate, vm.scheduler
        s.slice_end = time.monotonic()+30
        one, two = s.main, Thread(2, 0, 0, 0)
        s.threads[two.ident] = two
        cell = vm.objects[NSLOCK][1]['guard']

        def send(t, op):
            s.current = t
            vm.uc.reg_write_batch([(X0, NSLOCK), (X0+1, op), (LR, RETURN)])
            g.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs['_objc_msgSend'], RETURN)
                return vm.uc.reg_read(X0)
            finally:
                g.collect()

        for op in (LOCK, TRY_LOCK, UNLOCK, LOCK):
            self.assertEqual(send(one, op), 0)
        self.assertEqual(g.host.locks, int(g.inline))
        self.assertEqual(send(two, TRY_LOCK), 0)
        before = g.host.locks
        self.assertEqual(send(two, LOCK), 0)
        self.assertEqual(two.wait[:2], ('nslock', NSLOCK))
        self.assertEqual((cell.owner, cell.waiters), (one.ident, 1))
        self.assertEqual(send(one, UNLOCK), 0)
        self.assertIs(s.ready.popleft(), two)
        self.assertFalse(two.wait)
        self.assertEqual((cell.owner, cell.waiters), (two.ident, 0))
        self.assertEqual(g.host.locks, before)
        self.assertEqual(send(two, UNLOCK), 0)
        self.assertEqual(g.host.locks, before+int(g.inline))
        self.assertEqual((cell.owner, cell.waiters), (0, 0))
        self.assertEqual(vm.events['objc_msgSend'], 8)
        self.assertEqual(vm.events['msg.unlock'], 3)
        self.assertEqual(g.objc_calls, 8)

    def test_mutable_lock_selector_and_guest_pipeline_class_do_not_inline(self):
        from objc_registry import ClassInfo
        vm, state = host_fixture()
        vm.objc.classes['MTLComputePipelineState'] = 0x1c00
        vm.objc.records[0x1c00] = ClassInfo(0x1c00, 'MTLComputePipelineState', 0, 0, 16, False, False)
        for key in ('lock', 'tryLock'):
            vm.uc.mem_write(LEFT, key.encode()+b'\0')
            self.assertEqual(invoke(vm, ((LEFT,), (UNLOCK,), (WIDTH,)), 16,
                                    receivers=(NSLOCK, NSLOCK, PIPE_A)), (32+int(key == 'tryLock'))*16)
        self.assertEqual(vm.native_gate.host.queries, 0)
        self.assertFalse(vm.native_gate.host.selectors[0])
        self.assertFalse(vm.native_gate.host.selectors[2])
        self.assertEqual(vm.events['msg.lock'], 16)
        self.assertEqual(vm.events['msg.tryLock'], 16)

    def test_registering_a_guest_class_forgets_learned_operations(self):
        from objc_registry import ClassInfo
        vm, state = host_fixture()
        calls = ((LOCK,), (UNLOCK,), (WIDTH,))
        targets = (NSLOCK, NSLOCK, PIPE_A)
        self.assertEqual(invoke(vm, calls, 3, receivers=targets), 96)
        host = vm.native_gate.host
        queries = host.queries
        if vm.native_gate.inline:
            self.assertEqual(queries, 2)
        cls = 0x1e00
        vm.objc.pending_pairs = {cls: (ClassInfo(cls, 'MTLComputePipelineState', 0, 0, 16, False, False),)}
        vm.objc.dynamic_classes = set()
        vm.objc.register_pair(cls)
        self.assertFalse(any(host.selectors))
        self.assertFalse(host.guard)
        self.assertEqual(invoke(vm, calls, 4, receivers=targets), 128)
        self.assertEqual(host.queries, queries)

    def test_host_sends_drop_lock_identity_and_pipeline_values_on_reuse(self):
        vm, state = host_fixture()
        g = vm.native_gate
        calls, targets = ((LOCK,), (UNLOCK,), (MAX_THREADS,)), (NSLOCK, NSLOCK, PIPE_A)
        self.assertEqual(invoke(vm, calls, 4, receivers=targets), 2048)
        old = vm.objects[NSLOCK][1]['guard']
        vm.kit._initialize(NSLOCK)
        self.assertIsNone(g.lock_cell)
        self.assertEqual(g.host.receiver, 0)
        g.forget(PIPE_A)
        vm.alloc = lambda n: PIPE_A
        vm.obj('MTLComputePipelineState', dict(device=1, maxTotalThreadsPerThreadgroup=256))
        self.assertEqual(invoke(vm, calls, 4, receivers=targets), 1024)
        self.assertEqual(old.owner, 0)
        if g.inline:
            self.assertIs(g.lock_cell, vm.objects[NSLOCK][1]['guard'])
        self.assertEqual(invoke(vm, ((TRY_LOCK,),)*3, receivers=(NSLOCK,)*3), 1)
        self.assertEqual(vm.objects[NSLOCK][1]['guard'].owner, 1)
        with self.assertRaisesRegex(ValueError, 'recursive'):
            invoke(vm, ((LOCK,),), receivers=(NSLOCK,))

    def test_mixed_compute_runs_match_ordinary_messages(self):
        for retained in (True, False):
            vm, state = mixed_fixture(retained=retained)
            checked, control = mixed_fixture(False, retained=retained)
            for n in (1, 2, 95):
                self.assertEqual(invoke(vm, MIXED, n, step=4), invoke(checked, MIXED, n, step=4))
                self.assertEqual(snapshot(vm, state), snapshot(checked, control))
                self.assertEqual(state['pipeline'], PIPE_B)
                self.assertTrue(state['indirectUnsupportedBindings'])
                self.assertEqual(state['records'][-1].args[:6], [2**34+1, 2, 1, 4, 2, 1])
                self.assertEqual(list(vm.recent), ['msg '+op+' '+hex(RECEIVER)
                                                   for op in list(checked.last_selectors)[-18:]])
                self.assertEqual(bytes(state['computeBindings'][3]), bytes(control['computeBindings'][3]))
            gate = vm.native_gate
            self.assertIsNone(gate.binding_context)
            self.assertEqual(gate.objc_calls, len(MIXED)*98)
            self.assertGreater(gate.binding_calls, 540)
            self.assertGreater(gate.dispatch_calls, 230)
            self.assertGreater(gate.barrier_calls, 160)
            self.assertLessEqual(gate.state.inline_calls + gate.state.inline_barriers,
                                 gate.binding_calls + gate.barrier_calls)
            self.assertEqual(bool(gate.state.inline_dispatches), gate.inline_data)
            self.assertEqual(bool(gate.state.inline_barriers), gate.inline_data)
            self.assertLessEqual(gate.state.inline_dispatches, gate.dispatch_calls)
            self.assertLessEqual(gate.state.inline_barriers, gate.barrier_calls)
            if not retained:
                self.assertEqual(set(vm.encoder.borrowed[COMMAND]), set(checked.encoder.borrowed[COMMAND]))
                for token, obj in vm.encoder.borrowed[COMMAND].items():
                    self.assertIs(obj, vm.objects[token])
                    self.assertEqual(obj[2], 1)

    def test_reused_command_scratch_keeps_the_first_run_immutable(self):
        import ctypes as ct
        from metal_abi import Record, pack_records
        from native_gate import MAX_BINDINGS
        vm, state = mixed_fixture()
        checked, control = mixed_fixture(False)
        rows = vm.native_gate.bindings.records
        self.assertEqual(len(rows), MAX_BINDINGS * ct.sizeof(Record))
        # The first use, a shorter replacement run and pending holds must
        # never leak padding, argument words or an address from old storage.
        for recipe, n in ((MIXED, 17), ((SECOND, FIRST), 4),
                          ((SECOND, (UPDATE_COMPUTE, 77, 3), (SCOPE, 1)), 25)):
            ct.memset(ct.addressof(rows), 0xa5, len(rows))
            for guest in (vm, checked):
                invoke(guest, recipe, n, step=4)
            ct.memset(ct.addressof(rows), 0x37, len(rows))
            self.assertEqual(snapshot(vm, state), snapshot(checked, control))
            self.assertEqual(bytes(pack_records(state['records'])), bytes(pack_records(control['records'])))
            for i, actual in state['computeBindings'].items():
                self.assertEqual(bytes(actual), bytes(control['computeBindings'][i]))
            self.assertTrue(all(type(r) is Record and not r.data and not r.length for r in state['records']))
        self.assertEqual(state['records'][-3].args[0], 8)
        self.assertEqual(state['computeBindings'][3].args[0], 77)

    def test_mixed_compute_cross_page_copies_fall_back(self):
        for pointer in (0x1fe8, 0x1ff0, 0x1ff8):
            states = []
            for native in (False, True):
                vm, state = mixed_fixture(native)
                vm.uc.mem_map(0x2000, 4096, 3)
                vm.scheduler.current.size += 4096
                vm.uc.mem_write(pointer, bytes(vm.uc.mem_read(LANES, 24)))
                invoke(vm, ((SET_PIPE, PIPE_A), FIRST, (GROUPS, GRID, pointer),
                            (THREADS, pointer, GRID)), count=8)
                states.append(snapshot(vm, state))
                if native:
                    gate = vm.native_gate
                    self.assertGreater(gate.dispatch_calls, 0)
                    self.assertEqual(bool(gate.state.inline_dispatches),
                                     gate.inline_data and pointer == 0x1fe8)
            self.assertEqual(*states)

    def test_compute_payloads_survive_reuse_and_batch_rollover(self):
        import ctypes as ct
        from native_gate import COMPUTE_OPS
        data, shared = (BIND_COMPUTE + COMPUTE_OPS.index(op) for op in
                        ('setBytes:length:atIndex:', 'setThreadgroupMemoryLength:atIndex:'))
        source = bytes(range(256)) + b'z'
        for retained in (False, True):
            vm, state = mixed_fixture(retained=retained)
            state['data'] = []
            vm.uc.mem_write(0x1401, source)
            calls = ((data, 0x1401, 19, 1), (data, 0x1401, 216, 3),
                     (shared, 768, 2), (data, 0x1401, 256, 4))
            invoke(vm, (FIRST, SECOND) + calls)
            invoke(vm, ((data, 0x1401, 256, 4),), 264)
            # Never widen a final partial copy or keep an address into scratch.
            invoke(vm, calls + ((data, 0x1401, 257, 5),))
            vm.uc.mem_write(0x1401, b'!'*len(source))
            gate = vm.native_gate
            self.assertEqual(state['buffers'], {})
            self.assertTrue(state['indirectUnsupportedBindings'])
            self.assertEqual(len(state['records']), 2+2*len(calls)+264+1)
            self.assertGreater(gate.threadgroup_lengths, 0)
            if gate.inline_data:
                self.assertGreater(gate.compute_bytes, 250)
            for row in state['records'][2:]:
                if row.op == 17:
                    self.assertEqual((row.args[0], row.slot), (768, 2))
                else:
                    self.assertEqual(row.op, 13)
                    self.assertEqual(ct.string_at(row.data, row.length), source[:row.length])
            for slot, n in ((1, 19), (3, 216), (4, 256), (5, 257)):
                row = state['computeBindings'][slot]
                self.assertEqual((row.slot, row.length), (slot, n))

    def test_compute_snapshots_allow_interleaved_guest_format(self):
        import ctypes as ct
        import struct
        from native_gate import COMPUTE_OPS
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        from unicorn.unicorn_py3.unicorn import uclib
        from unicorn import UC_HOOK_MEM_WRITE
        data = BIND_COMPUTE + COMPUTE_OPS.index('setBytes:length:atIndex:')
        for retained in (False, True):
            for observed, fmt, text in ((False, b'%s_%d', b'grid_17'),
                                        (True, b'%s_%d', b'grid_17'),
                                        (False, b'%03d', b'017')):
                vm, state = mixed_fixture(retained=retained)
                state['data'] = []
                address, sp = 0x1400, 0x1600
                uc = vm.uc
                uc.mem_write(address, b'a'*216)
                uc.mem_write(0x1700, fmt+b'\0')
                uc.mem_write(0x1800, b'grid\0')
                uc.mem_write(sp, struct.pack('<QQ', 0x1800 if b's' in fmt else 17, 17))
                invoke(vm, ((data, address, 216, 1),))
                code = []

                def call(branch, *values):
                    code.extend(0xD2800000 | (v << 5) | i for i, v in enumerate(values))
                    code.append(branch)
                call(0xD63F02C0, RECEIVER, BIND_COMPUTE, BUF_A, 0, 3)
                call(0xD63F02C0, RECEIVER, data, address, 216, 1)
                call(0xD63F02E0, address+128, 16, 0x1700)
                code.append(0xAA0003F9)  # mov x25,x0
                call(0xD63F02C0, RECEIVER, data, address, 216, 2)
                vm.code(2048, *code, 0xD65F0300)
                uc.reg_write_batch([(X0+22, vm.stubs['_objc_msgSend']), (X0+23, vm.stubs['_snprintf']),
                                    (SP, sp), (X0+24, RETURN)])
                if observed:
                    uc.hook_add(UC_HOOK_MEM_WRITE, lambda *_: None)
                vm.scheduler.run(CODE+2048, RETURN, 60_000_000)
                self.assertEqual(uc.reg_read(X0+25), len(text))
                a, b = state['records'][-2:]
                self.assertEqual(ct.string_at(a.data, 216), b'a'*216)
                self.assertEqual(ct.string_at(b.data, 216), b'a'*128+text+b'\0'+b'a'*(87-len(text)))
                self.assertEqual(vm.events['snprintf'], 1)
                active = vm.native_gate.inline_data and hasattr(uclib, 'congeal_import_cstring_v1')
                expected = active and not observed and b's' in fmt
                self.assertEqual(vm.native_gate.format_calls, int(expected))
                if expected:
                    self.assertEqual(vm.native_gate.compute_bytes, 2)

    def test_borrowed_inline_data_is_read_before_guest_rewrites_the_second_half(self):
        import ctypes as ct
        from native_gate import COMPUTE_OPS
        vm, state = mixed_fixture(retained=False)
        state['data'] = []
        data = BIND_COMPUTE + COMPUTE_OPS.index('setBytes:length:atIndex:')
        address = 0x1400
        vm.uc.mem_write(address, b'a'*216)
        invoke(vm, ((data, address, 216, 1),))
        # Arm with an ordinary binding. Issue two sends separated by a
        # guest store into the second part of the first send's input.
        code = []
        def send(*values):
            code.extend(0xD2800000 | (v << 5) | i for i, v in enumerate((RECEIVER, *values)))
            code.append(0xD63F02C0)
        send(BIND_COMPUTE, BUF_A, 0, 3)
        send(data, address, 216, 1)
        code.extend((0xD2800008 | ((address+128) << 5), 0xD2800009 | (17 << 5), 0xF9000109))
        send(data, address, 216, 2)
        vm.code(2048, *code, 0xD65F0300)
        vm.uc.reg_write_batch([(X0+22, vm.stubs['_objc_msgSend']), (X0+24, RETURN)])
        vm.scheduler.run(CODE+2048, RETURN, 60_000_000)
        a, b = state['records'][-2:]
        self.assertEqual(ct.string_at(a.data, 216), b'a'*216)
        self.assertEqual(ct.string_at(b.data, 216), b'a'*128 + (17).to_bytes(8, 'little') + b'a'*80)
        if vm.native_gate.inline_data:
            self.assertGreaterEqual(vm.native_gate.compute_bytes, 2)

    def test_compute_inline_bytes_invalidate_offsets_and_preserve_error_boundary(self):
        from native_gate import COMPUTE_OPS
        data = BIND_COMPUTE + COMPUTE_OPS.index('setBytes:length:atIndex:')
        shared = BIND_COMPUTE + COMPUTE_OPS.index('setThreadgroupMemoryLength:atIndex:')
        for bad, message in (((UPDATE_COMPUTE, 8, 1), 'compute buffer offset'),
                             ((data, GRID, 0, 1), 'inline compute data'),
                             ((data, GRID, 16, 31), 'inline compute data'),
                             ((shared, 16, 31), 'threadgroup memory slot')):
            vm, state = mixed_fixture(retained=False)
            state['data'] = []
            invoke(vm, (FIRST, (data, GRID, 24, 1), (shared, 128, 2)))
            with self.assertRaisesRegex(ValueError, message):
                invoke(vm, (SECOND, FIRST, (data, GRID, 24, 1), bad, FIRST))
            self.assertEqual([r.op for r in state['records']], [12, 13, 17, 12, 12, 13])
            self.assertNotIn((12, 1), state['buffers'])
            self.assertEqual(state['computeBindings'][1].op, 13)

    def test_mixed_compute_stops_exactly_at_invalid_call(self):
        for bad, msg in (((INDIRECT_GRID, BUF_A, 2, LANES), 'invalid indirect compute'),
                         ((INDIRECT_GRID, BUF_A, (1 << 64)-4, LANES), 'invalid indirect compute'),
                         ((SET_TEX, TEX, 128), 'compute binding index'),
                         ((SET_SAMP, SAMP, 16), 'compute binding index'),
                         ((SET_TEX, SAMP, 0), 'wrong receiver'),
                         ((SET_PIPE, TEX), 'wrong receiver'),
                         ((BARRIER, LIST, 4), 'invalid compute barrier resource'),
                         ((BARRIER, LIST, 0), 'invalid compute barrier list'),
                         ((SCOPE, 4), 'invalid compute barrier scope'),
                         ((UPDATE_COMPUTE, 4096, 3), 'compute buffer offset')):
            vm, state = mixed_fixture()
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, msg):
                invoke(vm, MIXED*2+(bad, FIRST))
            self.assertEqual(len(state['records']), len(MIXED)*2)
            self.assertEqual(vm.events['objc_msgSend'], len(MIXED)*2+1)
            self.assertIsNone(vm.native_gate.binding_context)
            self.assertGreater(vm.native_gate.dispatch_calls, 0)

    def test_mixed_compute_never_reuses_overwritten_slot_or_stale_pipeline(self):
        vm, state = mixed_fixture()
        invoke(vm, MIXED)
        with self.assertRaisesRegex(ValueError, 'compute buffer offset'):
            invoke(vm, ((BIND_COMPUTE, 0, 0, 3), FIRST, (UPDATE_COMPUTE, 8, 3)))
        state['pipeline'] = 0
        with self.assertRaisesRegex(ValueError, 'missing compute pipeline'):
            invoke(vm, (FIRST, (GROUPS, GRID, LANES)))
        vm.objc.classes[COMPUTE] = 501
        vm.objc._implementations[501, 'setComputePipelineState:'] = CODE+64
        self.assertEqual(invoke(vm, (FIRST, (SET_PIPE, PIPE_A)), 5), 5*(RECEIVER+7))
        self.assertEqual(state['pipeline'], 0)

    def test_mixed_dispatch_copies_before_guest_reuses_memory(self):
        import struct
        vm, state = mixed_fixture()
        invoke(vm, MIXED)
        before = vm.native_gate.dispatch_calls
        # Set a pipeline, dispatch, overwrite grid.width, then dispatch again
        # in the same slice. A deferred read would see only the second size.
        words = []
        def send(*args):
            words.extend(0xD2800000 | (v << 5) | i for i, v in enumerate((RECEIVER, *args)))
            words.append(0xD63F02C0)
        send(SET_PIPE, PIPE_A)
        send(GROUPS, GRID, LANES)
        words.extend((0xD2800008 | (GRID << 5), 0xD2800009 | (17 << 5), 0xF9000109))
        send(GROUPS, GRID, LANES)
        vm.code(2048, *words, 0xD65F0300)
        vm.uc.reg_write_batch([(X0+22, vm.stubs['_objc_msgSend']), (X0+24, RETURN)])
        vm.scheduler.run(CODE+2048, RETURN, 60_000_000)
        self.assertEqual(vm.native_gate.dispatch_calls, before+2)
        self.assertEqual([r.args[0] for r in state['records'][-2:]], [2**34+1, 17])
        # An array outside the stack must go through the regular VM.
        vm.uc.mem_write(LEFT, struct.pack('<3Q', 12, 1, 1))
        invoke(vm, ((SET_PIPE, PIPE_A), (GROUPS, LEFT, LANES)))
        self.assertEqual(vm.native_gate.dispatch_calls, before+2)
        self.assertEqual(state['records'][-1].args[:3], [12, 1, 1])

    def test_new_command_holds_a_full_run_of_distinct_buffers(self):
        from native_gate import MAX_BINDINGS
        tokens = [0x2100 + 16*i for i in range(MAX_BINDINGS)]
        calls = (SECOND, *((BIND_COMPUTE, token, i, i % 31) for i, token in enumerate(tokens)), SECOND)
        results = []
        for native in (False, True):
            vm, state = compute_fixture(native)
            for token in tokens:
                vm.alloc = lambda n: token
                vm.obj('MTLBuffer', dict(device=1, length=4096))
                vm.metal_abi.buffers[token] = dict(handle=token + (1 << 34))
            # Learn the buffer lengths in a separate command, then drop
            # every command hold. No prior command can keep them alive.
            invoke(vm, calls)
            vm.encoder._cancel(COMMAND)
            self.assertTrue(all(vm.objects[p][2] == 1 for p in tokens))
            state = dict(state, records=[], buffers={}, computeBindings={})
            state.pop('_bindingEpoch', None)
            vm.objects[COMMAND][1] = state
            vm.encoder.active[COMMAND] = set()
            invoke(vm, calls)
            self.assertEqual(len(state['records']), MAX_BINDINGS+2)
            self.assertEqual(vm.encoder.active[COMMAND], {*tokens, BUF_B})
            self.assertTrue(all(vm.objects[p][2] == 2 for p in tokens))
            results.append(snapshot(vm, state))
            if native:
                self.assertEqual(vm.native_gate.bindings.pending_count, 0)
                self.assertTrue(all(not vm.objects[p].slot.pending for p in tokens))
                self.assertGreaterEqual(vm.native_gate.reused_bindings, MAX_BINDINGS-1)
            vm.encoder._cancel(COMMAND)
            self.assertTrue(all(vm.objects[p][2] == 1 for p in tokens))
        self.assertEqual(*results)

    def test_identical_selector_pattern_reads_fresh_values_and_history_limits(self):
        from native_gate import _binding_layout
        from metal_abi import pack_records
        vm, state = mixed_fixture()
        ref, control = mixed_fixture(False)
        for guest in (vm, ref):
            invoke(guest, MIXED)
        hits = _binding_layout.cache_info().hits
        for i in range(3):
            # Reuse the exact same mixed selector sequence with different
            # data, bindings, dispatch words and diagnostic capacities.
            calls = (MIXED[0], (BIND_COMPUTE, (BUF_A, BUF_B, BUF_C)[i], 9+i, 3),
                     (UPDATE_COMPUTE, 125+i, 3), MIXED[6], (SCOPE, 2))
            for guest in (vm, ref):
                guest.last_selectors = deque(maxlen=(1, 3, 8)[i])
                guest.uc.mem_write(GRID, (0x100001234+i).to_bytes(8, 'little'))
                invoke(guest, calls, 5)
            self.assertEqual(snapshot(vm, state), snapshot(ref, control))
            self.assertEqual(bytes(pack_records(state['records'])), bytes(pack_records(control['records'])))
            self.assertEqual(state['records'][-2].args[0], 0x100001234+i)
            self.assertEqual(state['computeBindings'][3].args[0], 125+i)
            self.assertEqual(state['buffers'][12, 3], (BUF_A, BUF_B, BUF_C)[i])
        self.assertGreater(_binding_layout.cache_info().hits, hits)

    def test_bindings_match_ordinary_imports_across_runs(self):
        def current(s):
            return {k: bytes(v) for k, v in s['computeBindings'].items()}

        vm, state = compute_fixture()
        checked, control = compute_fixture(False)
        for calls, count in (((FIRST, SECOND, THIRD), 201), ((FIRST, SECOND, (UPDATE_COMPUTE, 48, 3)), 31),
                             ((FIRST, SECOND, (BIND_COMPUTE, 0, 0, 2)), 8), ((FIRST, THIRD, (END,)), 1)):
            self.assertEqual(invoke(vm, calls, count, 8), invoke(checked, calls, count, 8))
            self.assertEqual(snapshot(vm, state), snapshot(checked, control))
            self.assertEqual(current(state), current(control))
            self.assertEqual(list(vm.recent), ['msg '+op+' '+hex(RECEIVER)
                                               for op in list(checked.last_selectors)[-18:]])
            gate = vm.native_gate
            self.assertIsNone(gate.binding_context)
            self.assertEqual((gate.bindings.used, gate.bindings.limit), (0, 0))
            self.assertEqual(gate.objc_calls, vm.events['objc_msgSend'])
            self.assertEqual(gate.state.inline_calls, gate.binding_calls if gate.inline else 0)
        self.assertGreater(gate.binding_calls, 570)
        with self.assertRaisesRegex(ValueError, 'encoder no longer active'):
            invoke(vm, (FIRST,))

    def test_fallback_never_replays_or_skips_a_binding(self):
        for call, error in (((BIND_COMPUTE, BUF_A, 4096, 1), 'compute buffer offset'),
                            ((BIND_COMPUTE, BUF_A, (1 << 64)-4, 1), 'compute buffer offset'),
                            ((BIND_COMPUTE, BUF_A, 0, 31), 'compute buffer slot'),
                            ((BIND_COMPUTE, PIPELINE, 1, 1), 'wrong receiver'),
                            (THIRD, 'cross-device compute binding')):
            vm, state = compute_fixture()
            vm.objects[BUF_C][1]['device'] = 2
            with self.assertRaisesRegex(ValueError, error):
                invoke(vm, (FIRST, FIRST, FIRST, call))
            self.assertEqual(vm.native_gate.binding_calls, 2)
            self.assertEqual(len(state['records']), 3)
            self.assertEqual(vm.events['objc_msgSend'], 4)
            self.assertEqual(vm.events['msg.' + SET_BUFFER], 3)
            self.assertEqual(vm.objects[BUF_A][2], 2)

    def test_no_binding_leaks_across_commands_or_recycled_tokens(self):
        vm, old = compute_fixture()
        invoke(vm, (FIRST, SECOND, FIRST))
        self.assertEqual(vm.native_gate.binding_calls, 1)
        # The same tokens appear in another command with no prior holds.
        new = dict(old, records=[], buffers={}, computeBindings={})
        new.pop('_bindingEpoch')
        vm.objects[COMMAND][1] = new
        vm.encoder.active[COMMAND] = set()
        invoke(vm, (SECOND, FIRST))
        # The checked first call arms the second. A new command still
        # acquires a new reference for both previously validated objects.
        self.assertEqual(vm.native_gate.binding_calls, 2)
        self.assertEqual(vm.native_gate.reused_bindings, 1)
        self.assertEqual(vm.native_gate.bindings.pending_count, 0)
        self.assertFalse(vm.objects[BUF_A].slot.pending)
        self.assertEqual(vm.objects[BUF_A][2], 3)
        self.assertEqual(vm.encoder.active[COMMAND], {BUF_A, BUF_B})
        self.assertNotEqual(new['_bindingEpoch'], old['_bindingEpoch'])
        vm.native_gate.forget(BUF_A)
        vm.alloc = lambda size: BUF_A
        vm.obj('MTLBuffer', dict(device=1, length=4))
        self.assertEqual(vm.objects[BUF_A].slot.binding_epoch, 0)
        with self.assertRaisesRegex(ValueError, 'compute buffer offset'):
            invoke(vm, (SECOND, (BIND_COMPUTE, BUF_A, 4, 0)))

    def test_command_holds_precede_guest_release_and_survive_interleaving(self):
        for native in (False, True):
            vm, old = compute_fixture(native)
            vm.abi.functions = set()
            invoke(vm, (FIRST, SECOND))
            new_cmd = COMMAND+0x3000
            state = dict(old, records=[], buffers={}, computeBindings={})
            state.pop('_bindingEpoch', None)
            vm.objects[new_cmd] = [CMD, state, 1]
            vm.objects[RECEIVER][1] = new_cmd
            vm.encoder.active[new_cmd] = set()
            bind_and_release(vm, (SECOND, FIRST, FIRST))
            self.assertEqual(len(state['records']), 3)
            self.assertEqual(vm.encoder.active[new_cmd], {BUF_A, BUF_B})
            self.assertEqual((vm.objects[BUF_A][2], vm.objects[BUF_B][2]), (2, 3))
            vm.objects[RECEIVER][1] = COMMAND
            invoke(vm, (SECOND, FIRST))
            self.assertEqual((vm.objects[BUF_A][2], vm.objects[BUF_B][2]), (2, 3))
            vm.encoder._cancel(new_cmd)
            self.assertEqual((vm.objects[BUF_A][2], vm.objects[BUF_B][2]), (1, 2))
            if native:
                self.assertGreaterEqual(vm.native_gate.reused_bindings, 1)
                self.assertFalse(vm.objects[BUF_A].slot.pending)

    def test_first_hold_is_visible_before_potential_last_release(self):
        for native in (False, True):
            vm, state = compute_fixture(native)
            vm.abi.functions = set()
            invoke(vm, (FIRST, SECOND))
            vm.encoder._cancel(COMMAND)
            self.assertEqual(vm.objects[BUF_A][2], 1)
            state = dict(state, records=[], buffers={}, computeBindings={})
            state.pop('_bindingEpoch', None)
            vm.objects[COMMAND][1] = state
            vm.encoder.active[COMMAND] = set()
            bind_and_release(vm, (SECOND, FIRST))
            self.assertEqual(len(state['records']), 2)
            self.assertEqual(vm.objects[BUF_A][2], 1)
            self.assertEqual(vm.encoder.active[COMMAND], {BUF_A, BUF_B})
            if native:
                self.assertEqual(vm.native_gate.reused_bindings, 1)
                self.assertEqual(vm.native_gate.bindings.pending_count, 0)
                self.assertFalse(vm.objects[BUF_A].slot.pending)

    def test_borrowed_new_binding_flushes_before_final_release_and_address_reuse(self):
        for native in (False, True):
            vm, state = compute_fixture(native, retained=False)
            vm.abi.functions = set()
            vm.metal_labels, vm.pipeline = {}, None
            vm.objc.drop_refs = lambda p: None  # no associated objects in the fixture
            old = vm.objects[BUF_A]
            vm.metal_abi.release_buffer = lambda ptr: vm.metal_abi.buffers.pop(ptr)
            invoke(vm, (FIRST, SECOND))
            vm.encoder._cancel(COMMAND)
            state = dict(state, records=[], buffers={}, computeBindings={})
            state.pop('_bindingEpoch', None)
            vm.objects[COMMAND][1] = state
            vm.encoder.active[COMMAND] = set()
            vm.encoder.borrowed[COMMAND] = {}
            bind_and_release(vm, (SECOND, FIRST))
            self.assertEqual(len(state['records']), 2)
            self.assertNotIn(BUF_A, vm.objects)
            self.assertIs(vm.encoder.borrowed[COMMAND][BUF_A], old)
            self.assertEqual(vm.objects[BUF_B][2], 1)
            if native:
                self.assertEqual(vm.native_gate.reused_bindings, 1)
                self.assertEqual(vm.native_gate.bindings.pending_count, 0)
                self.assertIsNone(old.slot)
            vm.alloc = lambda n: BUF_A
            vm.obj('MTLBuffer', dict(device=1, length=4096))
            self.assertIsNot(vm.encoder.borrowed[COMMAND][BUF_A], vm.objects[BUF_A])
            vm.encoder._cancel(COMMAND)
            self.assertEqual(vm.objects[BUF_A][2], 1)

    def test_borrowed_compute_rejects_mismatched_command_policy_and_device(self):
        vm, state = compute_fixture(retained=False)
        state['retainedReferences'] = 1
        invoke(vm, (SECOND,), 12)
        self.assertEqual(vm.native_gate.binding_calls, 0)
        state['retainedReferences'] = 0
        invoke(vm, (FIRST,), 6)
        self.assertGreater(vm.native_gate.binding_calls, 0)
        other = dict(state, device=2, records=[], buffers={}, computeBindings={})
        other.pop('_bindingEpoch')
        vm.objects[COMMAND][1] = other
        vm.encoder.active[COMMAND] = set()
        vm.encoder.borrowed[COMMAND] = {}
        vm.objects[BUF_B][1]['device'] = 2
        with self.assertRaisesRegex(ValueError, 'cross-device compute binding'):
            invoke(vm, (SECOND, FIRST))
        self.assertEqual(vm.encoder.active[COMMAND], {BUF_B})
        self.assertEqual(vm.objects[BUF_A][2], 1)

    def test_previously_checked_token_cannot_cross_devices(self):
        vm, old = compute_fixture()
        invoke(vm, (FIRST,))
        state = dict(old, device=2, records=[], buffers={}, computeBindings={})
        state.pop('_bindingEpoch')
        vm.objects[COMMAND][1] = state
        vm.encoder.active[COMMAND] = set()
        vm.objects[BUF_B][1]['device'] = 2
        with self.assertRaisesRegex(ValueError, 'cross-device compute binding'):
            invoke(vm, (SECOND, FIRST))
        self.assertEqual(vm.encoder.active[COMMAND], {BUF_B})
        self.assertEqual(len(state['records']), 1)
        self.assertEqual(vm.native_gate.bindings.pending_count, 0)
        self.assertEqual(vm.objects[BUF_A][2], 2)

    def test_checked_offset_slots_do_not_survive_replacement(self):
        for change in ('nil', 'inline', 'encoder', 'range'):
            vm, state = mixed_fixture()
            update = (UPDATE_COMPUTE, 16, 1)
            invoke(vm, (FIRST, SECOND, update, (SET_PIPE, PIPE_A), update))
            self.assertEqual(state['computeBindings'][1].args[0], 16)
            self.assertGreater(vm.native_gate.binding_calls, 0)
            if change == 'nil':
                invoke(vm, ((BIND_COMPUTE, 0, 0, 1),))
            elif change == 'inline':
                vm.objc._selector_names[330] = 'setBytes:length:atIndex:'
                state['data'] = []
                invoke(vm, ((330, GRID, 8, 1),))
            elif change == 'encoder':
                state.update(computeBindings={}, buffers={})
            else:
                vm.objc._selector_names[330] = 'setBuffers:offsets:withRange:'
                vm.uc.mem_write(GRID, bytes(16))
                invoke(vm, ((330, GRID, GRID+8, 1, 1),))
            n = len(state['records'])
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'compute buffer offset'):
                invoke(vm, ((SET_PIPE, PIPE_A), update))
            self.assertEqual(len(state['records']), n+1)

    def test_guest_overrides_borrowed_and_mutable_selectors(self):
        vm, state = compute_fixture()
        vm.objc.classes[COMPUTE] = 501
        vm.objc._implementations[501, SET_BUFFER] = CODE+64
        self.assertEqual(invoke(vm, (FIRST,), 4), 4*(RECEIVER+7))
        self.assertFalse(state['records'])
        for retained in (True, False):
            vm, state = compute_fixture(retained=retained)
            call = FIRST
            if retained:
                vm.objc._selector_names.clear()
                vm.uc.mem_write(LEFT, SET_BUFFER.encode()+b'\0')
                call = (LEFT, *FIRST[1:])
            invoke(vm, (call,), 37, 16)
            self.assertEqual(len(state['records']), 37)
            self.assertEqual(vm.objects[BUF_A][2], 2 if retained else 1)
            if retained:
                self.assertEqual(vm.native_gate.binding_calls, 0)
            else:
                self.assertGreater(vm.native_gate.binding_calls, 0)
                self.assertIs(vm.encoder.borrowed[COMMAND][BUF_A], vm.objects[BUF_A])

    def test_binding_run_obeys_record_limit(self):
        from metal_abi import Record
        vm, state = compute_fixture()
        state['records'].extend([Record(op=4)] * (65536-5))
        with self.assertRaisesRegex(ValueError, 'too many compute records'):
            invoke(vm, (FIRST,), 6, 16)
        self.assertEqual(len(state['records']), 65536)
        self.assertEqual(vm.native_gate.binding_calls, 4)
        self.assertEqual(state['computeBindings'][1].args[0], 64)


VBUF, FBUF, OBUF, MBUF, VTEX, FTEX, VSAMP, FSAMP = range(321, 329)
RENDER_BINDS = ((VBUF, BUF_B, None, 0), (FBUF, BUF_B, 4, 1), (OBUF, BUF_B, 8, 2),
                (MBUF, BUF_B, 12, 3), (VTEX, TEX, 1), (VSAMP, SAMP, 2),
                (FTEX, TEX, 0), (FSAMP, SAMP, 0))


def stage_fixture(native=True, retained=True, *, cpu_model=None):
    from native_gate import RENDER_OPS
    vm, state = mixed_fixture(native, retained, cpu_model=cpu_model)
    vm.objects[RECEIVER][0] = ENC
    vm.objc._selector_names.update(dict(enumerate(RENDER_OPS, VBUF)))
    vm.objc._selector_names[339] = 'drawPrimitives:vertexStart:vertexCount:'
    state.update(textures={}, samplers={}, uniforms={(24, 0): b'inline', (29, 1): b'inline'})
    return vm, state


RASTER_PIPE, DEPTH_STATE, FILL, CULL, WIND, CLIP, REF, REFS = range(360, 368)
RPIPE, ZSTATE, SIMPLE_Z = 0x1320, 0x1340, 0x1360
RASTER = ((RASTER_PIPE, RPIPE), (DEPTH_STATE, ZSTATE), (FILL, 1), (CULL, 2),
          (WIND, 0), (CLIP, 1), (REF, (1 << 64)-4), (REFS, 4, (1 << 64)-4))


def raster_fixture(native=True, retained=True, *, cpu_model=None):
    vm, state = stage_fixture(native, retained, cpu_model=cpu_model)
    vm.objc._selector_names.update(dict(enumerate((
        'setRenderPipelineState:', 'setDepthStencilState:', 'setTriangleFillMode:', 'setCullMode:',
        'setFrontFacingWinding:', 'setDepthClipMode:', 'setStencilReferenceValue:',
        'setStencilFrontReferenceValue:backReferenceValue:'), RASTER_PIPE)))
    for token, kind in ((RPIPE, 'MTLRenderPipelineState'), (ZSTATE, 'MTLDepthStencilState'),
                        (SIMPLE_Z, 'MTLDepthStencilState')):
        vm.alloc = lambda n: token
        vm.obj(kind, dict(vm.objects[PIPELINE][1]))
    vm.pipeline.depth_record = lambda ptr: (1, 1, 2, 3, 4, 5, 6, 7) if ptr == ZSTATE else (3, 1)
    return vm, state


class RenderPayloads(unittest.TestCase):
    @staticmethod
    def fixture(native=True, retained=True):
        from guest_scheduler import SP, struct
        from native_gate import PAYLOAD_OPS, RANGE_OPS
        vm, state = raster_fixture(native, retained)
        vm.objc._selector_names.update(dict(enumerate(PAYLOAD_OPS + RANGE_OPS, 380)))
        state['data'] = []
        vm.uc.reg_write(SP, 0x1800)
        vm.uc.mem_write(0x1800, struct.pack('<qQ', -17, 70000))
        vm.uc.mem_write(0x1880, struct.pack('<9Q', BUF_A, 0, BUF_B, 19, 42, 1, TEX, SAMP, 0))
        vm.uc.mem_write(0x1bfc, bytes(range(128)))
        return vm, state

    @staticmethod
    def contents(state):
        import ctypes as ct
        from metal_abi import Record
        rows = []
        for record in state['records']:
            r = Record.from_buffer_copy(record)
            data = ct.string_at(r.data, r.length) if r.data else b''
            r.data = None
            rows.append((bytes(r), data))
        return rows

    def test_draws_and_ranges_across_flush_boundaries(self):
        import struct
        calls = ((383, 0x1880, 0x1898, 0, 3), (384, 0x1880, 0x1898, 1, 3),
                 (385, 0x18b0, 1, 1), (386, 0x18b0, 0, 1),
                 (387, 0x18b8, 1, 2), (388, 0x18b8, 0, 2),
                 (380, 0x1bfc, 19, 2), (381, 0x1bfc, 128, 6), (382, 3, 54, 1, BUF_A, 16, 5))
        for retained in (True, False):
            ref, control = self.fixture(False, retained)
            vm, state = self.fixture(True, retained)
            for guest in (vm, ref):
                self.assertEqual(invoke(guest, calls, 160), 0)
                guest.uc.mem_write(0x1bfc, b'Z'*128)
                guest.uc.mem_write(0x1800, struct.pack('<qQ', 27, 333))
                guest.uc.mem_write(0x1880, struct.pack('<Q', BUF_C))
                self.assertEqual(invoke(guest, calls, 4), 0)
            self.assertEqual(self.contents(state), self.contents(control))
            for key in ('draws', 'buffers', 'textures', 'samplers', 'uniforms'):
                self.assertEqual(state[key], control[key])
            self.assertEqual(state['draws'][0]['vertexBuffer'], BUF_A)
            self.assertEqual(state['draws'][-1]['vertexBuffer'], BUF_C)
            self.assertEqual(state['records'][-1].args[4:6], [27, 333])
            self.assertEqual(vm.encoder.active, ref.encoder.active)
            self.assertEqual(vm.events, ref.events)
            self.assertEqual(vm.last_selectors, ref.last_selectors)
            self.assertEqual([v[2] for v in vm.objects.values()], [v[2] for v in ref.objects.values()])
            gate = vm.native_gate
            self.assertEqual(gate.objc_calls, 164 * len(calls))
            if gate.inline_data:
                self.assertGreater(gate.indexed_draws, 100)
                self.assertGreater(gate.range_calls, 700)
                self.assertGreater(gate.range_records, gate.range_calls)
            else:
                self.assertEqual((gate.range_calls, gate.inline_bytes, gate.indexed_draws), (0, 0, 0))

    def test_queued_sends_snapshot_bytes_stack_and_arrays_at_each_call(self):
        # All writes below run inside one guest loop. A lazy re-read at the
        # end of the slice would make both draws use the second set of data.
        setter = (383, 0x1880, 0x1898, 0, 3)
        upload = (380, 0x1bfd, 15, 2)
        draw = (382, 3, 30, 0, BUF_A, 10, 1)
        results = []
        for native in (False, True):
            vm, state = self.fixture(native)
            invoke(vm, (setter, upload, draw))
            first = len(state['records'])
            words = []

            def send(call):
                for i, arg in enumerate((RECEIVER, *call)):
                    words.append(0xD2800000 | (arg << 5) | i)
                words.append(0xD63F02C0)  # blr x22

            for call in (upload, setter, draw):
                send(call)
            words.extend((0x3900012A,  # strb w10, [x9]
                          0xF90003EB,  # str x11, [sp]
                          0xF90007EC,  # str x12, [sp, #8]
                          0xF90001AE,  # str x14, [x13]
                          0xF9000DAF))  # str x15, [x13, #24]
            for call in (upload, setter, draw):
                send(call)
            vm.code(2048, *words, 0xD65F0300)
            new_instance = (1 << 45) + 123
            vals = (0x1bfd, 0xBA, (1 << 64) - 2147483648, new_instance, 0x1880, BUF_B, 21)
            vm.uc.reg_write_batch([(X0+i, v) for i, v in enumerate(vals, 9)] +
                                  [(X0+22, vm.stubs['_objc_msgSend']), (X0+24, RETURN)])
            vm.scheduler.run(CODE+2048, RETURN, 60_000_000)
            content = self.contents(state)[first:]
            self.assertEqual([data for _, data in content if data],
                             [bytes(range(1, 16)), bytes([0xba, *range(2, 16)])])
            self.assertEqual([d['vertexBuffer'] for d in state['draws'][-2:]], [BUF_A, BUF_B])
            self.assertEqual(state['records'][-6].args[4:6], [0xffffffef, 70000])
            self.assertEqual(state['records'][-1].args[4:6], [0x80000000, new_instance])
            results.append((content, state['buffers'], vm.events, vm.last_selectors))
            if native and vm.native_gate.inline_data:
                self.assertGreaterEqual(vm.native_gate.indexed_draws, 2)
                self.assertGreaterEqual(vm.native_gate.range_calls, 2)
        self.assertEqual(*results)

    def test_range_cannot_overrun_remaining_record_budget(self):
        setter = (383, 0x1880, 0x1898, 0, 3)
        for native in (False, True):
            vm, state = self.fixture(native)
            invoke(vm, (setter,))
            state['records'] = [None] * (65536-3)
            with self.assertRaisesRegex(ValueError, 'invalid binding range'):
                invoke(vm, ((380, 0x1bfc, 32, 2), setter))
            self.assertEqual(len(state['records']), 65536-2)
            self.assertEqual(state['uniforms'][24, 2], bytes(range(32)))

    def test_ranges_reuse_checked_resources_once_across_commands(self):
        import struct
        vm, state = self.fixture()
        gate = vm.native_gate
        setter = (383, 0x1880, 0x1898, 0, 3)
        invoke(vm, (setter,))
        prior = gate.range_calls
        state.pop('_bindingEpoch')
        for p in (BUF_A, BUF_B):
            vm.encoder.active[COMMAND].remove(p)
            vm.ref(p, -1)
        vm.uc.mem_write(0x1880, struct.pack('<3Q', BUF_A, BUF_A, BUF_B))
        invoke(vm, ((380, 0x1bfc, 19, 2), setter, setter))
        self.assertEqual(gate.bindings.pending_count, 0)
        self.assertEqual(vm.objects[BUF_A][2], 2)
        self.assertEqual(vm.objects[BUF_B][2], 2)
        self.assertEqual(gate.range_calls - prior, 2 * int(gate.inline_data))
        self.assertEqual(gate.reused_bindings, 2 * int(gate.inline_data))
        state.pop('_bindingEpoch')
        vm.uc.mem_write(0x1898, struct.pack('<3Q', 8, 8, 4096))
        n = len(state['records'])
        with self.assertRaisesRegex(ValueError, 'invalid ranged resource'):
            invoke(vm, ((380, 0x1bfc, 19, 2), setter))
        self.assertEqual(len(state['records']), n+1)
        self.assertFalse(vm.objects[BUF_A].slot.pending)
        self.assertFalse(vm.objects[BUF_B].slot.pending)

    def test_invalid_message_drains_only_valid_prefix(self):
        import struct
        draw = (382, 3, 30, 0, BUF_A, 10, 1)
        for bad, reason in (
                ((382, 3, 30, 0, BUF_A, 11, 1), 'bad index buffer range'),
                ((382, 1, 30, 0, BUF_A, 10, 1), 'primitive topology mismatch'),
                ((382, 3, 65535, 0, BUF_A, 10, 1), 'bad index buffer range'),
                ((380, 0x1bfc, 1, 31), 'invalid inline shader'),
                ((383, 0x1880, 0x1898, 29, 3), 'invalid binding range')):
            vm, state = self.fixture()
            with self.assertRaisesRegex(ValueError, reason):
                invoke(vm, ((380, 0x1bfc, 16, 4), (383, 0x1880, 0x1898, 0, 3), draw, draw, bad))
            self.assertEqual(len(state['records']), 6)
            self.assertEqual(len(state['draws']), 2)
        vm, state = self.fixture()
        invoke(vm, (draw,))
        vm.uc.mem_write(0x1800, struct.pack('<qQ', 1 << 31, 0))
        with self.assertRaisesRegex(ValueError, 'invalid base vertex'):
            invoke(vm, ((380, 0x1bfc, 15, 2), draw))
        self.assertEqual(len(state['draws']), 1)
        self.assertEqual(state['uniforms'][24, 2], bytes(range(15)))

    def test_register_name_only_freezes_terminated_literals(self):
        vm, state = self.fixture()
        obj = vm.objc
        obj._constant_strings = [(0x1500, 0x1506)]
        addresses = iter((0x1550, 0x1560))
        vm.bytes = lambda raw: next(addresses)
        self.assertEqual(obj.register_name('open:', 0x1500), 0x1500)
        self.assertEqual(obj.register_name('open:', 0x1600), 0x1500)
        self.assertEqual(obj.selector_name(0x1500), 'open:')
        self.assertEqual(obj.register_name('longer', 0x1501), 0x1550)
        self.assertNotIn(0x1550, obj._selector_names)
        self.assertEqual(obj.register_name('item', 0x1600), 0x1560)
        self.assertNotIn(0x1600, obj._selector_names)


class RasterBindings(unittest.TestCase):
    def test_state_batches_match_checked_arm64_calls(self):
        from metal_abi import pack_records
        for retained in (False, True):
            ref, control = raster_fixture(False, retained)
            vm, state = raster_fixture(True, retained)
            calls = (*RASTER, *RENDER_BINDS, (DEPTH_STATE, 0), (DEPTH_STATE, SIMPLE_Z),
                     (CULL, 0), (REF, 7), *RASTER, DRAW)
            for n in (1, 97):
                self.assertEqual(invoke(vm, calls, n, 20), invoke(ref, calls, n, 20))
                self.assertEqual(snapshot(vm, state), snapshot(ref, control))
                self.assertEqual(bytes(pack_records(state['records'])), bytes(pack_records(control['records'])))
                self.assertEqual(state['pipeline'], RPIPE)
                self.assertEqual(state['records'][1].op, 55)
                self.assertEqual(state['records'][6].args[:2], [0xfffffffc, 0xfffffffc])
                self.assertEqual(state['records'][7].args[:2], [4, 0xfffffffc])
                self.assertEqual(state['records'][14].args[:2], [7, 0])
                self.assertEqual(state['records'][15].args[:2], [3, 1])
            self.assertEqual(vm.native_gate.objc_calls, 98*len(calls))
            self.assertGreater(vm.native_gate.render_states, 1600)
            if not retained:
                self.assertIs(vm.encoder.borrowed[COMMAND][RPIPE], vm.objects[RPIPE])
                self.assertIs(vm.encoder.borrowed[COMMAND][ZSTATE], vm.objects[ZSTATE])

    def test_state_fallback_preserves_checked_prefix(self):
        for invalid, error in (((FILL, 2), 'fill or clip'), ((CLIP, 2), 'fill or clip'),
                               ((CULL, 3), 'invalid raster'), ((WIND, 2), 'invalid raster'),
                               ((RASTER_PIPE, 0), 'wrong receiver'), ((RASTER_PIPE, PIPE_A), 'wrong receiver'),
                               ((DEPTH_STATE, RPIPE), 'wrong receiver'), ((DEPTH_STATE, SIMPLE_Z), 'wrong depth')):
            vm, state = raster_fixture()
            vm.objects[SIMPLE_Z][1]['device'] = 2
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, error):
                invoke(vm, RASTER*2+(invalid, DRAW))
            self.assertEqual(len(state['records']), 2*len(RASTER))
            self.assertGreater(vm.native_gate.render_states, 0)
            self.assertFalse(vm.native_gate.binding_context)

    def test_state_batches_keep_command_lifetimes_and_overrides(self):
        vm, state = raster_fixture()
        invoke(vm, RASTER*2)
        self.assertEqual([vm.objects[token][2] for token in (RPIPE, ZSTATE)], [2, 2])
        vm.encoder._cancel(COMMAND)
        self.assertEqual([vm.objects[token][2] for token in (RPIPE, ZSTATE)], [1, 1])
        vm.encoder.active[COMMAND] = set()
        state.pop('_bindingEpoch')
        invoke(vm, (RASTER[2], *RASTER))
        self.assertEqual(vm.native_gate.reused_bindings, 2)
        self.assertEqual([vm.objects[token][2] for token in (RPIPE, ZSTATE)], [2, 2])
        before = vm.native_gate.render_states
        vm.objc.classes[ENC] = 500
        vm.objc._implementations[500, 'setCullMode:'] = CODE+64
        self.assertEqual(invoke(vm, RASTER, 7), 7*(RECEIVER+7))
        self.assertEqual(vm.native_gate.render_states, before)

    def test_state_batch_checks_record_capacity(self):
        from metal_abi import Record
        vm, state = raster_fixture()
        invoke(vm, RASTER)
        state['records'] = [Record(op=4)]*(65536-6)
        with self.assertRaisesRegex(ValueError, 'too many render records'):
            invoke(vm, RASTER)
        self.assertEqual(len(state['records']), 65536)
        self.assertEqual([r.op for r in state['records'][-6:]], [22, 55, 51, 35, 36, 52])


class RenderBindings(unittest.TestCase):
    @staticmethod
    def offsets(native=True, retained=False):
        from native_gate import RENDER_OFFSETS
        vm, state = RenderPayloads.fixture(native, retained)
        vm.objc._selector_names.update(dict(enumerate(RENDER_OFFSETS, 700)))
        return vm, state

    def test_float_raster_states_and_direct_draws_share_checked_bindings(self):
        from native_gate import FLOAT_OPS, DIRECT_DRAWS
        from unicorn.arm64_const import UC_ARM64_REG_S0 as S0
        vm, state = self.offsets()
        ref, control = self.offsets(False)
        calls = ((RASTER_PIPE, RPIPE), (716,), (717,), (718, 3, 5, 9),
                 (719, 3, 7, 10, 2), (720, 4, 2, 15, 4, 18))
        for host in (vm, ref):
            host.objc._selector_names.update(dict(enumerate(FLOAT_OPS + DIRECT_DRAWS, 716)))
            for i, bits in enumerate((0x3f100000, 0x80000000, 1, 0xc04ccccd)):
                host.uc.reg_write(S0+i, bits)
            invoke(host, calls, 4)
        self.assertEqual(snapshot(vm, state), snapshot(ref, control))
        self.assertEqual(state['draws'], control['draws'])
        self.assertEqual(state['records'][-1].args[:4], [2, 15, 4, 18])
        self.assertEqual(vm.native_gate.direct_draws, 9)
        self.assertEqual(vm.native_gate.float_sends, 6)
        for bad, reason in (((718, 2, 0, 3), 'topology'), ((719, 3, 0, 3, (1 << 64)-4), 'draw size'),
                            ((720, 3, (1 << 64)-4, 5, 2, 0), 'draw size')):
            n = len(state['records'])
            with self.assertRaisesRegex(ValueError, reason):
                invoke(vm, (calls[0], calls[1], bad))
            self.assertEqual(len(state['records']), n+2)

    def test_pass_state_and_topology_stay_in_render_run(self):
        import struct
        from native_gate import PASS_OPS
        vm, state = self.offsets()
        ref, control = self.offsets(False)
        draw = (INDEXED, 3, 1, BUF_B, 4, BUF_C, 16)
        calls = ((VBUF, BUF_A, 0, 0), (710, 2, 4088), (711, 0x1a08), (712, 0x1a38),
                 (710, 0, 4095), (RASTER_PIPE, RPIPE), draw)
        for host, desc in ((vm, state), (ref, control)):
            host.objc._selector_names.update(dict(enumerate(PASS_OPS, 710)))
            desc['visibilityBuffer'] = BUF_A
            host.uc.mem_write(0x1a08, struct.pack('<6d4Q', 123.5, -0., 640., 480., 0., 1., 5, 3, 601, 319))
            invoke(host, calls)
        before = vm.native_gate.render_states, vm.native_gate.render_calls
        for host in (vm, ref):
            invoke(host, calls)
        self.assertEqual(snapshot(vm, state), snapshot(ref, control))
        self.assertEqual(vm.native_gate.render_states - before[0], 5)
        self.assertEqual(vm.native_gate.render_calls - before[1], 1)
        for bad, why in (((710, 3, 0), 'invalid visibility result mode'), ((710, 1, 4), 'result offset'),
                         ((710, 1, 4096), 'result offset'), ((711, 0), 'invalid viewport'),
                         ((712, 0), 'invalid viewport'), ((INDEXED, 1, *draw[2:]), 'topology mismatch')):
            n = len(state['records'])
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, why):
                invoke(vm, (*calls[:-1], bad, draw))
            self.assertEqual(len(state['records']), n + len(calls) - 1)
        state['visibilityBuffer'] = 0
        n = len(state['records'])
        invoke(vm, (calls[0], (710, 0, 16)))
        self.assertEqual(len(state['records']), n+1)
        with self.assertRaisesRegex(ValueError, 'visibility result buffer required'):
            invoke(vm, (calls[0], (710, 1, 0)))

    def test_stage_offsets_across_mixed_indirect_draws(self):
        vm, state = self.offsets()
        ref, control = self.offsets(False)
        calls = ((VBUF, BUF_A, 8, 0), (FBUF, BUF_B, 0, 0),
                 (700, None, 0), (701, 32, 0),
                 (INDEXED, 3, 1, BUF_B, 4, BUF_C, None),
                 (INDEXED, 3, 0, BUF_A, 2, BUF_B, 4076))
        for n in (1, 48):
            self.assertEqual(invoke(vm, calls, n, 20), invoke(ref, calls, n, 20))
            self.assertEqual(snapshot(vm, state), snapshot(ref, control))
            self.assertEqual(list(vm.recent), ['msg '+op+' '+hex(RECEIVER)
                                                for op in list(ref.last_selectors)[-vm.recent.maxlen:]])
        self.assertGreater(vm.native_gate.render_calls, 90)
        self.assertGreater(vm.native_gate.render_bindings, 175)
        for ptr in (BUF_A, BUF_B, BUF_C):
            self.assertIs(vm.encoder.borrowed[COMMAND][ptr], vm.objects[ptr])
            self.assertEqual(vm.objects[ptr][2], 1)

    def test_mixed_nil_render_unbinds_do_not_leave_stale_slots(self):
        vm, state = stage_fixture()
        ref, control = stage_fixture(False)
        unbinds = ((VBUF, 0, 37, 1), (FBUF, 0, 19, 3), (VTEX, 0, 4), (FSAMP, 0, 1))
        for host in (vm, ref):
            invoke(host, RENDER_BINDS + unbinds)
        before = vm.native_gate.render_bindings
        for host in (vm, ref):
            invoke(host, (RENDER_BINDS[0], *unbinds))
        self.assertEqual(vm.native_gate.render_bindings - before, len(unbinds))
        self.assertEqual(snapshot(vm, state), snapshot(ref, control))
        for field in ('buffers', 'textures', 'samplers'):
            self.assertEqual(state[field], control[field])

    def test_offsets_forget_replaced_slots(self):
        for replacement in ((VBUF, 0, 0, 1), (380, GRID, 24, 1),
                            (383, 0x1880, 0x1898, 0, 3)):
            vm, state = self.offsets(retained=True)
            bind = (VBUF, BUF_A, 0, 1)
            offset = (700, 48, 1)
            invoke(vm, (bind, offset, replacement, bind, offset))
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, 'invalid buffer offset'):
                invoke(vm, (bind, offset, replacement, offset, bind))
            self.assertGreater(vm.native_gate.render_bindings, 0)
            self.assertFalse(state['buffers'].get((23, 1)))
            self.assertFalse(vm.native_gate.binding_context)

    def test_indirect_pair_registered_together_or_not_at_all(self):
        draw = (INDEXED, 3, 1, BUF_B, 4, BUF_C, 16)
        for last, error in ((draw, ''), ((*draw[:4], 2, BUF_C, 0), 'index buffer'),
                            ((INDEXED, 1, *draw[2:]), 'topology mismatch'),
                            ((*draw[:-1], 4077), 'arguments'), ((*draw[:-1], (1 << 64)-4), 'arguments')):
            vm, state = self.offsets()
            bind = (VBUF, BUF_A, 0, 0)
            invoke(vm, (bind, draw))
            vm.encoder._cancel(COMMAND)
            state = dict(state, status=0, records=[], buffers={}, data=[], draws=[])
            state.pop('_bindingEpoch', None)
            vm.objects[COMMAND][1] = state
            vm.encoder.active[COMMAND] = set()
            vm.encoder.borrowed[COMMAND] = {}
            if error:
                with self.subTest(last=last), self.assertRaisesRegex(ValueError, error):
                    invoke(vm, (bind, last))
                self.assertEqual(len(state['records']), 1)
                self.assertEqual(vm.native_gate.reused_bindings, 0)
                self.assertEqual(set(vm.encoder.borrowed[COMMAND]), {BUF_A})
            else:
                invoke(vm, (bind, last))
                self.assertEqual(vm.native_gate.reused_bindings, 2)
                self.assertEqual(set(vm.encoder.borrowed[COMMAND]), {BUF_A, BUF_B, BUF_C})
                self.assertEqual(vm.native_gate.render_calls, 1)
            self.assertEqual(vm.native_gate.bindings.pending_count, 0)

    def test_borrowed_render_binding_final_release_and_reuse(self):
        for native in (False, True):
            vm, state = stage_fixture(native, False)
            vm.abi.functions = set()
            vm.metal_labels, vm.pipeline = {}, None
            vm.objc.drop_refs = lambda p: None
            vm.metal_abi.release_buffer = lambda p: vm.metal_abi.buffers.pop(p)
            old = vm.objects[BUF_A]
            a, b = (VBUF, BUF_A, 12, 1), (FBUF, BUF_B, 8, 2)
            invoke(vm, (a, b))
            vm.encoder._cancel(COMMAND)
            state = dict(state, status=0, records=[], buffers={}, data=[])
            state.pop('_bindingEpoch', None)
            vm.objects[COMMAND][1] = state
            vm.encoder.active[COMMAND] = set()
            vm.encoder.borrowed[COMMAND] = {}
            bind_and_release(vm, (b, a))
            self.assertEqual([r.op for r in state['records']], [28, 23])
            self.assertNotIn(BUF_A, vm.objects)
            self.assertIs(vm.encoder.borrowed[COMMAND][BUF_A], old)
            if native:
                self.assertEqual(vm.native_gate.reused_bindings, 1)
                self.assertEqual(vm.native_gate.bindings.pending_count, 0)
                self.assertIsNone(old.slot)
            vm.alloc = lambda n: BUF_A
            vm.obj('MTLBuffer', dict(device=1, length=4096))
            vm.metal_abi.lib = None
            vm.encoder.send(RECEIVER, 'endEncoding', ())
            with self.assertRaisesRegex(ValueError, 'unretained Metal resource'):
                vm.encoder._submit(COMMAND, state)
            vm.encoder._cancel(COMMAND)
            self.assertEqual(vm.objects[BUF_A][2], 1)

    def test_inactive_stages_keep_bindings_without_extra_draw_commands(self):
        from metal_abi import pack_records
        snapshots = []
        extra = ((329, TEX, 127), (330, TEX, 1), (331, SAMP, 15), (332, SAMP, 0))
        for native in (False, True):
            vm, state = stage_fixture(native)
            invoke(vm, RENDER_BINDS + extra, 65, 4)
            self.assertEqual(len(state['records']), 6*65)
            self.assertEqual(state['extraStages']['Object', 'MTLTexture', 127], (TEX, 0))
            self.assertEqual(state['extraStages']['Mesh', 'MTLSamplerState', 0], (SAMP, 0))
            snapshots.append((snapshot(vm, state), state['extraStages'], bytes(pack_records(state['records']))))
            if native:
                self.assertGreater(vm.native_gate.render_bindings, 720)
            for call in ((329, TEX, 128), (332, SAMP, 16)):
                with self.assertRaisesRegex(ValueError, 'bad stage binding index'):
                    invoke(vm, (RENDER_BINDS[0], call))
        self.assertEqual(*snapshots)

    def test_random_stages_across_flush_boundaries(self):
        import random
        from native_gate import MAX_BINDINGS
        from metal_abi import pack_records
        rng = random.Random(3814)
        ref, control = stage_fixture(False)
        vm, state = stage_fixture()
        for guest in (ref, vm):
            guest.last_selectors = deque(maxlen=7)
        for n in (1, 17, 63, 64, 65, MAX_BINDINGS-1, MAX_BINDINGS, MAX_BINDINGS+1, 119):
            calls = []
            for i in range(n):
                op = rng.randrange(VBUF, FSAMP+1)
                if op <= MBUF:
                    calls.append((op, rng.choice((BUF_A, BUF_B)), 4*rng.randrange(1024),
                                  rng.choice((0, 1, 30))))
                elif op <= FTEX:
                    calls.append((op, TEX, rng.choice((0, 127))))
                else:
                    calls.append((op, SAMP, rng.choice((0, 15))))
            for guest in (ref, vm):
                invoke(guest, calls, 3)
            self.assertEqual(snapshot(vm, state), snapshot(ref, control))
            self.assertEqual(bytes(pack_records(state['records'])), bytes(pack_records(control['records'])))
            if n > 1:
                # Both controls can hit the same stale TB after a rewrite.
                # Compare with the source stream independently as well.
                tail = [ref.objc._selector_names[c[0]] for c in (calls*3)[-18:]]
                self.assertEqual(list(vm.last_selectors), tail[-7:])
                self.assertEqual(list(vm.recent), ['msg '+op+' '+hex(RECEIVER) for op in tail])
            for key in ('textures', 'samplers', 'extraStages'):
                self.assertEqual(state.get(key), control.get(key))
        self.assertGreater(vm.native_gate.render_bindings, 800)

    def test_rebinding_buffer_after_inline_bytes_retains_order(self):
        from metal_abi import Record
        for native in (False, True):
            vm, state = stage_fixture(native)
            state['data'] = []
            vm.objc._selector_names[334] = 'setVertexBytes:length:atIndex:'
            vm.uc.mem_write(LEFT, b'host')
            invoke(vm, (RENDER_BINDS[0], (334, LEFT, 4, 0), RENDER_BINDS[1], RENDER_BINDS[0]))
            records = state['records']
            self.assertEqual([r.op for r in records], [23, 24, 28, 23])
            self.assertEqual(records[1].length, 4)
            self.assertEqual(state['data'][0].raw[:records[1].length], b'host')
            self.assertEqual(bytes(records[0]), bytes(records[-1]))
            self.assertEqual(state['buffers'][23, 0], BUF_B)
            self.assertEqual(state['uniforms'], {})
            self.assertIs(type(records[-1]), Record)

    def test_mixed_render_stages_keep_records_and_diagnostics(self):
        for retained in (True, False):
            vm, state = stage_fixture(retained=retained)
            ref, control = stage_fixture(False, retained)
            calls = (*RENDER_BINDS, *RENDER_BINDS, *([DRAW]*32), (339, 3, 0, 3))
            for n in (1, 17):
                self.assertEqual(invoke(vm, calls, n, 20), invoke(ref, calls, n, 20))
                self.assertEqual(snapshot(vm, state), snapshot(ref, control))
                for k in ('textures', 'samplers', 'extraStages', 'uniforms'):
                    self.assertEqual(state[k], control[k])
                self.assertEqual(state['uniforms'], {})
                self.assertEqual(state['draws'][-1]['vertexBuffer'], BUF_B)
                self.assertEqual(state['draws'][-1]['texture'], TEX)
                self.assertEqual(state['draws'][-1]['sampler'], SAMP)
                self.assertEqual(list(vm.recent), ['msg '+op+' '+hex(RECEIVER)
                                                   for op in list(ref.last_selectors)[-18:]])
            gate = vm.native_gate
            self.assertEqual(gate.binding_calls, 0)
            self.assertEqual(gate.objc_calls, 18*len(calls))
            self.assertGreater(gate.render_bindings, 220)
            if retained:
                self.assertGreater(gate.render_calls, 500)
            else:
                self.assertEqual(gate.render_calls, 0)
                self.assertIs(vm.encoder.borrowed[COMMAND][TEX], vm.objects[TEX])
                self.assertIs(vm.encoder.borrowed[COMMAND][SAMP], vm.objects[SAMP])

    def test_mixed_render_rejects_invalid_inputs_and_preserves_prefix(self):
        for call, msg in (((VBUF, BUF_B, 4096, 0), 'invalid buffer device or offset'),
                          ((FBUF, BUF_B, 0, 31), 'invalid buffer slot'),
                          ((VTEX, TEX, 128), 'bad render binding index'),
                          ((MBUF, BUF_B, 4096, 3), 'invalid stage buffer offset'),
                          ((FSAMP, SAMP, 16), 'bad render binding index'),
                          ((FTEX, SAMP, 1), 'wrong receiver'),
                          ((OBUF, TEX, 1, 0), 'wrong receiver')):
            vm, state = stage_fixture()
            with self.subTest(call=call), self.assertRaisesRegex(ValueError, msg):
                invoke(vm, RENDER_BINDS*2+(call, DRAW))
            self.assertEqual(len(state['records']), 12)
            self.assertEqual(vm.events['objc_msgSend'], len(RENDER_BINDS)*2+1)
            self.assertGreater(vm.native_gate.render_bindings, 0)
            self.assertFalse(vm.native_gate.binding_context)

    def test_mixed_render_rechecks_encoder_and_device(self):
        vm, state = stage_fixture()
        invoke(vm, RENDER_BINDS*2)
        n = vm.native_gate.render_bindings
        vm.objects[BUF_C][1]['device'] = 2
        with self.assertRaisesRegex(ValueError, 'invalid buffer device or offset'):
            invoke(vm, (RENDER_BINDS[0], (VBUF, BUF_C, 0, 0)))
        self.assertEqual(vm.native_gate.render_bindings, n)
        vm.objc.classes[ENC] = 500
        vm.objc._implementations[500, 'setFragmentTexture:atIndex:'] = CODE+64
        self.assertEqual(invoke(vm, (RENDER_BINDS[0], (FTEX, TEX, 1)), 4), 4*(RECEIVER+7))
        self.assertEqual(vm.native_gate.render_bindings, n)
        self.assertNotIn((31, 1), state['textures'])


RP, Z, S, C = 0x1800, 0x1820, 0x1840, 0x1860
Z_GET, S_GET, LEVEL, SLICE, LOAD, STORE, CLEAR_S, GET_LOAD, GET_STORE, GET_LEVEL, GET_SLICE = range(401, 412)
ATTACHMENT_CALLS = (
    (RP, Z_GET), (Z, LEVEL, 2), (RP, Z_GET), (Z, SLICE, 3),
    (RP, Z_GET), (Z, LOAD, 1), (RP, Z_GET), (Z, STORE, 2),
    (RP, S_GET), (S, LOAD, 0), (RP, S_GET), (S, STORE, 1), (RP, S_GET), (S, CLEAR_S, 999),
    (C, LEVEL, 3), (C, SLICE, 2), (C, LOAD, 1), (C, STORE, 1))


def attachment_fixture(native=True, *, cpu_model=None):
    from encoder_abi import PASS, DEPTH, STENCIL, COLOR
    vm, state = fixture(native, resources=True, cpu_model=cpu_model)
    vm.heap_size = 0
    vm.objc.owned_arrays = {}
    vm.objc._selector_names.update(dict(enumerate((
        'depthAttachment', 'stencilAttachment', 'setLevel:', 'setSlice:', 'setLoadAction:', 'setStoreAction:',
        'setClearStencil:', 'loadAction', 'storeAction', 'level', 'slice'), Z_GET)))
    vm.objects[RP] = [PASS, dict(depthAttachment=Z, stencilAttachment=S), 1]
    for token, kind in ((Z, DEPTH), (S, STENCIL), (C, COLOR)):
        vm.alloc = lambda size: token
        vm.obj(kind, dict(loadAction=0, storeAction=0))
    return vm, state


def send_attachments(vm, calls, count=1):
    return invoke(vm, [c[1:] for c in calls], count, receivers=[c[0] for c in calls])


class VertexResets(unittest.TestCase):
    @staticmethod
    def fixture(native):
        from pipeline_abi import PipelineABI, VERTEX
        vm = ColorQueries.fixture(native)
        vm.pipeline = PipelineABI(vm)
        vm.objc._selector_names.update({610: 'attributes', 611: 'layouts',
                                        612: 'setObject:atIndexedSubscript:', 613: 'stride'})
        tokens = iter(range(0x3000, 0x4000, 32))
        vm.alloc = lambda size: next(tokens)
        v = vm.obj(VERTEX, {})
        m = vm.pipeline.send
        a, b = m(v, 'attributes', ()), m(v, 'layouts', ())
        slot = m(b, 'objectAtIndexedSubscript:', (30,))
        m(slot, 'setStride:', (64,))
        return vm, v, a, b, slot

    def test_nil_reset_drains_before_getters_and_preserves_escaped_slot(self):
        histories = []
        for native in (False, True):
            vm, v, a, b, slot = self.fixture(native)
            calls = ((v, 610), (a, 612, 0, 6), (v, 611), (b, 612, 0, 30))
            self.assertEqual(send_attachments(vm, calls*19+((slot, 613),)), 19*(a+b))
            self.assertEqual(vm.objects[a][1]['entries'], {})
            self.assertEqual(vm.objects[b][1]['entries'], {30: slot})
            self.assertEqual(vm.pipeline.deferred_vertex_defaults, 19)
            self.assertEqual(vm.pipeline.send(slot, 'stride', ()), 0)
            histories.append((vm.events, vm.last_selectors))
            if native:
                expected = ['msg ' + vm.objc._selector_names[sel] + ' ' + hex(p)
                            for p, sel, *_ in calls*19+((slot, 613),)]
                self.assertEqual(list(vm.recent), expected[-vm.recent.maxlen:])
        self.assertEqual(histories[0], histories[1])
        self.assertGreater(vm.native_gate.vertex_calls, 64)
        self.assertFalse(vm.native_gate.vertex.receiver)
        self.assertEqual(vm.native_gate.objc_calls, 77)

    def test_miss_keeps_copy_bounds_and_category_dispatch(self):
        from objc_registry import ClassInfo, Method
        from pipeline_abi import LAYOUT
        vm, v, a, b, slot = self.fixture(True)
        calls = ((v, 611), (b, 612, slot, 3), (v, 611), (b, 612, 0, 30))
        self.assertEqual(send_attachments(vm, calls), 2*b)
        copy = vm.objects[b][1]['entries'][3]
        self.assertEqual(vm.objects[copy][1]['stride'], 64)
        self.assertEqual(vm.objects[slot][1]['stride'], 0)
        with self.assertRaisesRegex(ValueError, 'index out of bounds'):
            send_attachments(vm, ((v, 611), (b, 612, 0, 31)))
        vm, v, a, b, slot = self.fixture(True)
        name = LAYOUT+'Array'
        vm.objc.classes[name] = 11
        cls = vm.objc.records[11] = ClassInfo(11, name, 12, 0, 32, False, True)
        op = 'setObject:atIndexedSubscript:'
        cls.methods[op] = Method(op, 612, '', CODE+64, False)
        vm.objc._implementations[11, op] = CODE+64
        self.assertEqual(send_attachments(vm, ((v, 611), (b, 612, 0, 30))), 2*b+7)
        self.assertEqual(vm.objects[slot][1]['stride'], 64)
        self.assertEqual(vm.native_gate.vertex_calls, 0)


class ColorQueries(unittest.TestCase):
    @staticmethod
    def fixture(native=True):
        from native_gate import COLOR_QUERIES
        from pipeline_abi import COLOR, DEFAULTS, PipelineABI
        vm = TextureQueries.fixture(native)
        vm.objc._selector_names.update(dict(enumerate(COLOR_QUERIES, 550)))
        vm.objc._selector_names[560] = 'setWriteMask:'
        vm.objects[C] = [COLOR, DEFAULTS[COLOR].copy(), 1]
        vm.kit.message = lambda *a: NotImplemented
        vm.foundation = vm.audio = None
        vm.pipeline = SimpleNamespace(vm=vm)
        vm.pipeline.send = PipelineABI.send.__get__(vm.pipeline)
        return vm

    def test_host_property_routes_preserve_aliases_fallback_and_guest_imps(self):
        from native_gate import COLOR_CLASS
        for native in (False, True):
            vm = self.fixture(native)
            vm.objc._selector_names.update({570: 'buffer', 571: 'parentTexture',
                                            572: 'writeMask', 573: 'label', 574: 'customValue'})
            def fallback(p, op, *args):
                if op == 'label':
                    return 42
                if op == 'customValue':
                    return 43
                self.fail('unexpected framework probe for '+op)
            vm.kit.message = fallback
            values = vm.objects[TEX][1]
            for parent in (0, 5111, 73):
                values.update(buffer=parent+1, parentTexture=parent)
                self.assertEqual(send_attachments(vm, ((TEX, 570), (TEX, 571), (C, 572))),
                                 2*parent+16)
            self.assertEqual(send_attachments(vm, ((C, 573), (C, 574))), 85)
            for cls, kind, ptr, op, sel in ((19, COLOR_CLASS, C, 'writeMask', 572),
                                            (20, 'MTLTexture', TEX, 'buffer', 570)):
                vm.objc.classes[kind] = cls
                vm.objc._implementations[cls, op] = CODE+64
                self.assertEqual(send_attachments(vm, ((ptr, sel),)), ptr+7)
                self.assertEqual(vm.events['imp.'+op], 1)

    def test_color_queries_refresh_after_setters_and_texture_switches(self):
        fast, scalar = self.fixture(), self.fixture(False)
        calls = (tuple((C, sel) for sel in range(550, 560))
                 + ((C, 560, 2), (C, 550), (C, 556), (TEX, 510), (TEX, 511), (C, 560, 15)))
        results = [send_attachments(g, calls, 10) for g in (scalar, fast)]
        self.assertEqual(results, [10*(17+3+112+767)]*2)
        self.assertEqual(fast.events, scalar.events)
        self.assertEqual(fast.last_selectors, scalar.last_selectors)
        self.assertEqual(fast.objects[C][1]['writeMask'], 15)
        self.assertEqual(fast.native_gate.objc_calls, len(calls)*10)
        self.assertEqual(fast.native_gate.color_queries, 100)
        self.assertEqual(fast.native_gate.texture_calls, 10)

    def test_mutable_selector_and_category_on_class_or_ancestor(self):
        from native_gate import COLOR_CLASS
        from objc_registry import ClassInfo, Method
        g = self.fixture()
        for op, expected in (('writeMask', 15), ('pixelFormat', 0)):
            g.uc.mem_write(LEFT, op.encode()+bytes(1))
            self.assertEqual(send_attachments(g, ((C, 550), (C, LEFT))), 1+expected)
        g.objc.classes[COLOR_CLASS] = 11
        for addr, name, parent in ((11, COLOR_CLASS, 12), (12, 'NSObject', 0)):
            g.objc.records[addr] = ClassInfo(addr, name, 13, parent, 32, False, True)
        for cls in (11, 12):
            methods = g.objc.records[cls].methods
            methods['isBlendingEnabled'] = Method('isBlendingEnabled', 559, '', CODE, False)
            self.assertEqual(send_attachments(g, ((C, 550), (C, 556)), 8), 8*16)
            methods.clear()
        self.assertEqual(g.native_gate.color_queries, 0)


class NilMessages(unittest.TestCase):
    def test_nil_receivers_never_resolve_or_drain_a_pending_query(self):
        vm, ref = TextureQueries.fixture(), TextureQueries.fixture(False)
        gate = vm.native_gate
        calls = ((TEX, 510), (0, 0), (0, 512), (0, 65535), (TEX, 511))
        for count in (13, 88):
            self.assertEqual(send_attachments(vm, calls, count), (112+767)*count)
            self.assertEqual(send_attachments(ref, calls, count), (112+767)*count)
            self.assertEqual((vm.events, vm.last_selectors), (ref.events, ref.last_selectors))
            self.assertEqual(list(vm.recent), ['msg pixelFormat ' + hex(TEX), 'msg width ' + hex(TEX)]*9)
            self.assertEqual(gate.state.nil_messages, gate.nil_messages)
            self.assertEqual(gate.objc_calls, vm.events['objc_msgSend'])
        self.assertEqual(gate.nil_messages, 3*(13+88))
        self.assertGreater(gate.texture_calls, 162)
        self.assertEqual(gate.state.inline_calls, int(gate.inline)*(gate.nil_messages+gate.texture_calls))


class TextureQueries(unittest.TestCase):
    @staticmethod
    def fixture(native=True):
        from metal_abi import MetalABI, TEXTURE_QUERIES
        vm, state = mixed_fixture(native)
        vm.metal_abi.send = MetalABI.send.__get__(SimpleNamespace(vm=vm))
        vm.objc._selector_names.update(dict(enumerate(TEXTURE_QUERIES, 510)))
        vm.objects[TEX][1].update(width=767, height=333, depth=4, pixelFormat=112)
        return vm

    def test_scalar_queries_preserve_results_and_order_across_drains(self):
        vm, ref = self.fixture(), self.fixture(False)
        gate = vm.native_gate
        calls = ((TEX, 510), (TEX, 511), (TEX, 511), (TEX, 512), (TEX, 512),
                 (TEX, 513), (TEX, 514), (TEX, 515), (TEX, 516), (TEX, 517), (TEX, 518), (TEX, 519))
        for width in (767, 921, 110):
            for g in (vm, ref):
                g.objects[TEX][1]['width'] = width
            x = send_attachments(vm, calls, 17)
            self.assertEqual(x, send_attachments(ref, calls, 17))
            self.assertEqual(x, 17*(112 + 2*width + 666 + 4 + 2 + 1 + 1 + 1 + 1))
            self.assertEqual((vm.events, vm.last_selectors), (ref.events, ref.last_selectors))
            self.assertEqual(gate.objc_calls, vm.events['objc_msgSend'])
            self.assertEqual((gate.texture.receiver, gate.texture.used), (0, 0))
        self.assertGreater(gate.texture_calls, 480)
        self.assertEqual(gate.state.inline_calls, int(gate.inline)*gate.texture_calls)
        history = ['msg ' + vm.objc._selector_names[sel] + ' ' + hex(ptr) for ptr, sel in calls*2]
        self.assertEqual(list(vm.recent), history[-vm.recent.maxlen:])

    def test_queries_do_not_cache_mutable_names_or_registered_methods(self):
        vm = self.fixture()
        gate = vm.native_gate
        for op, expected in (('width', 767), ('height', 333)):
            vm.uc.mem_write(LEFT, op.encode()+bytes(1))
            self.assertEqual(send_attachments(vm, ((TEX, 510), (TEX, LEFT)), 3), 3*(112+expected))
        self.assertEqual(gate.texture_calls, 0)
        vm.objc.classes['MTLTexture'] = 500
        vm.objc._implementations[500, 'width'] = CODE+64
        self.assertEqual(send_attachments(vm, ((TEX, 510), (TEX, 511)), 3), 3*(112+TEX+7))
        self.assertEqual(vm.events['imp.width'], 3)
        self.assertEqual(gate.texture_calls, 0)

    def test_switch_detach_and_late_registration(self):
        vm = self.fixture()
        gate = vm.native_gate
        other = 0x1180
        vm.alloc = lambda n: other
        vm.obj('MTLTexture', dict(device=1, width=311))
        del vm.objc._selector_names[511]
        self.assertEqual(send_attachments(vm, ((TEX, 512), (other, 512))), 334)
        vm.objc._selector_names[520] = 'width'
        calls = ((TEX, 512), (TEX, 520), (other, 512), (other, 520))
        self.assertEqual(send_attachments(vm, calls), 333+767+1+311)
        self.assertEqual(gate.texture_calls, 2)
        gate.forget(TEX)
        self.assertEqual(send_attachments(vm, calls), 333+767+1+311)
        self.assertEqual(gate.texture_calls, 3)


class RenderPassImports(unittest.TestCase):
    def test_attachment_getters_return_identity_and_updates_flush_on_reads(self):
        ref, _ = attachment_fixture(False)
        vm, _ = attachment_fixture()
        reads = ((Z, GET_LEVEL), (Z, GET_SLICE), (C, GET_STORE), (S, GET_LOAD))
        steps = ((ATTACHMENT_CALLS, 5), (reads, 1),
                 (((RP, Z_GET), (Z, LOAD, 2), (RP, Z_GET), (Z, STORE, 1)), 31),
                 (((Z, GET_LOAD), (Z, GET_STORE)), 1))
        messages = []
        for calls, loops in steps:
            self.assertEqual(send_attachments(vm, calls, loops), send_attachments(ref, calls, loops))
            for ptr in (RP, Z, S, C):
                self.assertEqual(tuple(vm.objects[ptr]), tuple(ref.objects[ptr]))
            self.assertEqual((vm.events, vm.last_selectors), (ref.events, ref.last_selectors))
            for call in calls*loops:
                messages.append('msg '+vm.objc._selector_names[call[1]]+' '+hex(call[0]))
            self.assertEqual(list(vm.recent), messages[-vm.recent.maxlen:])
            self.assertIsNone(vm.native_gate.attachment_context)
            self.assertEqual((vm.native_gate.attachment.child, vm.native_gate.attachment.used), (0, 0))
        self.assertEqual(vm.objects[S][1]['clearStencil'], 999 & 255)
        gate = vm.native_gate
        self.assertGreater(gate.attachment_calls, 180)
        self.assertEqual(gate.objc_calls, vm.events['objc_msgSend'])
        self.assertEqual(gate.state.inline_calls, int(gate.inline)*gate.attachment_calls)

    def test_attachment_switch_flushes_before_invalid_send_and_respects_hooks(self):
        from encoder_abi import DEPTH
        vm, _ = attachment_fixture()
        with self.assertRaisesRegex(ValueError, 'invalid render attachment'):
            vm.objects[0x110] = ['MTLRenderPassColorAttachmentDescriptorArray', [C], 1]
            vm.objc._selector_names[500] = 'objectAtIndexedSubscript:'
            send_attachments(vm, ATTACHMENT_CALLS+((0x110, 500, 9),))
        self.assertEqual(vm.objects[C][1]['loadAction'], 1)
        self.assertEqual(vm.objects[Z][1]['slice'], 3)
        self.assertIsNone(vm.native_gate.attachment_context)
        # No previous class lookup or writable selector may bypass a guest IMP.
        vm, _ = attachment_fixture()
        vm.objc.classes[DEPTH] = 500
        vm.objc._implementations[500, 'setLoadAction:'] = CODE+64
        self.assertEqual(send_attachments(vm, ((RP, Z_GET), (Z, LOAD, 1)), 3), 3*(Z+Z+7))
        self.assertEqual(vm.objects[Z][1]['loadAction'], 0)
        self.assertEqual(vm.native_gate.attachment_calls, 0)

    def test_attachment_uses_only_immutable_selectors_and_live_attachment_tokens(self):
        vm, _ = attachment_fixture()
        vm.uc.mem_write(LEFT, b'setLoadAction:\0')
        send_attachments(vm, ((RP, Z_GET), (Z, LEFT, 2)))
        self.assertEqual(vm.objects[Z][1]['loadAction'], 2)
        vm.uc.mem_write(LEFT, b'setStoreAction:\0')
        send_attachments(vm, ((RP, Z_GET), (Z, LEFT, 3)))
        self.assertEqual(vm.objects[Z][1]['storeAction'], 3)
        vm.native_gate.forget(Z)
        send_attachments(vm, ATTACHMENT_CALLS[:8])
        self.assertEqual(vm.native_gate.attachment_calls, 0)
        self.assertEqual(vm.objects[Z][1]['loadAction'], 1)

    def test_attachment_does_not_copy_stencil_actions_to_color(self):
        vm, _ = attachment_fixture()
        vm.kit.message = lambda p, op, *args: 157
        self.assertEqual(send_attachments(vm, ((RP, S_GET), (S, CLEAR_S, 2),
                                               (C, LOAD, 1), (C, CLEAR_S, 3))), S+157)
        self.assertEqual(vm.objects[S][1]['clearStencil'], 2)
        self.assertNotIn('clearStencil', vm.objects[C][1])

    def test_registered_attachment_honors_overrides_and_texture_lifetime(self):
        from encoder_abi import COLOR
        from objc_registry import ClassInfo, Method
        vm, _ = attachment_fixture()
        vm.objc.classes[COLOR] = 11
        for addr, name, parent in ((11, COLOR, 12), (12, 'NSObject', 0)):
            vm.objc.records[addr] = ClassInfo(addr, name, 13, parent, 8, False, True)
        vm.objc._selector_names.update({513: 'setTexture:', 514: 'texture', 515: 'setResolveTexture:',
                                        516: 'resolveTexture'})
        vm.objects[TEX] = ['MTLTexture', {}, 1]
        calls = ((C, 513, TEX), (C, 514), (C, 515, 0), (C, STORE, 1),
                 (C, 515, TEX), (C, 516), (C, 513, TEX), (C, LOAD, 2))
        self.assertEqual(send_attachments(vm, calls), TEX*2)
        self.assertEqual(vm.native_gate.attachment_calls, 6)
        self.assertEqual(vm.objects[TEX][2], 3)
        self.assertEqual(vm.objc.owned_arrays[C], (TEX, TEX))
        self.assertEqual(send_attachments(vm, ((C, 513, 0), (C, 516), (C, 515, 0))), TEX)
        self.assertEqual(vm.objects[TEX][2], 1)
        self.assertNotIn(C, vm.objc.owned_arrays)
        vm.objc.records[12].methods['setStoreAction:'] = Method('setStoreAction:', STORE, '', CODE+64, False)
        vm.native_gate.invalidate_host_sends()
        self.assertEqual(send_attachments(vm, ((C, 514), (C, STORE, 2))), C+7)
        self.assertEqual(vm.objects[C][1]['storeAction'], 1)
        self.assertEqual(vm.events['imp.setStoreAction:'], 1)

    def test_standard_pass_and_attachment_selectors(self):
        from encoder_abi import PASS, COLOR, DEPTH, STENCIL
        for native in (False, True):
            vm, _ = fixture(native, resources=True)
            vm.heap_size = 0
            # A direct send must not visit unrelated framework adapters.
            for kind, data, op, arg, expected in (
                (PASS, {'depthAttachment': 16}, 'depthAttachment', 0, 16),
                (PASS, {'stencilAttachment': 32}, 'stencilAttachment', 0, 32),
                (COLOR+'Array', [16, 32], 'objectAtIndexedSubscript:', 1, 32),
                (COLOR, {}, 'setLoadAction:', 2, 0),
                (DEPTH, {}, 'setStoreAction:', 1, 0),
                (STENCIL, {}, 'setSlice:', 4, 0),
                (CMD, dict(records=[], status=4), 'status', 0, 4),
            ):
                vm.objects[RECEIVER] = [kind, data, 1]
                vm.objc._selector_names[400] = op
                self.assertEqual(invoke(vm, ((400, arg),), 3), expected*3)
                self.assertEqual(vm.events['msg.' + op], 3)
                if op.startswith('set'):
                    self.assertEqual(list(data.values()), [arg])
            self.assertEqual(vm.events['objc_msgSend'], 21)
            self.assertEqual(vm.last_selectors[-1], 'status')

    def test_guest_override_precedes_direct_attachment_and_blit_sends(self):
        from encoder_abi import PASS, COLOR
        for kind, op in ((PASS, 'depthAttachment'), (COLOR, 'setLoadAction:'),
                         ('MTLBlitCommandEncoder', 'endEncoding'), (CMD, 'commit')):
            vm, _ = fixture()
            vm.objects[RECEIVER] = [kind, {}, 1]
            vm.objc._selector_names[400] = op
            vm.objc.classes[kind] = 500
            vm.objc._implementations[500, op] = CODE+64
            self.assertEqual(invoke(vm, ((400, 2),), 13), 13*(RECEIVER+7))
            self.assertEqual(vm.events['imp.'+op], 13)
            self.assertEqual(vm.objects[RECEIVER][1], {})

    def test_labels_and_unknown_selectors_follow_framework_order(self):
        from encoder_abi import DEPTH
        vm, _ = fixture()
        vm.objects[RECEIVER] = [DEPTH, {}, 1]
        seen = []
        vm.kit.message = lambda p, op, *args: seen.append(op) or 230
        for op in ('label', 'setLabel:', 'unknownSelector:'):
            vm.objc._selector_names[400] = op
            self.assertEqual(invoke(vm, ((400, 2),)), 230)
        self.assertEqual(seen, ['label', 'setLabel:', 'unknownSelector:'])


class ReadbackTests(unittest.TestCase):
    def test_wait_commit_uses_optional_callback_free_symbol_once(self):
        from metal_abi import commit_for_wait
        calls = []

        def legacy(cmd, callback, context):
            callback(context)
            calls.append(('old', cmd))
            return True

        lib = SimpleNamespace(rm_commit=legacy)
        self.assertTrue(commit_for_wait(lib, 3))
        lib.rm_commit_unobserved = lambda cmd: calls.append(('new', cmd)) or cmd == 4
        self.assertTrue(commit_for_wait(lib, 4))
        self.assertFalse(commit_for_wait(lib, 5))
        self.assertEqual(calls, [('old', 3), ('new', 4), ('new', 5)])

    def test_readback_reuse_requires_completed_copy_and_same_device(self):
        import ctypes as ct
        from metal_abi import MetalABI
        abi = MetalABI.__new__(MetalABI)
        handles, destroyed, recorded = [], [], []

        def make(*args):
            result = len(handles) + 1
            handles.append(result)
            return result

        def record(queue, records, n):
            self.assertEqual([r.op for r in records], [1, 9, 4])
            recorded.append((queue, records[1].b))
            return make()

        def encode(row, dst):
            row.op, row.b = 9, dst

        memory = ct.create_string_buffer(512)
        abi._readback = None
        abi.vm = SimpleNamespace(metal=SimpleNamespace(checked=lambda h: h, destroy=destroyed.append))
        abi.lib = SimpleNamespace(rm_object=make, rm_buffer=make, rm_record=record,
                                  rm_commit=lambda *args: True, rm_wait=lambda *args: True,
                                  rm_status=lambda cmd: 4, rm_contents=lambda buffer: ct.addressof(memory))
        def copy(device=70, n=64, token=1):
            return abi._download(device, n, encode, drawable=token)
        first = copy()
        memory[0] = 1
        for i in range(2048):
            self.assertEqual(copy(), bytes([1])+bytes(63))
        self.assertEqual(first, bytes(64))
        self.assertEqual(set(recorded), {(1, 2)})
        self.assertEqual(destroyed, handles[2:])
        for args in ((70, 128, 1), (71, 128, 1), (71, 128, 2)):
            prev = recorded[-1]
            copy(*args)
            self.assertNotEqual(prev, recorded[-1])
            self.assertEqual(destroyed[-3:-1], list(reversed(prev)))
        cache = recorded[-1]
        copy(token=None)
        self.assertNotEqual(recorded[-1], cache)
        self.assertEqual(destroyed[-2:], list(reversed(recorded[-1])))
        abi.lib.rm_status = lambda cmd: 5
        with self.assertRaisesRegex(ValueError, 'GPU download failed'):
            copy(71, 128, 2)
        self.assertEqual(cache, recorded[-1])
        self.assertIsNone(abi._readback)
        self.assertCountEqual(destroyed, handles)
        abi.lib.rm_status = lambda cmd: 4
        copy()
        abi._release_readback()
        abi._release_readback()
        self.assertCountEqual(destroyed, handles)


class RenderImports(unittest.TestCase):
    def test_command_packing_matches_ctypes(self):
        import ctypes as ct
        from metal_abi import Record, pack_records
        for n in (0, 1, 15, 16, 17, 2049, 65536):
            head = Record(op=2)
            body = Record(op=46, a=0xaaff002200000001, b=0x22, slot=4)
            tail = Record(op=4)
            body.args[2] = (1 << 64) - 4
            body.floats[5] = -0.0
            payload = ct.create_string_buffer(b'pack')
            inline = Record(op=13, slot=2, data=ct.cast(payload, ct.c_void_p), length=4)
            rows = ([head, inline] + [body] * max(0, n-3) + [tail])[:n]
            original = (Record * n)(*rows)
            packed = pack_records(rows)
            self.assertEqual(bytes(packed), bytes(original))
            self.assertEqual(ct.addressof(packed) % ct.alignment(Record), 0)
            if n >= 3:
                body.args[2] = 4
                self.assertEqual(bytes(packed), bytes(original))
                self.assertEqual(ct.string_at(packed[1].data, 4), b'pack')
        with self.assertRaisesRegex(ValueError, 'invalid command record'):
            pack_records([bytes(Record())]*16)

    def test_compact_runs_copy_checked_records_and_uploads(self):
        from array import array
        import ctypes as ct
        from metal_abi import DrawCommands, Record, pack_records
        from encoder_abi import compute_batches
        payload = ct.create_string_buffer(b'inline')
        inline = Record(op=13, data=ct.cast(payload, ct.c_void_p), length=6)
        upload = [Record(op=1), Record(op=5, a=123, b=456), Record(op=4)]
        head = [Record(op=2), inline, Record(op=4), Record(op=3, a=2)]
        commands = DrawCommands(head)
        expected = head.copy()
        for op, field in ((45, 0), (46, 2), (46, 2), (45, 0)):
            base = Record(op=op, slot=3, a=7, b=11 if op == 46 else None)
            base.args[:3] = 1, 44, 80
            commands.append(base)
            expected.append(base)
            values = array('Q', [0, 40, 20, 40, (1 << 34)+4]*17)
            commands.indirect(base, memoryview(values))
            for offset in values:
                copy = Record.from_buffer_copy(base)
                copy.args[field] = offset
                expected.append(copy)
            values[0] = 100
            self.assertEqual(bytes(commands[-1]), bytes(expected[-1]))
        commands.extend([Record(op=4), Record(op=56), Record(op=21), Record(op=4)])
        expected.extend([Record(op=4), Record(op=56), Record(op=21), Record(op=4)])
        self.assertEqual(list(compute_batches(commands)), [commands])
        self.assertEqual(len(commands), len(expected))
        self.assertEqual([bytes(r) for r in commands], list(map(bytes, expected)))
        for i in range(-len(expected), len(expected)):
            self.assertEqual(bytes(commands[i]), bytes(expected[i]))
        for i in (-len(commands)-1, len(commands)):
            with self.assertRaises(IndexError):
                commands[i]
        self.assertEqual([bytes(r) for r in commands[2:-1:7]], list(map(bytes, expected[2:-1:7])))
        before = bytes(pack_records(expected, upload))
        packed = pack_records(commands, upload)
        self.assertEqual(bytes(packed), before)
        self.assertEqual(ct.addressof(packed) % ct.alignment(Record), 0)
        commands[5].args[0] = 123
        self.assertEqual(bytes(packed), before)
        del commands, expected, upload, payload, inline, head
        self.assertEqual(ct.string_at(packed[4].data, 6), b'inline')

    def test_dense_heads_and_lengths_reconstruct_all_records(self):
        import ctypes as ct
        from metal_abi import Record, pack_records, pack_runs, state_records
        from native_gate import MAX_DRAWS
        for indexed in (True, False):
            call, step, field = (DRAW, 20, 2) if indexed else (DRAW_SIMPLE, 16, 0)
            vm, state = fixture()
            count = MAX_DRAWS*2+79
            invoke(vm, (call,), count, step)
            records = state['records']
            self.assertEqual(sum(n for _, n in records.groups()), count)
            self.assertEqual([r.op for r in state_records(records)], [46 if indexed else 45]*3)
            payload = ct.create_string_buffer(b'held')
            upload = [Record(op=13, slot=1, data=ct.cast(payload, ct.c_void_p), length=4)]
            raw, lengths = pack_runs(records, upload)
            self.assertEqual(list(lengths), [1, MAX_DRAWS+1, MAX_DRAWS+1, 77])
            self.assertEqual(sum(lengths), count+1)
            expanded = []
            for head, n in zip(raw, lengths):
                for i in range(n):
                    item = Record.from_buffer_copy(head)
                    if n > 1:
                        item.args[field] += i*step
                    expanded.append(bytes(item))
            self.assertEqual(b''.join(expanded), bytes(pack_records(records, upload)))
            self.assertIsNone(pack_runs(records, upload))
            records[-1].args[field] = 12
            self.assertEqual(pack_records(records, upload)[-1].args[field], 12)
            self.assertEqual(raw[-1].args[field], (count-77)*step)
            del payload, upload, records
            self.assertEqual(ct.string_at(raw[0].data, 4), b'held')

    def test_dense_runs_never_infer_discontinuous_offsets(self):
        from metal_abi import DrawCommands, Record, pack_records, pack_runs
        for indexed in (False, True):
            call, step, field = (DRAW, 20, 2) if indexed else (DRAW_SIMPLE, 16, 0)
            for position in (0, 1, 8, 20):
                vm, state = fixture()
                offsets = [i*step for i in range(21)]
                offsets[position] += step
                invoke(vm, [(*call[:-1], n) for n in offsets])
                self.assertIsNone(pack_runs(state['records']))
                self.assertEqual([r.args[field] for r in pack_records(state['records'])], offsets)
            r = Record(op=46 if indexed else 45)
            r.args[field] = (1 << 34)+12
            commands = DrawCommands([r])
            with self.assertRaises(ValueError):
                commands.dense(r, 4, r.args[field]+2*step)
            with self.assertRaises(ValueError):
                commands.dense(r, 65537, r.args[field]+65536*step)
            commands.dense(r, 65536, r.args[field]+65535*step)
            raw, lengths = pack_runs(commands)
            self.assertEqual((raw[0].args[field], lengths[0]), ((1 << 34)+12, 65536))
            self.assertIsNone(pack_runs(commands, [Record(op=1)]))
            r.args[field] = 20
            self.assertEqual(pack_runs(commands)[0][0].args[field], (1 << 34)+12)

    def test_dense_before_and_after_binding_change(self):
        from metal_abi import pack_records, pack_runs
        vm, state = fixture()
        ref, ordinary = fixture(False)
        for guest in (vm, ref):
            invoke(guest, (DRAW,), 21, step=20)
            invoke(guest, (BIND_VERTEX,))
            invoke(guest, (DRAW_SIMPLE,), 27, step=16)
        raw, lengths = pack_runs(state['records'])
        self.assertEqual([r.op for r in raw], [46, 23, 45])
        self.assertEqual(list(lengths), [21, 1, 27])
        self.assertEqual(bytes(pack_records(state['records'])), bytes(pack_records(ordinary['records'])))
        self.assertEqual(state['draws'], ordinary['draws'])

    def test_compact_runs_validate_input_and_keep_compute_state(self):
        from array import array
        from metal_abi import DrawCommands, Record, pack_records
        for bad in (None, bytes(Record()), (Record * 1)()):
            with self.assertRaises(ValueError):
                DrawCommands([bad])
        typed = memoryview(array('Q', [80, 120, 160]))
        draw = Record(op=46, a=7, b=8)
        commands = DrawCommands([Record(op=3, a=11), draw])
        for invalid, source in ((typed, Record(op=4)), (typed, Record(op=46)), (typed[:0], draw),
                                (typed.cast('B'), draw), (typed, Record(op=46, data=7))):
            with self.assertRaises(ValueError):
                commands.indirect(source, invalid)
        commands.indirect(draw, typed)
        with self.assertRaises(ValueError):
            commands.indirect(draw, typed)
        with self.assertRaises(ValueError):
            commands.append(bytes(Record()))
        with self.assertRaises(ValueError):
            pack_records(commands, [bytes(Record())])
        dispatch = Record(op=19)
        dispatch.args[:6] = 7, 2, 1, 1, 2, 1
        commands.extend([Record(op=4), Record(op=56), dispatch, Record(op=21),
                         Record(op=20), Record(op=4), Record(op=39), Record(op=40)])
        enc = EncoderABI(None)
        enc._digest_launches(commands)
        enc._digest_launches(list(commands))
        self.assertEqual(enc.dispatch_log[0], enc.dispatch_log[1])
        enc._completed_batch(commands)
        self.assertEqual((enc.completed_dispatches, enc.direct_invocations, enc.indirect_grids,
                          enc.completed_concurrent_encoders, enc.completed_compute_barriers,
                          enc.fence_waits, enc.fence_updates), (2, 28, 1, 1, 1, 1, 1))

    def test_draw_history_owns_metadata_and_reused_offsets(self):
        from array import array
        from metal_abi import DrawHistory
        template = dict(vertex='first', indirectOffset=0)
        history = DrawHistory([template])
        source = array('Q', range(20, 20 * 2049, 20))
        history.indirect(template, memoryview(source))
        expected = [template, *(dict(template, indirectOffset=x) for x in source)]
        template['vertex'] = 'updated'
        source[0], source[-1] = 7, 9
        self.assertEqual(history[-1], expected[-1])
        history.append(dict(vertex='next'))
        history.indirect(history[-1], memoryview(source))
        expected.extend([dict(vertex='next'), *(dict(vertex='next', indirectOffset=x) for x in source)])
        self.assertEqual(history, expected)
        self.assertEqual(expected, history)
        for key in (0, 1, -1, -2, -len(expected), 2048, 2049, 2050, slice(-1, 32, -19)):
            self.assertEqual(history[key], expected[key])
        for key in (len(expected), -len(expected)-1):
            with self.assertRaises(IndexError):
                history[key]
        with self.assertRaises(ValueError):
            history.indirect(history[-1], memoryview(source))
        history.append(template)
        with self.assertRaises(ValueError):
            history.indirect(template, memoryview(source * 32))

    def test_runs_near_threshold_and_across_binding_changes(self):
        from metal_abi import DrawCommands, DrawHistory, pack_records
        for count in (15, 16, 17, 18, 513):
            checked, control = fixture(False)
            vm, state = fixture()
            for call in (DRAW, BIND_VERTEX, DRAW_SIMPLE, DRAW):
                n = 1 if call == BIND_VERTEX else count
                self.assertEqual(invoke(vm, (call,), n, step=20), invoke(checked, (call,), n, step=20))
            self.assertEqual(snapshot(vm, state), snapshot(checked, control))
            self.assertEqual(isinstance(state['records'], DrawCommands), count > 16)
            self.assertEqual(isinstance(state['draws'], DrawHistory), count > 16)
            self.assertEqual(bytes(pack_records(state['records'])), bytes(pack_records(control['records'])))

    def test_nil_releases_drain_armed_draws(self):
        vm, state = fixture(True)
        vm.abi.functions = set()
        args = (RECEIVER, SIMPLE, 3, ARGUMENTS, 0)
        draw = [0xD2800000 | (arg << 5) | i for i, arg in enumerate(args)] + [0xD63F02C0]
        # Two adjacent draws arm a batch. The first release must flush
        # it before the service observes state. The second can stay in C.
        observed = []
        def ref(p, delta):
            if not p:
                observed.append((len(state['draws']), delta))
                return 0
            return original(p, delta)
        original, vm.ref = vm.ref, ref
        vm.code(640, *draw, *draw, 0xD63F02A0, 0xD63F02A0, 0xD65F0300)
        vm.uc.reg_write_batch([(X0+21, vm.stubs['_objc_release']), (X0+22, vm.stubs['_objc_msgSend']),
                               (X0+24, RETURN)])
        vm.scheduler.run(CODE+640, RETURN, 1_000_000)
        self.assertEqual(len(state['draws']), 2)
        self.assertEqual(observed, [(2, -1)])
        self.assertEqual((vm.events['objc_release'], vm.native_gate.objc_calls), (2, 4))
        self.assertEqual(vm.native_gate.nil_arc_calls, 1)

    def test_render_records(self):
        for calls in ((DRAW,), (DRAW_SIMPLE,), (BIND_VERTEX, DRAW), (BIND_FRAGMENT, DRAW_SIMPLE),
                      (BIND_VERTEX, BIND_FRAGMENT, (OFFSET, None, 2), (FRAG_OFFSET, None, 3), DRAW)):
            with self.subTest(calls=calls):
                expected = None
                for native in (False, True):
                    vm, state = fixture(native)
                    self.assertEqual(invoke(vm, calls, 1025, step=20), 0)
                    self.assertEqual(len(state['records']), len(calls)*1025)
                    self.assertEqual([d['indirectOffset'] for d in state['draws']], list(range(0, 20500, 20)))
                    if native:
                        self.assertEqual(snapshot(vm, state), expected)
                        self.assertEqual(vm.native_gate.objc_calls, len(calls)*1025)
                    else:
                        expected = snapshot(vm, state)

    def test_bounds_are_checked_before_the_draw(self):
        for call, length, error in ((DRAW, 99, 'invalid indirect arguments'),
                                    (DRAW_SIMPLE, 95, 'invalid indirect arguments'),
                                    (BIND_VERTEX, 80, 'invalid buffer device or offset')):
            for native in (True, False):
                vm, state = fixture(native)
                buf = VERTICES if call == BIND_VERTEX else ARGUMENTS
                vm.objects[buf][1]['length'] = length
                with self.assertRaisesRegex(ValueError, error):
                    invoke(vm, (call,), 8, step=20)
                self.assertEqual(len(state['records']), 4)
                self.assertEqual(vm.events['objc_msgSend'], 5)
                self.assertEqual(vm.events['msg.'+SELECTORS[call[0]]], 4)

    def test_mixed_selectors_and_alignment(self):
        for invalid, error in (((INDEXED, 3, 1, INDICES, 2, ARGUMENTS, 0), 'invalid indirect index buffer'),
                               ((INDEXED, 3, 1, INDICES, 0, ARGUMENTS, 1), 'invalid indirect arguments'),
                               ((SIMPLE, 1, ARGUMENTS, 0), 'primitive topology mismatch'),
                               ((OFFSET, 0, 1), 'invalid buffer offset'),
                               ((BIND, VERTICES, 0, 31), 'invalid buffer slot')):
            vm, state = fixture()
            with self.assertRaisesRegex(ValueError, error):
                invoke(vm, (DRAW, DRAW, invalid))
            self.assertEqual(len(state['records']), 2)
            self.assertEqual(len(state['draws']), 2)
            self.assertEqual(vm.events['objc_msgSend'], 3)

    def test_encoder_close(self):
        vm, state = fixture()
        with self.assertRaisesRegex(ValueError, 'encoder no longer active'):
            invoke(vm, (DRAW, DRAW, (END,), DRAW))
        self.assertEqual([r.op for r in state['records']], [46, 46, 4])
        self.assertEqual(state['encoder'], 0)

    def test_unretained_and_writable_selectors(self):
        for retained in (True, False):
            vm, state = fixture(retained=retained)
            if retained:
                vm.objc._selector_names.clear()
                vm.uc.mem_write(LEFT, INDEXED_INDIRECT.encode()+b'\0')
                call = (LEFT, *DRAW[1:])
            else:
                call = DRAW
            self.assertEqual(invoke(vm, (call,), 67, step=4), 0)
            self.assertEqual(vm.objects[INDICES][2], 2 if retained else 1)
            self.assertEqual(len(state['draws']), 67)
            self.assertEqual(vm.events['msg.'+INDEXED_INDIRECT], 67)
            self.assertEqual(vm.native_gate.render_calls, 0)

    def test_registered_encoder_keeps_indirect_lookup_even_without_override(self):
        vm, state = fixture()
        vm.objc.classes[ENC] = 500
        self.assertEqual(invoke(vm, (DRAW,), 72, step=20), 0)
        self.assertEqual(vm.native_gate.render_calls, 0)
        self.assertEqual(vm.events['msg.'+INDEXED_INDIRECT], 72)
        self.assertEqual(len(state['draws']), 72)

    def test_guest_implementation_has_precedence(self):
        vm, state = fixture()
        vm.objc.classes[ENC] = 500
        vm.objc._implementations[500, INDEXED_INDIRECT] = CODE+64
        self.assertEqual(invoke(vm, (DRAW,), 72), 72*(RECEIVER+7))
        self.assertEqual(vm.events['imp.'+INDEXED_INDIRECT], 72)
        self.assertEqual(state['records'], [])

    def test_run_capacity_and_selector_history(self):
        from native_gate import MAX_DRAWS
        vm, state = fixture()
        count = MAX_DRAWS * 3 + 2
        self.assertEqual(invoke(vm, (DRAW_SIMPLE,), count, step=4), 0)
        gate = vm.native_gate
        self.assertTrue(0 < gate.render_calls < count)
        self.assertEqual(gate.state.inline_calls, gate.render_calls if gate.inline else 0)
        self.assertEqual(gate.objc_calls, count)
        self.assertIsNone(gate.draw_context)
        self.assertEqual((gate.draws.used, gate.draws.limit), (0, 0))
        self.assertEqual([r.args[0] for r in state['records']], list(range(0, count*4, 4)))
        self.assertEqual(list(vm.last_selectors), [INDIRECT]*24)
        self.assertEqual(list(vm.recent), ['msg '+INDIRECT+' '+hex(RECEIVER)]*18)

    def test_changed_scalars_and_mixed_runs(self):
        alt = (INDEXED, 4, 0, VERTICES, 2, INDICES, None)
        calls = (DRAW,)*8 + (DRAW_SIMPLE,)*5 + (BIND_VERTEX,) + (alt,)*3 + (DRAW,)*8
        checked, control = fixture(False)
        vm, state = fixture()
        self.assertEqual(invoke(vm, calls, 150, 24), invoke(checked, calls, 150, 24))
        self.assertEqual(snapshot(vm, state), snapshot(checked, control))
        self.assertGreater(vm.native_gate.render_calls, 0)

    def test_misaligned_repeated_offset_and_full_width(self):
        for bad in (1, 18, (1 << 64)-4):
            vm, state = fixture()
            with self.assertRaisesRegex(ValueError, 'invalid indirect arguments'):
                invoke(vm, (DRAW, DRAW, (*DRAW[:-1], bad)))
            self.assertEqual([r.args[2] for r in state['records']], [0, 0])
            self.assertEqual(vm.events['objc_msgSend'], 3)
            self.assertEqual(vm.events['msg.'+INDEXED_INDIRECT], 2)

    def test_flush_before_other_imports(self):
        for other in ('_malloc', '_probe', '_objc_retain'):
            vm, state = fixture()
            checked = []
            def observe(*args):
                checked.append((len(state['records']), vm.events['msg.'+INDEXED_INDIRECT]))
                return 0
            if other == '_malloc':
                index = (vm.stubs[other]-vm.native_gate.state.gate)//8
                vm.native_gate.handlers[index] = observe
            else:
                original = vm.service
                vm.service = lambda name, *args: observe() if name == other[1:] else original(name, *args)
            # Three draws then a different service on the same ARM64 slice.
            for i, value in enumerate(DRAW):
                vm.uc.reg_write(X0+1+i, value or 0)
            vm.uc.reg_write_batch([(X0+22, vm.stubs['_objc_msgSend']), (X0+23, vm.stubs[other])])
            vm.code(640, *((0xD2800000 | RECEIVER << 5, 0xD63F02C0)*3), 0xD63F02E0, 0xD65F0300)
            vm.scheduler.run(CODE+640, RETURN, 2_000_000)
            self.assertEqual(checked, [(3, 3)])
            self.assertIsNone(vm.native_gate.draw_context)

    def test_record_limit(self):
        vm, state = fixture()
        from metal_abi import Record
        state['records'].extend([Record(op=4)] * (65536-17))
        with self.assertRaisesRegex(ValueError, 'too many render records'):
            invoke(vm, (DRAW,), 20)
        self.assertEqual(len(state['records']), 65536)
        self.assertEqual(vm.events['objc_msgSend'], 18)
        self.assertEqual(len(state['draws']), 17)


if __name__ == '__main__':
    unittest.main()
