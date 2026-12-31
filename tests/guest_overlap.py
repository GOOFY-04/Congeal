"""Exercise GPU lifetimes and ARM64 callback continuations with a controlled backend."""
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
import struct
from threading import Event, get_ident
from types import SimpleNamespace
import unittest

from guest_render import CODE, COMMAND, PIPELINE, RETURN, fixture, invoke
from blocks_abi import Blocks
from command_queue import Queue
from metal_abi import MetalABI, Record
from pending_graphics import eligible
from runtime import PC, SP


class Readback(unittest.TestCase):
    def test_private_staging_lifetime_padding_and_failure(self):
        owner = get_ident()
        entered, release = Event(), Event()
        log, destroyed, issued = [], [], []
        data = ct.create_string_buffer(b'ab12cd34')

        def make(*args):
            self.assertEqual(get_ident(), owner)
            issued.append(len(issued) + 1)
            return issued[-1]

        def wait(cmd, scheduled):
            log.append((cmd, scheduled, get_ident() == owner))
            if not scheduled:
                entered.set()
                self.assertTrue(release.wait(5))
            return True

        def encode(r, dst):
            r.op, r.b = 9, dst

        abi = MetalABI.__new__(MetalABI)
        abi._readback = abi._transfer = None
        abi.vm = SimpleNamespace(metal=SimpleNamespace(checked=lambda h: h, destroy=destroyed.append))
        abi.lib = SimpleNamespace(rm_object=make, rm_buffer=make, rm_record=make, rm_wait=wait,
                                  rm_commit_unobserved=lambda cmd: True, rm_status=lambda cmd: 4,
                                  rm_contents=lambda dst: ct.addressof(data))
        with ThreadPoolExecutor(max_workers=1) as worker:
            def submit():
                return abi._download(70, 8, encode, drawable=1, row=2, pitch=4, executor=worker)
            try:
                self.assertIsNone(submit())
                self.assertTrue(entered.wait(5))
                self.assertIsNone(abi._readback)
                self.assertIsNone(abi.blit_status)
                self.assertFalse(destroyed)
                self.assertEqual(log, [(3, False, False)])
            finally:
                release.set()
            first, elapsed = abi.finish_download()
            self.assertGreater(elapsed, 0)
            self.assertEqual(abi.blit_status, 4)
            self.assertEqual(destroyed, [3])
            data[0] = b'X'
            submit()
            self.assertEqual(abi.finish_download()[0], b'Xbcd')
            self.assertEqual(first, b'abcd')
            self.assertEqual(destroyed, [3, 4])
            abi.lib.rm_status = lambda cmd: 5
            submit()
            with self.assertRaisesRegex(ValueError, 'GPU download failed'):
                abi.finish_download()
            self.assertIsNone(abi._readback)
            self.assertIsNone(abi._transfer)
            self.assertIsNone(abi.blit_status)
            self.assertCountEqual(issued, destroyed)
        with self.assertRaisesRegex(RuntimeError, 'shutdown'):
            submit()
        self.assertCountEqual(issued, destroyed)

        # The inline path orders the GPU work now and defers both the wait
        # and immutable copy. It never calls the closed worker.
        start = len(log)
        abi.lib.rm_status = lambda cmd: 4
        self.assertIsNone(abi._download(70, 8, encode, drawable=2, row=2, pitch=4, defer_copy=True))
        cmd = issued[-1]
        self.assertEqual(log[start:], [])
        self.assertIsNone(abi.blit_status)
        data[0] = b'Y'
        frame, elapsed = abi.finish_download()
        data[0] = b'Z'
        self.assertEqual(frame, b'Ybcd')
        self.assertGreater(elapsed, 0)
        self.assertEqual(log[start:], [(cmd, False, True)])
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            abi._download(70, 8, encode, drawable=2, executor=worker, defer_copy=True)
        with self.assertRaisesRegex(ValueError, 'only a drawable'):
            abi._download(70, 8, encode, defer_copy=True)
        abi._release_readback()
        self.assertCountEqual(issued, destroyed)

        # A staging buffer may outlive both producer queues. Never keep,
        # destroy, or accidentally reuse the first borrowed queue handle.
        queues = []
        abi.lib.rm_record = lambda q, *args: queues.append(q) or make()
        start = len(issued)
        for q in (77, 78):
            abi._download(70, 8, encode, drawable=2, row=2, pitch=4, defer_copy=True, queue=q)
            self.assertEqual(abi.finish_download()[0], b'Zbcd')
        self.assertEqual(queues, [77, 78])
        self.assertEqual(len(issued) - start, 3)
        self.assertIsNone(abi._readback[1])
        with self.assertRaisesRegex(ValueError, 'invalid drawable queue'):
            abi._download(70, 8, encode, drawable=2, defer_copy=True, queue=0)
        abi._release_readback()
        self.assertCountEqual(issued, destroyed)


