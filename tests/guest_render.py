"""Run synthetic ARM64 render sends against the checked encoder, without a GPU."""
from collections import deque
from types import SimpleNamespace
import unittest

from guest_scheduler import CODE, LEFT, RETURN, SchedulerGuest, X0
from encoder_abi import BUFFERS, CMD, ENC, INDEXED_INDIRECT, INDIRECT, OFFSETS, EncoderABI
from objc_registry import ObjCRegistry

RECEIVER, COMMAND, PIPELINE, VERTICES, INDICES, ARGUMENTS = range(100, 106)
INDEXED, SIMPLE, BIND, FRAGMENT, OFFSET, FRAG_OFFSET, END = range(200, 207)
SELECTORS = dict(zip(range(INDEXED, END + 1), (INDEXED_INDIRECT, INDIRECT, *BUFFERS, *OFFSETS, 'endEncoding')))


def fixture(native=True, retained=True):
    vm = SchedulerGuest(native=native)
    vm._argument_batch()
    vm.last_selectors = deque(maxlen=24)
    vm.transitions = []
    vm.abi.immortal = set()
    vm.swift = {}
    vm.objc = registry = ObjCRegistry.__new__(ObjCRegistry)
    registry.vm, registry.registered, registry.records, registry.classes = vm, True, {}, {}
    registry._selector_names, registry._implementations = SELECTORS.copy(), {}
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


def invoke(vm, calls, count=1, step=0):
    # mov x0,#receiver / mov x1,#selector / ... / blr x22
    # Use x20 as the variable offset. Accumulate return codes in x21.
    insns = []
    for call in calls:
        for i, arg in enumerate((RECEIVER, *call)):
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
        state['records'].extend([None] * (65536-17))
        with self.assertRaisesRegex(ValueError, 'too many render records'):
            invoke(vm, (DRAW,), 20)
        self.assertEqual(len(state['records']), 65536)
        self.assertEqual(vm.events['objc_msgSend'], 18)
        self.assertEqual(len(state['draws']), 17)


if __name__ == '__main__':
    unittest.main()