COMMIT, STATUS, WAIT, CONTENTS, ENCODE = range(300, 305)
CALLBACK, COMPLETE = 0x1000, 0x1040
QUEUE = 501


def prepared(native):
    vm, state = fixture(native)
    # The callback stores both the command and its stack position. Clobber
    # caller-saved registers deliberately before returning via the trampoline.
    vm.code(352, 0x910003E2, 0xA9000801, 0xD28005A0, 0xD28005A1, 0xD65F03C0)
    vm.uc.mem_map(0x1000, 4096, 3)
    vm.uc.mem_map(vm.scheduler.main.stack, 4096, 3)
    vm.uc.reg_write(SP, vm.scheduler.main.stack + 4096)
    vm.objc._selector_names.update({
        COMMIT: 'commit', STATUS: 'status', WAIT: 'waitUntilCompleted',
        CONTENTS: 'contents', ENCODE: 'computeCommandEncoder'})
    state.update(commandQueue=QUEUE, status=0, encoder=0, targets={201}, present=0,
                 records=[Record(op=3), Record(op=4)], draws=[1],
                 scheduled=[CALLBACK], completed=[COMPLETE])
    vm.objects[1] = ['MTLDevice', 10, 1]
    vm.objects[QUEUE] = ['MTLCommandQueue', 1, 1]
    vm.encoder.queues.queues[QUEUE] = Queue(64, handle=21, active=1)
    vm.encoder.queues.commands[COMMAND] = QUEUE
    vm.encoder.overlap_present = True
    vm.trace = []
    log = []
    def wait(cmd, scheduled):
        log.append(('scheduled' if scheduled else 'completed', cmd))
        return True
    cb = Blocks(vm)
    cb.next_handler = vm.stubs['_probe']
    # Use an existing synthetic import as the Metal callback return stub.
    cb._release = lambda block: log.append(('release', block)) or 0
    vm.callbacks = cb
    vm.scheduler.main.metal_stack = cb.metal_stack
    vm.abi.get = lambda p: CODE + 352
    orig = vm.service
    def service(name, *args):
        if name == 'probe':
            return cb._advance()
        return orig(name, *args)
    vm.service = service
    vm.metal_abi.buffer_textures = {}
    vm.metal_abi.pending_uploads = lambda active: ([], [])
    vm.metal_abi.command_times = None
    vm.metal_abi.synchronized_buffers = vm.metal_abi.downloaded_bytes = 0
    vm.metal_abi.lib = SimpleNamespace(
        rm_record=lambda *args: 17, rm_commit_unobserved=lambda cmd: True, rm_wait=wait,
        rm_status=lambda cmd: 4 if ('completed', cmd) in log else 3)
    vm.metal = SimpleNamespace(checked=lambda v: v, destroy=lambda h: log.append(('drop', h)))
    vm.encoder.on_complete = lambda item: log.append(('notify', item['status']))
    return vm, state, log


class PipelineJobs(unittest.TestCase):
    def test_close_retires_unpublished_build_once(self):
        from concurrent.futures import Future
        from metal_jobs import Build, MetalJobs
        dropped = []
        vm = SimpleNamespace(metal=SimpleNamespace(destroy=dropped.append))
        jobs = MetalJobs(SimpleNamespace(vm=vm))
        for index, result in enumerate((123, 0)):
            f = Future()
            f.set_result((result, None))
            jobs.jobs[index] = Build(f, (), self.fail, 0)
        jobs.close()
        jobs.close()
        self.assertEqual(dropped, [123])
        self.assertEqual(jobs.completed, 0)

    def test_background_render_build_returns_only_on_its_originating_pthread(self):
        from guest_arena import pool_fixture, call
        from metal_jobs import MetalJobs
        from parallel import Parallel
        from pipeline_abi import PipelineABI, DEFAULTS, PIPELINE as DESC
        import threading
        for success in (True, False):
            vm = pool_fixture()
            vm.trace, vm.pipeline_failures = [], []
            s = vm.extension.threads
            s.parallel = Parallel(2, shared=True)
            self.addCleanup(s.parallel.close)
            s.metal_jobs = jobs = MetalJobs(s)
            vm.pipeline = abi = PipelineABI(vm)
            fn = vm.obj('MTLFunction', 12)
            device = vm.obj('MTLDevice', 11)
            data = dict(DEFAULTS[DESC], vertexFunction=fn, rasterizationEnabled=0)
            desc = vm.obj(DESC, data)
            error = vm.bytes(b'X'*8)
            started, release, storage = Event(), Event(), threading.local()
            caller = get_ident()
            def compile(dev, shader, frag, graphics, depth, stencil, samples, flags):
                self.assertNotEqual(get_ident(), caller)
                started.set()
                self.assertTrue(release.wait(3))
                self.assertEqual((dev, shader, frag, depth, samples, flags), (11, 12, None, 0, 1, 1))
                storage.reason = b'compile failed'
                return 123 if success else 0
            abi.lib = SimpleNamespace(rm_pipeline_raster=compile)
            vm.metal = SimpleNamespace(last_error=lambda: storage.reason)
            op = 'newRenderPipelineStateWithDescriptor:error:'
            selector = vm.objc.sel(op)
            vm.objc._selector_names[selector] = op
            stub = vm.stubs['_objc_msgSend']
            request = s.start(stub, device)
            request.initial_args = (selector, desc, error)
            other = s.start(stub, 1)
            # These three sends have reached the parent service boundary.
            s.main.parallel_service = request.parallel_service = other.parallel_service = stub
            original = vm.service
            def service(name, *args):
                if name == 'objc_msgSend':
                    if s.current is s.main:
                        s.pause('join', request.ident, 0)
                        return 0
                    if s.current is other:
                        self.assertTrue(started.wait(3))
                        self.assertEqual(bytes(vm.uc.mem_read(error, 8)), b'X'*8)
                        self.assertEqual(vm.objects[fn][2], 2)
                        data['vertexFunction'] = 0
                        release.set()
                        return 0
                return original(name, *args)
            vm.service = service
            try:
                call(vm, 'objc_msgSend', 1, 0)
            finally:
                release.set()
            self.assertEqual((jobs.started, jobs.completed, len(jobs.jobs)), (1, 1, 0))
            self.assertEqual(jobs.with_peers, 1)
            self.assertTrue(request.exited and other.exited)
            err, = struct.unpack('<Q', vm.uc.mem_read(error, 8))
            if success:
                self.assertFalse(err)
                self.assertEqual(abi.pipelines[request.result], 123)
                self.assertEqual(vm.objects[request.result][1]['vertexFunction'], fn)
                self.assertEqual(vm.objects[fn][2], 2)
            else:
                self.assertEqual(request.result, 0)
                self.assertEqual(vm.handle(err, 'NSError')['localizedDescription'], 'compile failed')
                self.assertEqual(vm.objects[fn][2], 1)


class GuardedWait(unittest.TestCase):
    def test_guarded_wait_backoff_is_per_queue_and_only_for_estimates(self):
        from submission_wait import WaitStats
        stats = WaitStats()
        a, b = Queue(64), Queue(64)
        t = SimpleNamespace(compute_ready=False, parallel_blocks=8192)
        group = [(t, 64)]
        stats.feedback(a, True, 1, 2)
        self.assertFalse(stats.defer(a, group))
        for delay in (1, 2, 4, 8, 8):
            stats.feedback(a, True, 0, 2)
            self.assertFalse(stats.defer(b, group))
            t.compute_ready = True
            self.assertFalse(stats.defer(a, group))
            t.compute_ready, t.parallel_blocks = False, -1
            self.assertFalse(stats.defer(a, group))
            t.parallel_blocks = 8192
            self.assertEqual(sum(stats.defer(a, group) for _ in range(9)), delay)
        self.assertEqual(stats.report()['skippedCost'], 23)
        stats.feedback(a, True, 1, 2)
        stats.feedback(a, False, 0, 2)
        self.assertEqual(a.wait_cooldown, 8)
        stats.feedback(a, False, 2, 2)
        self.assertEqual((a.wait_misses, a.wait_cooldown), (0, 0))
        self.assertFalse(stats.defer(a, group))

    def test_commit_keeps_callbacks_on_submitter_and_never_waits_twice(self):
        from metal_jobs import MetalJobs
        from parallel import Parallel
        from unicorn.unicorn_py3.unicorn import uclib
        if not hasattr(uclib, 'congeal_wait_guard_v1'):
            self.skipTest('requires guarded wait support')
        for success, suppressed in ((True, False), (False, False), (True, True), (True, 'done'), (True, 'cost')):
            vm, state, log = prepared(True)
            s = vm.scheduler
            s.parallel = Parallel(2, shared=True)
            self.addCleanup(s.parallel.close)
            s.metal_jobs = MetalJobs(s)
            vm.encoder.overlap_present = False
            vm.encoder.borrowed[COMMAND] = {PIPELINE: vm.objects[PIPELINE]}
            state['retainedReferences'] = 0
            vm.heap_size = 4096
            peer = s.start(CODE+64, 31)
            if suppressed == 'done':
                vm.metal_abi.lib.rm_status = lambda cb: 4
            elif suppressed == 'cost':
                peer.parallel_blocks = 8192
                vm.encoder.queues.queues[QUEUE].wait_cooldown = 1
            elif suppressed:
                # This peer would immediately trap. Do not stop the submitter
                # solely to discover an empty group when it reaches commit.
                s.parallel.short_starts[peer.pc] = 128
            self.assertTrue(s.parallel.shared.prepare(vm, s.parallel._imports(vm), 2))
            # The initial commit must reach the original SVC first.
            s.parallel.tiny_groups = 3
            s.parallel.cooldown = 1
            owner = get_ident()
            def wait(cb, scheduled):
                log.append(('completed', cb))
                log.append(('thread', get_ident(), scheduled))
                return success
            def checked(result):
                if not result:
                    raise RuntimeError('wait error')
                return result
            vm.metal.checked = checked
            vm.metal_abi.lib.rm_wait = ct.CFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_bool)(wait)
            def commit():
                return invoke(vm, ((COMMIT,), (STATUS,)), receivers=(COMMAND, COMMAND))
            if success:
                self.assertEqual(commit(), 4)
                if suppressed:
                    self.assertIsNone(peer.context)
                    self.assertIs(s.ready[0], peer)
                    self.assertFalse(peer.exited)
                else:
                    self.assertEqual(peer.result, 38)
                    self.assertTrue(peer.exited)
                self.assertEqual(vm.encoder.worker_waits.slices, int(not suppressed))
                self.assertEqual(vm.encoder.worker_waits.skipped, int(suppressed is True))
                self.assertEqual(vm.encoder.worker_waits.skipped_done, int(suppressed == 'done'))
                self.assertEqual(vm.encoder.worker_waits.attempts, int(not suppressed))
                self.assertEqual(vm.encoder.worker_waits.skipped_cost, int(suppressed == 'cost'))
                self.assertEqual(log[3:], [('notify', 4), ('release', CALLBACK), ('release', COMPLETE)])
                self.assertEqual(vm.encoder.queues.queues[QUEUE].active, 0)
                self.assertEqual(vm.objects[PIPELINE][2], 2)
                self.assertEqual(vm.events['objc_msgSend'], 2)
            else:
                with self.assertRaisesRegex(RuntimeError, 'wait error'):
                    commit()
                self.assertEqual(vm.encoder.submissions, 0)
                self.assertNotEqual(state['status'], 4)
                self.assertEqual(len(log), 3)
            self.assertIsNone(s.submission)
            self.assertFalse(vm.callbacks.metal_stack)
            self.assertEqual(log[:3], [('completed', 17), ('thread', owner, False), ('drop', 17)])


class Scheduled(unittest.TestCase):
    def test_present_uses_the_producer_queue_until_publication(self):
        # Exercise the real command state machine, including retirement of
        # the producer. A single-slot queue must use the completed path.
        for limit in (1, 2):
            with self.subTest(limit=limit):
                vm, state, log = prepared(True)
                enc = vm.encoder
                queue = enc.queues.queues[QUEUE]
                queue.limit = limit
                state.update(present=202, scheduled=[], completed=[])
                vm.objects[201] = ['MTLTexture', dict(width=1, height=1, pixelFormat=80), 1]
                vm.objects[202] = ['CAMetalDrawable', dict(texture=201), 1]
                vm.metal_abi.textures = {201: 404}
                state['records'][0].a = 404

                def copy(tex, *, reuse, executor, defer_copy, queue):
                    self.assertEqual((tex, reuse, executor, defer_copy), (201, True, None, True))
                    log.append(('copy', queue, state['status']))

                vm.metal_abi.blit_readback = copy
                vm.metal_abi.blit_status = 4
                vm.metal_abi.finish_download = lambda: (b'BGRA', 10)
                enc.on_present = lambda frame, raw: log.append(('present', frame['status'], raw))
                enc._submit(COMMAND, state)
                if limit == 2:
                    self.assertEqual(log, [('scheduled', 17), ('copy', 21, 3)])
                    self.assertIs(enc._present_queue, queue)
                    with self.assertRaisesRegex(ValueError, 'unfinished drawable command'):
                        enc.finish_present()
                    vm.pending_graphics.interrupt('unknown_import', CODE)
                else:
                    self.assertEqual(log[-1], ('copy', None, 4))
                    self.assertIsNone(enc._present_queue)
                self.assertEqual(state['status'], 4)
                self.assertIsNone(vm.pending_graphics)
                self.assertEqual(queue.active, 0)
                self.assertEqual(enc.presented, 0)
                enc.finish_present()
                enc.finish_present()
                self.assertEqual(log[-1], ('present', 4, b'BGRA'))
                self.assertIsNone(enc._present_queue)
                self.assertEqual((enc.presented, enc.readback_frames), (1, 1))

    def test_minimum_duration_applies_per_view(self):
        from unittest.mock import patch
        vm, state, _ = prepared(True)
        enc = vm.encoder
        enc.overlap_present = False
        vm.objects[201] = ['MTLTexture', dict(width=1, height=1, pixelFormat=80), 1]
        vm.objects[202] = ['CAMetalDrawable', dict(texture=201, view=80), 1]
        vm.metal_abi.textures = {201: 404}
        vm.metal_abi.blit_status = 4
        vm.metal_abi.blit_readback = lambda *args, **kwargs: b'BGRA'
        op = 'presentDrawable:afterMinimumDuration:'
        for invalid in (-1, float('nan'), float('inf')):
            vm.kit = SimpleNamespace(_doubles=lambda n: (invalid,))
            with self.assertRaisesRegex(ValueError, 'minimum duration'):
                enc.send(COMMAND, op, (202,))
        vm.kit = SimpleNamespace(_doubles=lambda n: (0.025,))
        enc.send(COMMAND, op, (202,))
        self.assertEqual(state['present'], 202)
        state.update(status=4, scheduled=[], completed=[])
        enc.last_present_times = {80: 20, 81: 100}
        with patch('encoder_abi.time.monotonic', return_value=20.01), patch('encoder_abi.time.sleep') as sleep:
            enc._present(202, state)
            self.assertAlmostEqual(sleep.call_args[0][0], 0.015)
        self.assertEqual(enc.last_present_times, {80: 20.01, 81: 100})

    def test_unwritten_layer_recycles_without_fabricating_a_frame(self):
        vm, state, log = prepared(True)
        enc = vm.encoder
        state.update(targets=set(), status=4, records=[], draws=[], scheduled=[], completed=[])
        vm.objects[201] = ['MTLTexture', {}, 1]
        vm.objects[202] = ['CAMetalDrawable', dict(texture=201, view=80), 2]
        vm.callbacks.metal_stack.append((0, COMMAND, 0))
        enc.drawables[80] = dict(texture=201, drawable=202, fresh=True)
        self.assertEqual(enc.send(202, 'texture', ()), 201)
        self.assertEqual(enc.send(202, 'present', ()), 0)
        self.assertTrue(state['displayed'])
        self.assertEqual(enc.unwritten_drawables, 1)
        self.assertNotIn(80, enc.drawables)
        self.assertEqual(enc.presented, 0)
        self.assertIsNone(enc.frame)
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc.send(202, 'present', ())
        state.pop('displayed')
        enc.drawables[80] = dict(texture=201, drawable=202, fresh=False)
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc.send(202, 'present', ())
        enc.drawables[80]['fresh'] = True
        vm.objects[201][1]['_cpuWritten'] = True
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc.send(202, 'present', ())
        self.assertEqual(enc.unwritten_drawables, 1)

    def test_later_empty_handler_consumes_only_a_live_completed_writer(self):
        vm, state, log = prepared(True)
        enc = vm.encoder
        enc.overlap_present = False
        state.update(present=0, status=4, scheduled=[], completed=[])
        vm.objects[201] = ['MTLTexture', dict(width=1, height=1, pixelFormat=80), 1]
        vm.objects[202] = ['CAMetalDrawable', dict(texture=201, view=80), 1]
        vm.metal_abi.textures = {201: 404}
        vm.metal_abi.blit_status = 4
        vm.metal_abi.blit_readback = lambda *args, **kwargs: b'BGRA'
        enc.drawables[80] = dict(texture=201, drawable=202)
        empty = dict(state, targets=set(), records=[], draws=[])
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc._present(202, dict(empty))
        enc._remember_drawable_writes(state)
        original = enc.queues.queues[QUEUE]
        enc.queues.queues[QUEUE] = Queue(64, handle=21, active=1)
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc._present(202, dict(empty))
        enc.queues.queues[QUEUE] = original
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc._present(202, dict(empty, status=0))
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc._present(202, dict(empty, records=[Record(op=4)]))
        enc._present(202, dict(empty))
        self.assertEqual((enc.frame, enc.presented), (b'BGRA', 1))
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc._present(202, dict(empty))
        enc._remember_drawable_writes(dict(state, displayed=True))
        with self.assertRaisesRegex(ValueError, 'completed target'):
            enc._present(202, dict(empty))

    def test_swapchain_present_without_cpu_copy_preserves_retirement_order(self):
        vm, state, log = prepared(True)
        enc = vm.encoder
        state.update(present=202, scheduled=[], completed=[])
        vm.objects[201] = ['MTLTexture', dict(width=1, height=1, pixelFormat=80), 1]
        vm.objects[202] = ['CAMetalDrawable', dict(texture=201), 1]
        vm.metal_abi.textures = {201: 404}
        state['records'][0].a = 404
        def submit(owner, desc, texture):
            self.assertIs(owner, vm)
            self.assertEqual((state['status'], texture, desc['pixelFormat']), (3, 404, 80))
            return {'frame': 1}, False
        enc.present_gpu = submit
        enc.on_present = lambda item, raw: log.append(('present', item['status'], item['swapchain'], raw))
        vm.metal_abi.blit_readback = lambda *a, **kw: self.fail('unrequested copy')
        vm.metal_abi.finish_download = lambda: self.fail('unrequested wait')
        enc._submit(COMMAND, state)
        with self.assertRaisesRegex(ValueError, 'unfinished drawable command'):
            enc.finish_present()
        vm.pending_graphics.interrupt('unknown_import', CODE)
        self.assertEqual(enc.presented, 0)
        enc.finish_present()
        self.assertEqual(log[-1], ('present', 4, {'frame': 1}, None))
        self.assertIsNone(enc.frame)
        self.assertNotIn('blitStatus', enc.last)
        self.assertEqual((enc.presented, enc.readback_frames, enc.readback_ns), (1, 0, 0))
        enc._presenting = (enc.last, None)
        enc.close()

    def test_committed_command_waits_for_predecessor_and_runs_its_own_guest_callbacks(self):
        for native in (False, True):
            with self.subTest(native=native):
                vm, first, log = prepared(native)
                second = 505
                state = dict(first, scheduled=[CALLBACK+128], completed=[COMPLETE+128])
                vm.objects[second] = ['MTLCommandBuffer', state, 1]
                vm.encoder.active[second] = set()
                queues = vm.encoder.queues
                queues.commands[second] = QUEUE
                queues.queues[QUEUE].active += 1
                queues.enqueue(COMMAND, first)
                queues.enqueue(second, state)
                self.assertEqual(invoke(vm, ((COMMIT,), (STATUS,)), receivers=(second, second)), 2)
                self.assertFalse(log)
                self.assertEqual(vm.objects[second][2], 2)
                self.assertEqual(invoke(vm, ((COMMIT,), (STATUS,)), receivers=(COMMAND, second)), 4)
                self.assertEqual([value for action, value in log if action == 'release'],
                                 [CALLBACK, COMPLETE, CALLBACK+128, COMPLETE+128])
                for block, ptr in ((CALLBACK, COMMAND), (CALLBACK+128, second)):
                    for base in (block, block+64):
                        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(base, 8))[0], ptr)
                    self.assertEqual(vm.objects[ptr][2], 1)
                self.assertFalse(vm.callbacks.metal_stack)
                self.assertFalse(queues.deferred)
                self.assertEqual(vm.uc.reg_read(PC), RETURN)
                self.assertEqual(vm.encoder.submissions, 2)
                self.assertEqual(queues.queues[QUEUE].active, 0)

    def test_callbacks_resume_once_and_preserve_the_red_zone(self):
        for native in (False, True):
            with self.subTest(native=native):
                vm, state, log = prepared(native)
                stack = vm.uc.reg_read(SP)
                vm.uc.mem_write(stack-128, b'Z'*128)
                result = invoke(vm, ((COMMIT,), (STATUS,), (WAIT,)),
                                receivers=(COMMAND,)*3)
                self.assertEqual(result, 4)
                self.assertEqual(vm.uc.reg_read(PC), RETURN)
                self.assertEqual(vm.uc.reg_read(SP), stack)
                self.assertEqual(vm.uc.mem_read(stack-128, 128), b'Z'*128)
                self.assertEqual(struct.unpack('<QQ', vm.uc.mem_read(CALLBACK, 16)), (COMMAND, stack))
                self.assertEqual(struct.unpack('<QQ', vm.uc.mem_read(COMPLETE, 16)), (COMMAND, stack-128))
                self.assertEqual(vm.events['objc_msgSend'], 3)
                self.assertEqual(log, [('scheduled', 17), ('release', CALLBACK), ('completed', 17),
                                       ('drop', 17), ('notify', 4), ('release', COMPLETE)])
                self.assertEqual(state['status'], 4)
                self.assertIsNone(vm.pending_graphics)
                self.assertEqual(vm.encoder.submissions, 1)
                self.assertEqual(vm.encoder.deferred_commands, 1)
                self.assertEqual(vm.objects[COMMAND][2], 1)
                self.assertEqual(vm.objects[PIPELINE][2], 1)
                self.assertEqual(vm.encoder.queues.queues[QUEUE].active, 0)
                self.assertFalse(vm.callbacks.metal_stack)

    def test_return_completes_pending_commands_without_another_import(self):
        for native in (False, True):
            vm, state, log = prepared(native)
            self.assertEqual(invoke(vm, ((COMMIT,),), receivers=(COMMAND,)), 0)
            self.assertEqual(state['status'], 4)
            self.assertIsNone(vm.pending_graphics)
            self.assertEqual(log[-1], ('release', COMPLETE))
            self.assertEqual(vm.uc.reg_read(PC), RETURN)

    def test_clock_interrupt_resumes_the_exact_instruction_with_pending_arc(self):
        from slice_clock import SliceClock
        from runtime import X0
        for native in (False, True):
            with self.subTest(native=native):
                vm, state, log = prepared(native)
                uc, main = vm.uc, vm.scheduler.main
                stack = uc.reg_read(SP)
                uc.mem_write(stack - 128, b'P' * 128)
                # Commit, enter a leaf loop, count exactly 9,000 iterations,
                # and return without another import. The native block timer
                # expires after 4,096 blocks even on a fast host.
                vm.code(640, 0xD2800000 | COMMAND << 5, 0xD2800001 | COMMIT << 5,
                        0xD63F02C0, 0xD2800000 | 9000 << 5, 0xD2800001,
                        0x91000421, 0xF1000400, 0x54FFFFC1, 0xD65F0300)
                uc.reg_write_batch([(X0+22, vm.stubs['_objc_msgSend']), (X0+24, RETURN)])
                clock = SliceClock(uc)
                stops = []

                def run(cpu, pc, stop, us, *, hints=False):
                    self.assertFalse(hints)
                    clock.run(cpu, pc, stop, 0 if not stops else us, hints=hints)
                    stops.append(cpu.reg_read(PC))
                    if len(stops) == 1:
                        self.assertEqual(stops[0], CODE + 660)
                        self.assertEqual(state['status'], 3)
                        self.assertIsNotNone(vm.pending_graphics)
                        self.assertFalse(vm.callbacks.metal_stack)
                        main.pending_return = PIPELINE

                vm.scheduler.clock = SimpleNamespace(run=run, yields=0)
                vm.scheduler.run(CODE + 640, RETURN, 60_000_000)
                self.assertEqual(stops, [CODE + 660, RETURN])
                self.assertEqual(uc.reg_read_batch([X0, X0 + 1, SP]), (0, 9000, stack))
                self.assertEqual(uc.mem_read(stack-128, 128), b'P'*128)
                self.assertEqual(main.pending_return, PIPELINE)
                self.assertEqual(state['status'], 4)
                self.assertEqual(vm.encoder.deferred_commands, 1)
                self.assertEqual(log.count(('release', COMPLETE)), 1)
                self.assertIsNone(vm.pending_graphics)

    def test_completion_failure_is_not_published(self):
        vm, state, log = prepared(True)
        vm.metal_abi.lib.rm_status = lambda cmd: 5 if ('completed', cmd) in log else 3
        with self.assertRaisesRegex(ValueError, 'GPU command did not complete'):
            invoke(vm, ((COMMIT,), (WAIT,)), receivers=(COMMAND,)*2)
        self.assertEqual(log, [('scheduled', 17), ('release', CALLBACK),
                               ('completed', 17), ('drop', 17)])
        self.assertEqual(vm.encoder.submissions, 0)
        self.assertEqual(vm.encoder.deferred_commands, 0)
        self.assertIsNone(vm.pending_graphics)
        self.assertNotEqual(state['status'], 4)

    def test_copy_after_commit_precedes_wait_and_survives_observer_error(self):
        for failure in (False, True):
            vm, state, log = prepared(True)
            enc = vm.encoder
            state.update(scheduled=[], completed=[])
            enc._presenting = ({}, None)
            enc._present_queue = enc.queues.queues[QUEUE]
            vm.metal_abi.lib.rm_commit_unobserved = lambda cb: log.append(('commit', cb)) or True
            def copy():
                self.assertEqual(enc.submissions, 0)
                log.append(('copy', 17))
                enc._presenting = None
                if failure:
                    raise ValueError('observer failed')
            enc.finish_present = copy
            if failure:
                with self.assertRaisesRegex(ValueError, 'observer failed'):
                    enc._submit(COMMAND, state)
            else:
                enc._submit(COMMAND, state)
            self.assertEqual(log[:4], [('commit', 17), ('copy', 17), ('completed', 17), ('drop', 17)])
            self.assertEqual(enc.readback_after_submit, int(not failure))
            self.assertEqual(enc.submissions, int(not failure))

    def test_private_or_recycled_queue_joins_before_commit(self):
        for previous in (None, Queue(64, handle=21, active=1)):
            vm, state, log = prepared(True)
            enc = vm.encoder
            state.update(scheduled=[], completed=[])
            enc._presenting = ({}, None)
            enc._present_queue = previous
            vm.metal_abi.finish_download = lambda: (b'pixels', 123)
            enc._publish_present = lambda *args: log.append('published')
            vm.metal_abi.lib.rm_commit_unobserved = lambda cb: log.append('commit') or True
            enc._submit(COMMAND, state)
            self.assertEqual(log[:2], ['published', 'commit'])
            self.assertIsNone(enc._present_queue)
            self.assertEqual(enc.readback_after_submit, 0)

    def test_teardown_drains_both_handles_even_when_wait_fails(self):
        vm, _, log = prepared(True)
        vm.encoder._presenting = ({}, None)
        def fail():
            log.append('abandon')
            raise ValueError('wait failed')
        vm.pending_graphics = SimpleNamespace(abandon=fail)
        vm.metal_abi.finish_download = lambda: log.append('join')
        vm.encoder._release_resources = lambda: log.append('cleanup')
        with self.assertRaisesRegex(ValueError, 'wait failed'):
            vm.encoder.close()
        self.assertEqual(log, ['abandon', 'join', 'cleanup'])
        self.assertIsNone(vm.encoder._presenting)

    def test_fallbacks_and_semaphore_tokens(self):
        from pending_graphics import Submission
        vm, state, _ = prepared(True)
        enc = vm.encoder
        self.assertTrue(eligible(enc, COMMAND, state))
        for patch in (dict(scheduled=[]), dict(retainedReferences=0), dict(events=[1]),
                      dict(records=[Record(op=39)]), dict(downloads=[1]), dict(textureDownloads=[1]),
                      dict(targets=set()), dict(indirect={1: True})):
            self.assertFalse(eligible(enc, COMMAND, dict(state, **patch)), patch)
        enc.queues.queues[QUEUE].limit = 1
        self.assertFalse(eligible(enc, COMMAND, state))
        enc.queues.queues[QUEUE].limit = 64
        vm.metal_abi.buffers[PIPELINE] = dict(borrowed=True)
        self.assertFalse(eligible(enc, COMMAND, state))
        vm.metal_abi.buffers.pop(PIPELINE)
        sub = Submission(enc, COMMAND, state, 17, 0, 0)
        vm.pending_graphics = sub
        sem = 550
        vm.objects[sem] = ['OS_dispatch_semaphore', dict(count=1), 1]
        self.assertFalse(sub.boundary('dispatch_semaphore_wait', [sem]))
        self.assertEqual(vm.objects[sem][1]['count'], 1)
        vm.objects[sem][1]['count'] = 0
        self.assertTrue(sub.boundary('dispatch_semaphore_wait', [sem]))
        self.assertTrue(sub.boundary('objc_msgSend', [PIPELINE, CONTENTS]))
        self.assertFalse(sub.boundary('objc_msgSend', [CALLBACK, CONTENTS]))
        self.assertTrue(sub.boundary('objc_msgSend', [COMMAND, WAIT]))
        self.assertFalse(sub.boundary('objc_msgSend', [QUEUE, ENCODE]))
        self.assertTrue(sub.boundary('pthread_cond_signal', [sem]))
        self.assertTrue(sub.boundary('unknown_import', []))
        vm.objc._selector_names[777] = 'unknownSelector:'
        self.assertTrue(sub.boundary('objc_msgSend', [QUEUE, 777]))
        self.assertTrue(sub.boundary('objc_msgSendSuper2', [QUEUE, ENCODE]))
        self.assertFalse(sub.boundary('objc_msgSend', [0, 777]))
        sub.abandon()
        self.assertIsNone(vm.pending_graphics)
        self.assertEqual(vm.objects[COMMAND][2], 1)


if __name__ == '__main__':
    unittest.main()
