"""Local launcher invariants. No commercial applications, drivers or downloads required."""
import hashlib
from pathlib import Path
import plistlib
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest

from guest_compares import Guest, LEFT, RIGHT, LR, PC, RETURN, X0
from bundle import Program, entry_path, guest_inputs
from loader import MAX_LIBRARIES, initialization_order
from dyld_info import fixups
from encoder_abi import EncoderABI, command_interval, compute_batches
from guest_exec import GuestProcess
from metal_abi import (COPY_ALL, COPY_RANGE, DOWNLOAD, UPLOAD, MetalABI, Record, linear_storage,
                       resource_options, set_options, texture_size)
from objc_registry import Method, ObjCRegistry
from pipeline_abi import PipelineABI
from verify_geekbench import check_compute_cache, check_linear_storage
from runner import engine_digest, failure, diagnostic, record_lines
from host_cpu import high_qos, place_worker, topology, placement, worker_sets
from verify_cpu import check_frame_profile, check_placement
from swift_abi import SwiftABI
import math_abi
import indirect_compute as icb
import posix_abi
from unicorn.arm64_const import UC_ARM64_REG_S0 as S0, UC_ARM64_REG_FPCR as FPCR, UC_ARM64_REG_FPSR as FPSR
from geekbench import WORKLOADS, PARENT, INPUTS, summarize
from verify_geekbench import (check_geometry, check_imports, check_profile, check_readbacks, check_transfers, compare_readbacks,
                              compare_grid_runs, compare_intervals, readback_repeats, record_comparison,
                              transfer_comparison, ordered_readbacks, verify_grid_runs,
                              workload_geometry, workload_profiles, workload_timings)
from readback import GRID_RUN_LIMIT, record_digests, record_widths
from libc_fast import _install_memory, _install_scanners


def thin(cpu=0x100000c, kind=2):
    return struct.pack('<8I', 0xfeedfacf, cpu, 0, kind, 0, 0, 0, 0)


def dylib(install, deps=(), paths=()):
    """Small Mach-O directory for discovery tests. Integration tests use Clang."""
    def cmd(code, name, n=24):
        string = name.encode() + b'\0'
        size = (n + len(string) + 7) & ~7
        return (struct.pack('<3I', code, size, n).ljust(n, b'\0') + string).ljust(size, b'\0')

    commands = [struct.pack('<II16sQQQQIIII', 0x19, 72, b'__TEXT', 0, 16384, 0, 32, 5, 5, 0, 0),
                cmd(13, install), *(cmd(12, dep) for dep in deps),
                *(cmd(0x8000001c, path, 12) for path in paths)]
    data = b''.join(commands)
    return struct.pack('<8I', 0xfeedfacf, 0x100000c, 0, 6, len(commands), len(data), 0, 0) + data


def fat(cpu, wide=False):
    return struct.pack('>II', 0xcafebabf if wide else 0xcafebabe, 1) + (
        struct.pack('>IIQQII', cpu, 0, 40, 32, 0, 0) if wide
        else struct.pack('>IIIII', cpu, 0, 40, 32, 0) + bytes(12)
    ) + thin(cpu)


class PlacementTests(unittest.TestCase):
    def test_cpu_topology_and_placement(self):
        def entry(ident, group, n, grade, flags=0):
            return struct.pack('<IIIHB3xBB12x', 32, 0, ident, group, n, grade, flags)
        first = entry(45, 0, 2, 1, 1)
        blob = (first + entry(23, 0, 4, 1, 2) + entry(12, 0, 3, 0) + struct.pack('<II', 8, 1)
                + entry(70, 1, 0, 1) + entry(48, 0, 5, 1, 6) + entry(51, 0, 6, 1))
        api = SimpleNamespace(read=lambda: topology(blob), allowed=lambda: (0, 63))
        calls = []
        api.apply = calls.append
        with self.assertRaisesRegex(RuntimeError, 'guest error'):
            with placement(True, True, lambda: api) as (report, classes):
                self.assertEqual(report, dict(requested=True, status='selected', selected=2))
                self.assertEqual(classes, {2: 1, 3: 0, 4: 1, 5: 1, 6: 1, 256: 1})
                self.assertEqual(calls, [(45, 48)])
                raise RuntimeError('guest error')
        self.assertEqual(calls, [(45, 48), ()])
        for data in (first[:-1], first*2, b'', b'1234', bytes(32), entry(1, 0, 64, 0)):
            with self.assertRaises(ValueError):
                topology(data)

    def test_cpu_preference_preserves_inherited_limits(self):
        items = {(0, 0): (8, 1, True), (0, 1): (9, 0, True)}
        api = SimpleNamespace(read=lambda: items, allowed=lambda: None, apply=lambda _: self.fail())
        def unavailable():
            raise OSError('unavailable')
        with placement(False, False, unavailable) as info:
            self.assertEqual(info, (None, None))
        for prefer, status, factory in [(False, 'observe', lambda: api), (True, 'inherited', lambda: api),
                                        (True, 'unavailable', unavailable)]:
            with placement(prefer, True, factory) as (policy, _):
                self.assertEqual(policy['status'], status)
                self.assertEqual(policy['selected'], 0)
        api.allowed = lambda: (0, 2)
        with placement(True, False, lambda: api) as (policy, _):
            self.assertEqual(policy['status'], 'restricted')
        del items[0, 0]
        with placement(True, False, lambda: api) as (policy, _):
            self.assertEqual(policy['status'], 'uniform')

    def test_shared_preference_uses_distinct_cores_when_pool_fits(self):
        # Irregular SMT numbering and duplicate CoreIndex values across groups.
        entries = [(500, 0, 1, 3, 2), (900, 0, 2, 4, 2), (10, 0, 3, 3, 2),
                   (7, 0, 7, 4, 2), (55, 0, 8, 8, 0), (98, 1, 0, 3, 2), (75, 0, 6, 7, 2)]
        blob = b''.join(struct.pack('<IIIHBB2xBB12x', 32, 0, *e, 0) for e in entries)
        cores, calls = {}, []
        items = topology(blob, cores)
        self.assertEqual(cores[500], cores[10])
        self.assertNotEqual(cores[500], cores[98])
        api = SimpleNamespace(read=lambda: items, cores=cores, apply=calls.append,
                              allowed=lambda: (0, 0x1ff))
        self.assertFalse(worker_sets())
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            with placement(True, False, lambda: api, workers=2) as (policy, _):
                self.assertEqual(calls, [(500, 900, 75)])
                self.assertEqual(policy['selected'], 3)
                self.assertEqual(worker_sets(), ((0, 1, 500), (0, 2, 900), (0, 6, 75)))
                with placement(False, False, lambda: self.fail()):
                    self.assertFalse(worker_sets())
                self.assertEqual(len(worker_sets()), 3)
                raise RuntimeError('interrupted')
        self.assertFalse(worker_sets())
        self.assertEqual(calls[-1], ())
        for n in (1, 3, 4):
            with placement(True, False, lambda: api, workers=n) as (policy, _):
                self.assertEqual(policy['selected'], 5)
                self.assertFalse(worker_sets())
        api.allowed = lambda: None
        with placement(True, False, lambda: api, workers=2):
            self.assertFalse(worker_sets())
        api.allowed = lambda: (0, 0x1ff)
        api.apply = lambda ids: (_ for _ in ()).throw(OSError('cannot set'))
        with placement(True, False, lambda: api, workers=2) as (policy, _):
            self.assertFalse(worker_sets())
            self.assertEqual(policy['status'], 'unavailable')

    def test_worker_selection_respects_its_own_group_and_mask(self):
        applied = []
        plan = ((0, 1, 20), (0, 6, 60), (1, 1, 99))
        api = SimpleNamespace(allowed=lambda h: (0, 2),
                              apply=lambda ids, h: applied.append((ids, h)))
        self.assertFalse(place_worker((), 9, lambda: self.fail()))
        self.assertTrue(place_worker(plan, 9, lambda: api))
        self.assertEqual(applied, [((20,), 9)])
        for limits in (None, (0, 0x80), (2, 0xff)):
            api.allowed = lambda h: limits
            self.assertFalse(place_worker(plan, 10, lambda: api))
        self.assertEqual(len(applied), 1)
        api.allowed = lambda h: (1, 2)
        self.assertTrue(place_worker(plan, api_factory=lambda: api))
        self.assertEqual(applied[-1], ((99,), None))
        def denied(ids, handle):
            raise OSError('no selection')
        api.apply = denied
        self.assertFalse(place_worker(plan, 9, lambda: api))

    def test_thread_qos_restores_only_its_own_preference(self):
        def unavailable():
            raise OSError('no power information')
        with high_qos(False, lambda: self.fail()) as state:
            self.assertIsNone(state)
        with high_qos(True, unavailable) as state:
            self.assertEqual(state, 'unavailable')
        for thread, process in [((1, 1), (0, 0)), ((0, 0), (1, 1)), ((1, 0), (0, 0))]:
            api = SimpleNamespace(read=lambda process=False, p=process: p if process else thread,
                                  apply=lambda _: self.fail())
            with high_qos(True, lambda: api) as state:
                self.assertEqual(state, 'inherited')
        calls = [(2, 2)]
        api = SimpleNamespace(read=lambda process=False: (0, 0) if process else calls[-1], apply=calls.append)
        with self.assertRaisesRegex(RuntimeError, 'guest error'):
            with high_qos(True, lambda: api) as state:
                self.assertEqual(state, 'selected')
                with high_qos(True, lambda: api) as nested:
                    self.assertEqual(nested, 'inherited')
                raise RuntimeError('guest error')
        self.assertEqual(calls, [(2, 2), (3, 2), (2, 2)])
        for s in ('selected', 'inherited', 'unavailable', 'unconfirmed'):
            check_placement(dict(processes=[], highQoS=s))
        with self.assertRaises(ValueError):
            check_placement(dict(processes=[], highQoS='invalid'))

    def test_qos_query_failure_after_set(self):
        calls = []
        def read(process=False):
            if calls:
                raise OSError('readback unavailable')
            return 0, 0
        with high_qos(True, lambda: SimpleNamespace(read=read, apply=calls.append)) as state:
            self.assertEqual(state, 'unconfirmed')
        self.assertEqual(calls, [(1, 0), (0, 0)])

    def test_cpu_placement_report_validation(self):
        good = dict(requested=True, status='selected', selected=2)
        check_placement(dict(processes=[{}], cpuPlacement=good))
        for error in [dict(selected=True), dict(selected=0), dict(selected=65),
                      dict(status='observe'), dict(requested=False), dict(extra=1)]:
            with self.assertRaises(ValueError):
                check_placement(dict(processes=[{}], cpuPlacement=dict(good, **error)))


class MetalViewLoopTests(unittest.TestCase):
    def test_window_selection(self):
        from mtk_frames import FrameLoop
        def inherits(kind, base):
            return kind == base or (kind, base) in (('Window', 'NSWindow'), ('Panel', 'MTKView'))
        vm = SimpleNamespace(objects={1: ('NSWindow', dict(contentView=2, visible=False), 1),
                                      2: ('MTKView', {}, 1), 3: ('Panel', {}, 1),
                                      4: ('Window', dict(contentView=3, visible=True), 1)},
                             objc=SimpleNamespace(inherits=inherits))
        loop = FrameLoop(vm)
        loop._select()
        self.assertEqual((loop.window, loop.view), (4, 3))
        vm.objects[1][1]['visible'] = True
        with self.assertRaisesRegex(ValueError, 'one visible'):
            loop._select()
        vm.objects.clear()
        with self.assertRaisesRegex(ValueError, 'one visible'):
            loop._select()

    def test_mtk_worker_budget_rotates_queues_and_drains_main(self):
        from blocks_abi import Blocks
        from collections import deque
        from mtk_frames import FrameLoop
        vm = SimpleNamespace(deadline=None, exit_status=None, foundation=SimpleNamespace(main_queue=1))
        work = vm.callbacks = Blocks.__new__(Blocks)
        work.vm = vm
        work.pending = []
        work.ready = {1: deque([10]), 2: deque([20, 21]), 3: deque([30])}
        work.workers = deque([2, 3])
        calls = []

        def execute(queue, block):
            calls.append((queue, block))
            if queue != 1:
                work.ready[1].append(block+100)
            if block == 30:
                self.assertFalse(work.ready[3])
                work.ready[3].append(31)
                work.workers.append(3)
        work._execute = execute
        loop = FrameLoop(vm)
        loop._advance(0)
        self.assertEqual(calls, [(1, 10)])
        loop._advance(2)
        self.assertEqual(calls[1:], [(2, 20), (1, 120), (3, 30), (1, 130)])
        loop._advance(64)
        self.assertEqual(calls[5:], [(2, 21), (1, 121), (3, 31), (1, 131)])
        self.assertEqual((loop.callbacks, loop.worker_callbacks), (5, 4))
        self.assertEqual(list(work.workers), [])

    def test_mtk_worker_budget_is_bounded_and_checks_guest_exit(self):
        from mtk_frames import FrameLoop
        queue = SimpleNamespace(pending=[], drain_one=lambda main_only: False, drain_worker=lambda: True)
        vm = SimpleNamespace(deadline=None, exit_status=None, callbacks=queue)
        loop = FrameLoop(vm)
        loop._advance(3)
        self.assertEqual(loop.worker_callbacks, 3)
        def worker():
            vm.exit_status = 0
            return True
        queue.drain_worker = worker
        with self.assertRaisesRegex(ValueError, 'exited in a worker'):
            loop._advance(3)
        self.assertEqual(loop.worker_callbacks, 4)
        vm.exit_status = None
        budget = [120]
        def drain(main_only):
            if not budget[0]:
                return False
            budget[0] -= 1
            return True
        def more():
            budget[0] = 10
            return True
        queue.drain_one, queue.drain_worker = drain, more
        with self.assertRaisesRegex(ValueError, 'did not settle'):
            loop._advance(2)
        self.assertEqual(loop.callbacks, 128)

    def test_bounded_main_queue(self):
        from mtk_frames import FrameLoop
        vm = SimpleNamespace(callbacks=SimpleNamespace(pending=[], drain_one=lambda main_only: main_only),
                             deadline=None, exit_status=None)
        loop = FrameLoop(vm)
        with self.assertRaisesRegex(ValueError, 'did not settle'):
            loop._flush_main()
        self.assertEqual(loop.callbacks, 128)
        vm.deadline = 0
        with self.assertRaisesRegex(ValueError, 'timeout'):
            loop._flush_main()

    def test_waiting_for_a_delayed_block_does_not_consume_queue_budget(self):
        from mtk_frames import FrameLoop
        from unittest.mock import patch
        queue = SimpleNamespace(pending=[(0, 1)], polls=0)

        def drain_one(main_only):
            self.assertTrue(main_only)
            queue.polls += 1
            if queue.polls == 135:
                queue.pending.pop()
                return True
            return False

        queue.drain_one = drain_one
        loop = FrameLoop(SimpleNamespace(deadline=None, callbacks=queue, exit_status=None))
        with patch('mtk_frames.time.sleep'):
            loop._flush_main(launch=True)
        self.assertEqual(loop.callbacks, 1)
        self.assertFalse(queue.pending)

    def test_window_input_scales_pixels_to_points_and_targets_first_responder(self):
        from mtk_frames import FrameLoop
        state = dict(frame=(100, 50, 320, 180), firstResponder=3)
        vm = SimpleNamespace(objects={1: ('NSWindow', state, 1), 2: (), 3: ()},
                             objc=SimpleNamespace(resolve=lambda receiver, op: True),
                             service=lambda *args: 0, obj=lambda name, state, auto: state)
        loop = FrameLoop(vm)
        loop.window, loop.view, loop.size = 1, 2, (640, 360)
        calls = []
        loop._send = lambda op, event, receiver: calls.append((receiver, op, event))
        loop._input('mouseMoved:', 40, 60)
        loop._input('rightMouseDown:', 44, 58)
        loop._input('flagsChanged:', 1 << 17, 0)
        loop._input('keyDown:', 0, dict(characters='A'))
        self.assertEqual([x[0] for x in calls], [2, 2, 3, 3])
        self.assertEqual(calls[0][-1]['locationInWindow'], (20, 150))
        self.assertEqual(state['mouse'], (22, 151))
        self.assertEqual((calls[1][-1]['deltaX'], calls[1][-1]['deltaY']), (2, -1))
        self.assertEqual(calls[1][-1]['buttonNumber'], 1)
        self.assertEqual(calls[3][-1]['modifierFlags'], 1 << 17)
        self.assertEqual(calls[3][-1]['locationInWindow'], state['mouse'])
        self.assertEqual(calls[3][-1]['characters'], 'A')
        self.assertEqual(loop.delivered, 4)


class GuestEnvironmentTests(unittest.TestCase):
    def test_guest_variables_are_explicit_and_bounded(self):
        from runner import guest_environment
        self.assertEqual(guest_environment([]), {})
        self.assertEqual(guest_environment(['A=1=2', '_B=']), dict(A='1=2', _B=''))
        for entries in (['X'], ['X=a', 'X=b'], ['HOME=/tmp'], ['9x=0'], ['A=\0'],
                        ['BAD-NAME=0'], ['A='+'x'*4097], ['A=0']*65):
            with self.assertRaises(ValueError):
                guest_environment(entries)


class FrameCaptureTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Win32 coordinate mapping')
    def test_vulkan_letterbox_uses_half_up_rounding_and_clamped_drags(self):
        from window import Window
        win = Window(None, vulkan=True)
        self.assertIsNone(win._drawable_point(960, 540, 1))
        win.drawable_size = (640, 480)
        self.assertEqual(win._viewport(960, 540), (120, 0, 720, 540))
        self.assertEqual(win._drawable_point(960, 540, 480 | (270 << 16)), (320, 240))
        self.assertIsNone(win._drawable_point(960, 540, 119))
        self.assertIsNone(win._drawable_point(960, 540, 840))
        self.assertEqual(win._drawable_point(960, 540, 840 | (546 << 16), True), (639, 479))
        self.assertEqual(win._drawable_point(960, 540, -1, True), (0, 0))
        win.drawable_size = (8, 5)
        self.assertEqual(win._viewport(4, 4), (0, 0, 4, 3))

    def test_app_driven_swapchain_reads_only_requested_frames(self):
        from drawable_preview import DrawablePreview
        from guest_errors import PreviewClosed
        from collections import deque
        vm = SimpleNamespace(handle=lambda p, k: 42)
        counter = iter([1, 2, 3, 4, 5, 7])
        def present(device, texture):
            self.assertEqual((device, texture), (42, 15))
            return dict(frame=next(counter), generation=2, mode='fifo', width=800, height=450)
        row = {}
        preview = DrawablePreview(vm, row, [2, 5], keyboard=False)
        win = preview.window = SimpleNamespace(poll=lambda: None, closed=False, present_gpu=present,
                                               events=deque([('keyDown:', 36, 0)]))
        def draw():
            desc = {'device': 1, 'pixelFormat': 115, 'width': 640, 'height': 480}
            return preview.present_gpu(vm, desc, 15)[1]
        self.assertIsNone(preview.take_event(1))
        self.assertEqual([draw() for _ in range(5)], [False, True, False, False, True])
        self.assertEqual(row['swapchain']['readbacks'], 2)
        self.assertEqual(row['swapchain']['linearToSRGB'], 5)
        self.assertEqual((row['swapchain']['drawableWidth'], row['swapchain']['drawableHeight']), (640, 480))
        self.assertEqual((row['swapchain']['width'], row['swapchain']['height']), (800, 450))
        self.assertEqual(win.drawable_size, (640, 480))
        self.assertFalse(win.events)
        with self.assertRaisesRegex(ValueError, 'sequence'):
            draw()
        win.closed = True
        with self.assertRaises(PreviewClosed):
            draw()

    def test_selected_presentations_are_private_and_hashed_before_png_conversion(self):
        from runner import frame_capture
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'frames'
            output = {}
            callback = frame_capture(folder, [2, 4], output)
            pixels = b'\x00\x01\xff\xff'
            for n in (1, 2, 2, 3):
                callback(dict(presented=n, width=1, height=1), pixels)
            self.assertEqual(output['capturedFrames'], [
                dict(present=2, width=1, height=1, sha256=hashlib.sha256(pixels).hexdigest())])
            self.assertEqual(len(list(folder.glob('*.png'))), 1)
            with Image.open(folder/'frame-000002.png') as image:
                self.assertEqual(image.getpixel((0, 0)), (255, 1, 0, 255))
            with self.assertRaises(ValueError):
                callback(dict(presented=4, width=2, height=1), pixels)
            with self.assertRaises(ValueError):
                frame_capture(folder, [1], {})

    def test_shared_capture_owns_pixels_and_joins_before_publication(self):
        from runner import CaptureWriter, frame_capture
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            folder, info = Path(tmp)/'frames', {}
            writer = CaptureWriter()
            try:
                save = frame_capture(folder, [2, 3, 4], info, started=10., writer=writer)
                pixels = bytearray(4)
                for n in (2, 3):
                    pixels[0] = n
                    with patch('runner.time.monotonic', return_value=10.+n):
                        save(dict(presented=n, width=1, height=1), pixels)
                    self.assertEqual(len(info['capturedFrames']), n-2)
                pixels[0] = 0
                writer.finish()
                writer.finish()
                self.assertEqual([r['elapsedSeconds'] for r in info['capturedFrames']], [2., 3.])
                self.assertEqual([r['sha256'] for r in info['capturedFrames']],
                                 [hashlib.sha256(bytes([n, 0, 0, 0])).hexdigest() for n in (2, 3)])
                (folder/'frame-000004.png').touch()
                save(dict(presented=4, width=1, height=1), pixels)
                with self.assertRaises(FileExistsError):
                    writer.finish()
                self.assertEqual(len(info['capturedFrames']), 2)
            finally:
                writer.close()

    def test_capture_tail_keeps_only_final_completed_pixels_and_original_times(self):
        from runner import tail_capture
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            folder, info = Path(tmp)/'frames', {}
            remember, finish = tail_capture(folder, 2, info, started=10.)
            pixel = bytearray(4)
            meta = dict(width=1, height=1)
            with patch('runner.time.monotonic', side_effect=(11., 12., 13.)):
                for n in (1, 2, 3):
                    pixel[0] = n
                    meta['presented'] = n
                    remember(meta, pixel)
            pixel[0] = 0
            self.assertFalse(folder.exists())
            finish()
            self.assertEqual([r['present'] for r in info['capturedFrames']], [2, 3])
            self.assertEqual([r['elapsedSeconds'] for r in info['capturedFrames']], [2., 3.])
            self.assertEqual([r['sha256'] for r in info['capturedFrames']],
                             [hashlib.sha256(bytes([i, 0, 0, 0])).hexdigest() for i in (2, 3)])
            self.assertFalse((folder/'frame-000001.png').exists())
            with self.assertRaises(ValueError):
                tail_capture(folder, 33, {})
            with self.assertRaises(ValueError):
                remember(meta, None)

    def test_frame_timestamps_are_relative_and_sample_before_save(self):
        from runner import frame_capture
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            info = {}
            emit = frame_capture(Path(tmp)/'frames', [2, 5], info, started=123.)
            with patch('runner.time.monotonic', side_effect=(123.25, 125.75)):
                for i in (1, 2, 3, 5):
                    emit(dict(presented=i, width=1, height=1), bytes(4))
            self.assertEqual([r['elapsedSeconds'] for r in info['capturedFrames']], [.25, 2.75])


class ShaderCacheTests(unittest.TestCase):
    def test_local_cache_is_scoped_bounded_and_rejects_corruption(self):
        from shader_cache import ShaderCache, valid
        with tempfile.TemporaryDirectory() as tmp:
            cache = ShaderCache(tmp, b'one')
            name = ('/Users/guest/Library/Application Support/Test/shader_cache/'
                    'DemoShaderRD/'+'a'*64+'/'+'b'*40+'.metal.cache')
            self.assertTrue(valid(name))
            self.assertFalse(valid(name.replace('Test/', '../')))
            self.assertFalse(valid(name.replace('Test/', 'Test\\other/')))
            self.assertFalse(valid(name.replace('metal.cache', 'vulkan.cache')))
            cache.save(SimpleNamespace(files={name: b'shader', '/tmp/ignore': b'private'}))
            self.assertNotIn(b'private', cache.path.read_bytes())
            system = SimpleNamespace(files={}, readonly={}, dirs=set())
            ShaderCache(tmp, b'two').load(system)
            self.assertFalse(system.files)
            cache.load(system)
            self.assertEqual(system.files, {name: b'shader'})
            self.assertIn(name.rsplit('/', 1)[0], system.dirs)
            system.files.clear()
            cache.path.write_bytes(cache.path.read_bytes()[:-1])
            cache.load(system)
            self.assertTrue(cache.stats['invalid'])
            self.assertEqual(system.files, {})


class SelectorTests(unittest.TestCase):
    def setUp(self):
        vm = self.vm = Guest(False)
        vm.classes, vm.selectors = {}, {}
        vm.uc.mem_map(0x30000, 65536, 3)
        vm.top = 0x30000

        def alloc(n):
            base = vm.top
            vm.top += (n + 15) & ~15
            return base

        vm.alloc = alloc
        del vm.bytes
        vm.uc.mem_write(LEFT, b'run\0limit\0')
        vm.uc.mem_write(RIGHT, b'change\0')
        vm.uc.mem_write(RIGHT + 64, struct.pack('<3Q', LEFT, LEFT + 4, RIGHT))
        vm.uc.mem_protect(LEFT, 4096, 1)
        vm.image = SimpleNamespace(
            sections={('__DATA', '__objc_selrefs'): (RIGHT + 64, 24)},
            segments=[SimpleNamespace(name='__TEXT', address=LEFT, filesz=9, prot=5),
                      SimpleNamespace(name='__DATA', address=RIGHT, filesz=4096, prot=3)])
        vm.objc = ObjCRegistry(vm)

    def test_length_delimited_shader_string_and_dialog_cancellation(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds = {}
        vm.pools, vm.trace = [], []
        vm.kit = kit = AppKit(vm)
        vm.uc.mem_write(RIGHT, b'abc\0defX')
        ptr = kit.alloc(vm.objc.cls('NSString'))
        self.assertEqual(kit.message(ptr, 'initWithBytes:length:encoding:', RIGHT, 7, 4), ptr)
        self.assertEqual(kit.string(ptr), 'abc\0def')
        label = kit.message(vm.objc.cls('NSTextField'), 'labelWithString:', ptr)
        alert = kit.alloc(vm.objc.cls('NSAlert'))
        kit.message(alert, 'setAccessoryView:', label)
        self.assertEqual(kit.message(alert, 'runModal'), 2**64 - 1001)
        self.assertNotIn('abc', str(vm.trace))

    def test_utf32_constants_and_key_enumeration(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds = {}
        vm.pools, vm.trace = [], []
        vm.kit = kit = AppKit(vm)
        text = 'a\U0001f680'
        vm.uc.mem_write(RIGHT, text.encode('utf-32le'))
        ptr = kit.alloc(vm.objc.cls('NSString'))
        self.assertEqual(kit.message(ptr, 'initWithBytes:length:encoding:', RIGHT, 8, 0x9c000100), ptr)
        self.assertEqual(kit.string(ptr), text)
        self.assertEqual(kit.message(ptr, 'length'), 3)
        dictionary = kit._new('NSDictionary', {text: ptr, 'second': ptr})
        keys = kit.message(dictionary, 'keyEnumerator')
        for expected in [text, 'second']:
            key = kit.message(keys, 'nextObject')
            self.assertEqual(kit.string(key), expected)
            self.assertEqual(kit.message(dictionary, 'objectForKey:', key), ptr)
        self.assertEqual(kit.message(keys, 'nextObject'), 0)
        self.assertEqual(kit.message(keys, 'nextObject'), 0)

    def test_appkit_mutable_collections_share_ownership_with_cf_and_menus_detach_once(self):
        import corefoundation as cf
        from appkit import AppKit
        vm = self.vm
        vm.image.binds = {}
        vm.abi = vm.pipeline = None
        vm.pools, vm.trace, vm.metal_labels = [], [], {}
        vm.native_resource_type = type(None)
        vm.kit = kit = AppKit(vm)
        key = kit.nsstring('key')
        value = kit.nsstring('value')
        d = kit.message(vm.objc.cls('NSMutableDictionary'), 'dictionary')
        a = kit.message(vm.objc.cls('NSMutableArray'), 'arrayWithCapacity:', 3)
        cf.call(vm.extension, 'CFDictionarySetValue', d, key, value, 0, 0, 0, 0, 0)
        self.assertEqual(kit.message(d, 'objectForKey:', key), value)
        kit.message(d, 'setObject:forKeyedSubscript:', value, key)
        self.assertNotIn(d, vm.extension.owned_dicts)
        self.assertEqual(vm.objects[value][2], 2)
        kit.message(a, 'addObject:', value)
        kit.message(a, 'addObject:', value)
        self.assertEqual(vm.handle(a, 'NSArray'), [value, value])
        self.assertEqual(vm.objects[value][2], 4)
        kit.message(a, 'removeObject:', value)
        self.assertEqual(kit.message(a, 'count'), 0)
        copy = kit.message(d, 'copy')
        vm.ref(d, -1)
        self.assertEqual(kit.message(copy, 'objectForKey:', key), value)
        vm.ref(copy, -1)
        vm.ref(a, -1)
        self.assertEqual(vm.objects[value][2], 1)
        menu, item, child = (kit._new(kind) for kind in ('NSMenu', 'NSMenuItem', 'NSMenu'))
        kit.message(menu, 'addItem:', item)
        kit.message(menu, 'setSubmenu:forItem:', child, item)
        kit.message(menu, 'removeItemAtIndex:', 0)
        self.assertNotIn(item, kit._owners)
        kit.message(menu, 'addItem:', item)
        vm.ref(item, -1)
        vm.ref(menu, -1)
        self.assertNotIn(item, kit._owners)
        self.assertNotIn(item, vm.objects)
        self.assertEqual(vm.objects[child][2], 1)

    def test_number_conversions_and_type_identifiers(self):
        import corefoundation as cf
        vm = self.vm
        vm.pools = []
        def call(op, a=0, b=0, c=0):
            return cf.call(vm.extension, op, a, b, c, 0, 0, 0, 0, 0)
        vm.uc.mem_write(RIGHT, struct.pack('<d', 1024.5))
        value = call('CFNumberCreate', 0, 6, RIGHT)
        self.assertEqual(call('CFGetTypeID', value), call('CFNumberGetTypeID'))
        self.assertEqual(call('CFNumberGetValue', value, 3, RIGHT), 0)
        self.assertEqual(struct.unpack('<i', vm.uc.mem_read(RIGHT, 4)), (1024,))
        self.assertEqual(call('CFNumberGetValue', value, 16, RIGHT), 1)
        self.assertEqual(struct.unpack('<d', vm.uc.mem_read(RIGHT, 8)), (1024.5,))

    def test_opaque_layout_resolves_forward_superclasses(self):
        vm = self.vm
        registry = vm.objc
        for index, parent in enumerate((RIGHT + 512, registry.cls('_TtCs12_SwiftObject'))):
            cls = RIGHT + 128 + 384*index
            meta, name = cls + 48, cls + 240
            vm.uc.mem_write(name, (b'Leaf\0', b'Base\0')[index])
            for address, kind, size in ((cls, 0, 0), (meta, 1, 40)):
                ro = cls + 96 + kind*72
                registry._pack(address, '5Q', meta, parent, 0, 0, ro)
                registry._pack(ro, '4I7Q', kind, size, size, 0, 0, name, 0, 0, 0, 0, 0)
            registry._pack(RIGHT + 896 + index*8, 'Q', cls)
        vm.image.sections['__DATA', '__objc_classlist'] = (RIGHT + 896, 16)
        registry.register()
        for name in ('Leaf', 'Base'):
            self.assertEqual(registry.records[registry.cls(name)].instance_size, 16)
        self.assertTrue(registry.inherits('Leaf', 'Base'))

    def test_categories_link_instance_and_class_methods_after_registration(self):
        vm, r = self.vm, self.vm.objc
        cls = r.cls('NSThread')
        obj = vm.obj('NSThread', {})
        self.assertFalse(r.resolve(obj, 'run'))
        r._pack(RIGHT + 128, '3Q', RIGHT+160, RIGHT+216, RIGHT+272)
        vm.image.sections['__DATA_CONST', '__objc_catlist'] = (RIGHT + 128, 24)
        r._pack(RIGHT + 160, '5Q', LEFT, cls, RIGHT+384, RIGHT+416, RIGHT+512)
        r._pack(RIGHT + 216, '5Q', LEFT, cls, RIGHT+448, 0, RIGHT+512)
        r._pack(RIGHT + 272, '5Q', LEFT, 0, 0, 0, 0)  # absent weak import
        r._pack(RIGHT + 384, 'II3Q', 24, 1, LEFT, LEFT, LEFT)
        r._pack(RIGHT + 416, 'II3Q', 24, 1, LEFT+4, LEFT, LEFT+4)
        base = RIGHT + 456
        r._pack(RIGHT + 448, 'II3i', 0x8000000c, 1, RIGHT+64-base, LEFT-(base+4), LEFT+8-(base+8))
        r._pack(RIGHT + 512, '2Q', 1, RIGHT + 600)
        r.protocols[RIGHT+600] = 'Example'
        r._pack(RIGHT + 616, 'Q', 0)
        r.register()
        self.assertEqual(r.resolve(cls, 'limit'), LEFT+4)
        self.assertEqual(r.resolve(obj, 'run'), LEFT+8)
        self.assertEqual(r.resolve(cls, 'run'), 0)
        self.assertEqual(r.resolve(obj, 'limit'), 0)
        self.assertEqual(r.lookup(r.cls('NSObject'), 'run'), 0)
        self.assertTrue(r.conforms(cls, 'Example'))
        self.assertEqual(r.records[cls].protocols, (RIGHT+600,))
        self.assertIs(r.register(), r)

    def test_category_rejects_unknown_class_metaclass_and_invalid_code(self):
        r = self.vm.objc
        cls = r.cls('NSThread')
        for target in (RIGHT, r.records[cls].isa):
            r._pack(RIGHT+128, '5Q', LEFT, target, 0, 0, 0)
            with self.assertRaisesRegex(ValueError, 'invalid category target'):
                r._attach_category(RIGHT+128)
        r._pack(RIGHT+128, '5Q', LEFT, cls, RIGHT+256, RIGHT+288, 0)
        r._pack(RIGHT+256, 'II3Q', 24, 1, LEFT, LEFT, LEFT)
        r._pack(RIGHT+288, 'II3Q', 24, 1, LEFT, LEFT, RIGHT)
        with self.assertRaisesRegex(ValueError, 'invalid method IMP'):
            r._attach_category(RIGHT+128)
        self.assertFalse(r.resolve(self.vm.obj('NSThread', {}), 'run'))

    def test_zero_size_is_only_for_ivar_free_subclasses(self):
        r = self.vm.objc
        parent = r.cls('NSObject')
        cls, ro = RIGHT + 128, RIGHT + 256
        for sup, flags, ivars in ((0, 0, 0), (parent, 1, 0), (parent, 0, RIGHT), (parent, 2, 0)):
            r._pack(cls, '5Q', 0, sup, 0, 0, ro)
            r._pack(ro, '4I7Q', flags, 0, 0, 0, 0, RIGHT, 0, 0, ivars, 0, 0)
            with self.assertRaisesRegex(ValueError, 'invalid instance layout'):
                r._read_class(cls, bool(flags & 1))

    def test_only_complete_immutable_selector_strings_are_cached(self):
        vm = self.vm
        registry = vm.objc.register()
        self.assertEqual(registry._selector_names, {LEFT: 'run'})
        self.assertEqual(registry.selector_name(LEFT + 4), 'limit')
        self.assertEqual(registry.selector_name(RIGHT), 'change')
        vm.uc.mem_write(RIGHT, b'after\0')
        self.assertEqual(registry.selector_name(RIGHT), 'after')
        self.assertEqual(registry.selector_name(registry.sel('dynamic')), 'dynamic')

    def test_method_cache_separates_superclass_and_reads_live_isa(self):
        vm = self.vm
        registry = vm.objc
        base, child = registry.cls('NSResponder'), registry.cls('NSView')
        for cls, imp in [(base, 4), (child, 8)]:
            registry.records[cls].methods['run'] = Method('run', LEFT, 'v@:', imp, False)
        registry.register()
        vm.uc.mem_write(RIGHT + 32, struct.pack('<Q', child))
        for _ in range(2):
            self.assertEqual(registry.resolve(RIGHT + 32, LEFT), 8)
            self.assertEqual(registry.resolve(RIGHT + 32, LEFT, child), 4)
            self.assertEqual(registry.resolve(child, LEFT), 0)
        vm.uc.mem_write(RIGHT + 32, struct.pack('<Q', base))
        self.assertEqual(registry.resolve(RIGHT + 32, LEFT), 4)

    def test_optimized_selector_query_restores_guest_signature(self):
        vm = self.vm
        op = 'respondsToSelector:'
        sel = vm.objc.sel(op)
        cls = vm.objc.cls('NSView')
        vm.objc.records[cls].methods[op] = Method(op, sel, 'B@::', LEFT + 16, False)
        vm.objc.register()
        vm.objects[RIGHT] = ['NSView', {}, 1]
        result = vm.extension.call('objc_opt_respondsToSelector', RIGHT, LEFT, 0, 0, 0, 0, 0, 0)
        self.assertIsNone(result)
        self.assertEqual(tuple(vm.uc.reg_read_batch([PC, X0, X0 + 1, X0 + 2])),
                         (LEFT + 16, RIGHT, sel, LEFT))

    def test_texture_factories_copy_and_getters(self):
        from metal_abi import TEX_2D, TEX_CUBE, TEXTURE_DEFAULTS, TEXTURE_SETTERS
        vm = self.vm
        vm.objc.register()
        api = MetalABI.__new__(MetalABI)
        api.vm = vm
        vm.autorelease = lambda p: p
        cls = vm.objc.cls('MTLTextureDescriptor')
        for name in ('new', 'alloc', 'allocWithZone:', TEX_2D, TEX_CUBE):
            self.assertTrue(vm.objc.responds(cls, name))
        self.assertFalse(vm.objc.responds(cls, 'setUsage:'))
        fresh = api.send(cls, 'new', ())
        blank = api.send(cls, 'alloc', ())
        self.assertEqual(api.send(blank, 'init', ()), blank)
        for key, default in TEXTURE_DEFAULTS.items():
            self.assertTrue(vm.objc.responds(fresh, key))
            self.assertEqual(api.send(fresh, key, ()), default)
            self.assertEqual(api.send(blank, key, ()), default)
        for key in TEXTURE_SETTERS:
            self.assertTrue(vm.objc.responds(fresh, key))
        for args in ((70, 0, 1), (70, 8193, 0)):
            with self.assertRaisesRegex(ValueError, 'invalid texture size'):
                api.send(cls, TEX_CUBE, args)
        cube = api.send(cls, TEX_CUBE, (70, 13, 1))
        self.assertEqual([api.send(cube, k, ()) for k in ('width', 'height', 'textureType', 'mipmapLevelCount')],
                         [13, 13, 5, 4])
        api.send(cube, 'setResourceOptions:', (17,))
        for op in ('copy', 'copyWithZone:'):
            duplicate = api.send(cube, op, (0,))
            self.assertNotEqual(cube, duplicate)
            self.assertEqual(api.send(duplicate, 'resourceOptions', ()), 17)
            self.assertEqual(vm.objects[duplicate][1]['_storageSource'], 2)
            api.send(duplicate, 'setStorageMode:', (0,))
            self.assertEqual(api.send(cube, 'resourceOptions', ()), 17)
            self.assertEqual(api.send(duplicate, 'resourceOptions', ()), 1)
            self.assertEqual(vm.objects[cube][1]['_storageSource'], 2)
        plane = api.send(cls, TEX_2D, (80, 8, 3, 0))
        self.assertEqual([api.send(plane, k, ()) for k in ('arrayLength', 'textureType', 'mipmapLevelCount')],
                         [1, 2, 1])

    def test_reflection_rows_selectors_and_argument_ownership(self):
        import ctypes
        from reflection import Row, Binding, _rows, _binding_arrays
        self.assertEqual((ctypes.sizeof(Row), ctypes.sizeof(Binding)), (272, 304))
        vm = self.vm
        vm.objc.register()
        vm.abi = vm.pipeline = None
        vm.pools, vm.metal_labels = [(0, [])], {}
        original = set(vm.objects)
        rows = (Binding * 3)()
        rows[0].index, rows[0].flags, rows[0].dataSize = 1, 1, 16
        rows[1].index, rows[1].flags, rows[1].dataSize = 7, 3, 8
        rows[2].index, rows[2].flags, rows[2].type, rows[2].textureType = 4, 3, 2, 2
        rows[2].arrayLength, rows[2].depthTexture = 5, 1
        data = _rows(rows, 3)
        result = _binding_arrays(vm, 'MTLRenderPipelineReflection',
                                 (('vertex', data[:2]), ('fragment', data[2:])))
        info = vm.handle(result, 'MTLRenderPipelineReflection')
        pos, shift = vm.handle(info['vertexBindings'], 'NSArray')
        tex, = vm.handle(info['fragmentBindings'], 'NSArray')
        self.assertEqual(vm.handle(info['vertexArguments'], 'NSArray'), [shift])
        self.assertEqual(info['fragmentBindings'], info['fragmentArguments'])
        self.assertFalse(vm.objc.responds(pos, 'flags'))
        self.assertTrue(vm.objc.responds(shift, 'bufferDataSize'))
        self.assertFalse(vm.objc.responds(shift, 'textureType'))
        self.assertTrue(vm.objc.responds(tex, 'textureType'))
        self.assertFalse(vm.objc.responds(tex, 'bufferAlignment'))
        self.assertEqual(vm.handle(tex, 'MTLBinding')['arrayLength'], 5)
        self.assertEqual(vm.handle(tex, 'MTLBinding')['isDepthTexture'], 1)
        vm.ref(info['vertexArguments'], 1)
        vm.ref(result, -1)
        self.assertIn(shift, vm.objects)
        self.assertNotIn(pos, vm.objects)
        self.assertNotIn(tex, vm.objects)
        vm.ref(info['vertexArguments'], -1)
        self.assertEqual(set(vm.objects), original)
        self.assertFalse(vm.objc.owned_arrays)

    def test_reflection_error_releases_pipeline_and_clears_outputs(self):
        from unittest.mock import patch
        vm = self.vm
        vm.objc.register()
        vm.metal_labels, vm.swift, vm.trace, vm.pools = {}, {}, [], [(0, [])]
        vm.abi = SimpleNamespace(immortal=(), put=lambda addr, fmt, value:
                                 vm.uc.mem_write(addr, struct.pack('<' + fmt, value)))
        destroyed = []
        vm.metal = SimpleNamespace(destroy=destroyed.append)
        api = vm.pipeline = PipelineABI(vm)
        device = vm.obj('MTLDevice', 11)
        state = vm.obj('MTLRenderPipelineState', {})
        api.pipelines[state] = 33
        render = 'newRenderPipelineStateWithDescriptor:options:reflection:error:'
        vm.uc.mem_write(RIGHT, bytes([0xff]) * 16)
        with patch.object(api, '_pipeline', return_value=state) as build, \
             patch('reflection.pipeline_info', side_effect=NotImplementedError('bad AIR')) as get:
            self.assertFalse(api.send(device, render, (0, 4, RIGHT, RIGHT+8)))
            build.assert_not_called()
            self.assertEqual(api.send(device, render, (0, 1, 0, 0)), state)
            get.assert_not_called()
            self.assertFalse(api.send(device, render, (0, 1, RIGHT, RIGHT+8)))
            get.assert_called_once_with(vm, state, None)
        info, error = struct.unpack('<QQ', vm.uc.mem_read(RIGHT, 16))
        self.assertEqual(info, 0)
        self.assertEqual(vm.handle(error, 'NSError')['reason'], 'bad AIR')
        self.assertEqual(destroyed, [33])
        self.assertNotIn(state, vm.objects)
        self.assertNotIn(state, api.pipelines)

    def test_selector_availability_depends_on_receiver_backend_and_options(self):
        vm = self.vm
        vm.metal = SimpleNamespace(lib=SimpleNamespace())
        vm.runtime_compilation = False
        vm.objc.register()
        vm.objects[RIGHT] = ['MTLLibrary', 8, 1]
        responds = lambda op: vm.objc.responds(RIGHT, op)
        self.assertEqual(vm.objc.responds(0, LEFT), 0)
        self.assertEqual(responds(0), 0)
        self.assertEqual(responds('functionNames'), 0)
        self.assertEqual(responds('newFunctionWithName:'), 1)
        vm.metal.lib.rm_library_names = lambda *_: self.fail('probe called the GPU')
        self.assertEqual(responds('functionNames'), 1)
        vm.objects[RIGHT][0] = 'MTLDevice'
        self.assertEqual(responds('functionNames'), 0)
        self.assertEqual(responds('supportsRaytracing'), 1)
        self.assertEqual(responds('newDynamicLibrary:error:'), 0)
        render = 'newRenderPipelineStateWithDescriptor:options:reflection:error:'
        self.assertEqual(responds(render), 0)
        vm.metal.lib.rm_reflect_render = lambda *_: self.fail('probe called the GPU')
        self.assertEqual(responds(render), 1)
        self.assertEqual(responds('newLibraryWithSource:options:error:'), 0)
        vm.runtime_compilation = True
        self.assertEqual(responds('newLibraryWithSource:options:error:'), 1)
        vm.objects[RIGHT][0] = 'MTLRenderCommandEncoder'
        self.assertEqual(responds('setVertexBuffers:offsets:withRange:'), 1)
        self.assertEqual(responds('setBuffers:offsets:withRange:'), 0)
        self.assertEqual(responds('drawMeshThreadgroups:threadsPerObjectThreadgroup:threadsPerMeshThreadgroup:'), 0)
        vm.objects[RIGHT][0] = 'MTLComputePipelineDescriptor'
        self.assertEqual(responds('setComputeFunction:'), 1)
        self.assertEqual(responds('setFragmentFunction:'), 0)
        self.assertEqual(responds('setRequiredThreadsPerThreadgroup:'), 1)


class ConstantRangeTests(unittest.TestCase):
    def test_constant_range_copy_overwrite_and_atomic_failure(self):
        from reflection import _constant_range
        vm = Guest(False)
        vm.uc.mem_write(LEFT, struct.pack('<3I', 0xfeed, 0x1234, 0xcafe))
        values = {}
        _constant_range(vm, values, LEFT, 33, 65534, 2)
        _constant_range(vm, values, LEFT+8, 33, 65535, 1)
        vm.uc.mem_write(LEFT, bytes(12))
        self.assertEqual(values, {65534: (33, struct.pack('<I', 0xfeed)),
                                  65535: (33, struct.pack('<I', 0xcafe))})
        original = values.copy()
        self.assertEqual(_constant_range(vm, values, 0, 33, 65536, 0), 0)
        for args in ((0, 33, 1, 1), (LEFT, 33, 65535, 2), (LEFT, 33, 2, 1025),
                     (LEFT, 33, 0, 1024), (LEFT, 34, 0, 3), (2**64-3, 33, 0, 1)):
            with self.assertRaises(ValueError):
                _constant_range(vm, values, *args)
            self.assertEqual(values, original)


class ComputeCacheTests(unittest.TestCase):
    def setUp(self):
        self.destroyed, self.built = [], []
        self.objects = {1: 11, 2: 12, 3: 13, 4: 14}

        def create(kind, state):
            ident = len(self.objects) + 1
            self.objects[ident] = state
            return ident

        def build(*args):
            self.built.append(args)
            return 100 + len(self.built)

        vm = SimpleNamespace(metal=SimpleNamespace(destroy=self.destroyed.append), trace=[],
                             obj=create, ref=lambda p, n: p, function_records={},
                             metal_functions={2: 'fn', 3: 'fn'}, handle=lambda p, kind: self.objects[p])
        self.p = PipelineABI(vm)
        self.p.lib = SimpleNamespace(rm_pipeline_compute=build, rm_compute_limit=lambda h, i: 32)
        self.p.cache_capacity = 2
        self.p.remember_library(1500, b'first')
        self.p.remember_function(2, 1500, 'fn')

    def create(self, fn=2, device=1, **desc):
        return self.p._compute(device, dict(computeFunction=fn, **desc), 0)

    def test_final_shutdown_releases_native_handles_without_replaying_arc(self):
        first, second = self.create(), self.create()
        self.p.release(first)
        self.p._owned[second]['label'] = 9
        self.p.vm.closing = True
        self.p.vm.ref = lambda *args: self.fail('ARC after guest exit')
        self.p.close()
        self.p.close()
        self.assertCountEqual(self.destroyed, [101, 102])
        self.assertFalse(self.p.compute or self.p._owned or self.p.idle_compute)

    def test_idle_only_and_single_destroy(self):
        first, other = self.create(), self.create()
        self.assertNotEqual(self.p.compute[first], self.p.compute[other])
        self.p.release(first)
        third = self.create()
        self.assertNotEqual(first, third)
        self.assertEqual(self.p.compute[third], 101)
        self.assertEqual(self.p.cache_hits, 1)
        self.p.release(other)
        self.p.release(third)
        self.assertEqual(self.destroyed, [102])
        self.p.close()
        self.p.close()
        self.assertEqual(self.destroyed, [102, 101])

    def test_distinct_device_options_libraries_and_specializations(self):
        for opts in ({}, dict(device=4), dict(maxTotalThreadsPerThreadgroup=64),
                     dict(requiredThreadsPerThreadgroup=(32, 1, 1)),
                     dict(threadGroupSizeIsMultipleOfThreadExecutionWidth=1),
                     dict(supportIndirectCommandBuffers=1)):
            self.p.release(self.create(**opts))
        self.p.release(self.create(fn=3))
        for binary, name, values in ((b'other', 'fn', None), (b'other', 'second', None),
                                     (b'other', 'second', {}), (b'other', 'second', {1: (53, b'\1')}),
                                     (b'other', 'second', {'1': (53, b'\1')})):
            self.p.remember_library(1600, binary)
            self.p.remember_function(3, 1600, name, values)
            self.p.release(self.create(fn=3))
        values.clear()
        self.p.remember_function(2, 1600, 'second', {'1': (53, b'\1')})
        last = self.create()
        self.assertEqual((len(self.built), self.p.cache_hits, self.p.cache_evictions), (12, 1, 9))
        self.assertEqual(self.p.compute[last], 112)
        self.p.close()
        self.assertCountEqual(self.destroyed, range(101, 113))

    def test_retry_failed_allocation_after_purging_unused_handles(self):
        self.p.release(self.create())
        builds = []
        self.p.lib.rm_pipeline_compute = lambda *args: builds.append(args) or (102 if self.destroyed else 0)
        live = self.create(device=4)
        self.assertEqual((len(builds), self.destroyed, self.p.compute[live]), (2, [101], 102))
        self.p.close()
        self.assertEqual(self.destroyed, [101, 102])

    def test_cache_accounting_accepts_legacy_and_rejects_inconsistent_claims(self):
        sample = dict(computeCacheSize=2, computeCacheHits=5, computeCacheEvictions=0,
                      idleComputePipelines=2, computePipelines=7)
        check_compute_cache([{}])
        check_compute_cache([sample])
        for change in ({'computeCacheSize': 1}, {'computePipelines': 6},
                       {'computeCacheHits': True}, {'computeCacheEvictions': 1}):
            with self.assertRaises(ValueError):
                check_compute_cache([dict(sample, **change)])
        with self.assertRaises(ValueError):
            check_compute_cache([sample, {}])


class BundleTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.app = Path(t.name) / 'Hello World.app'
        self.root = self.app / 'Contents'
        (self.root/'MacOS').mkdir(parents=True)
        (self.root/'Resources').mkdir()
        (self.root/'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable='tool')))
        self.tool = self.root/'MacOS/tool'
        self.tool.write_bytes(thin())

    def test_explicit_framework_is_an_additional_dependency_root(self):
        from loader import GuestLibrary
        key = 'Frameworks/Plugin.framework'
        folder = self.root/key
        (folder/'Resources').mkdir(parents=True)
        info = folder/'Resources/Info.plist'
        info.write_bytes(plistlib.dumps(dict(CFBundleExecutable='Plugin.dylib')))
        dep = '@loader_path/Helper.dylib'
        plugin = 'bin/Plugin.framework/Plugin.dylib'
        (folder/'Plugin.dylib').write_bytes(dylib(plugin, [dep]))
        (folder/'Helper.dylib').write_bytes(dylib(dep))
        app = Program.open(self.app)
        image = SimpleNamespace(libs=[], rpaths=[])
        self.assertEqual(app.libraries(app.entry, image), [])
        with self.assertRaisesRegex(ValueError, 'unmatched guest library'):
            GuestLibrary.read(folder/'Plugin.dylib')
        libs = app.libraries(app.entry, image, preloads=[key])
        self.assertEqual(libs[0].preload, app.bundle + '/Contents/' + key + '/Plugin.dylib')
        self.assertFalse(libs[1].preload)
        providers = {x.image.install_name: x.image for x in libs}
        with self.assertRaisesRegex(ValueError, 'unreferenced'):
            initialization_order(image, providers)
        self.assertEqual(initialization_order(image, providers, [plugin]),
                         [providers[dep], providers[plugin], image])
        for wrong in ('../'+key, 'Resources/Plugin.framework', '/'+key, key+'/Plugin.dylib'):
            with self.assertRaises(ValueError):
                app.libraries(app.entry, image, preloads=[wrong])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            app.libraries(app.entry, image, preloads=[key, key])
        info.write_bytes(plistlib.dumps(dict(CFBundleExecutable='../tool')))
        with self.assertRaisesRegex(ValueError, 'relative'):
            app.libraries(app.entry, image, preloads=[key])

    def test_font_mounts_are_explicit_read_only_and_not_part_of_executable_search(self):
        from runner import parser
        from bundle import guest_fonts
        file = self.app.parent/'Latin Regular.ttf'
        file.write_bytes(b'font')
        sibling = file.with_name('Other.otf')
        sibling.write_bytes(b'other')
        opts = parser().parse_args(['run', '--font', str(file), str(self.app)])
        files = guest_fonts(opts.font)
        self.assertEqual(files, {'/System/Library/Fonts/Supplemental/Latin Regular.ttf': file.resolve()})
        system = GuestProcess('/', files, run_child=None, pid=1, ppid=0)
        self.assertIn('/System/Library/Fonts', system.dirs)
        self.assertEqual(system.readonly, files)
        for items in ([file, file], [self.app], [self.root/'Info.plist']):
            with self.assertRaises(ValueError):
                guest_fonts(items)

    def test_readonly_inputs_are_data_and_do_not_expose_siblings(self):
        from runner import parser
        root = self.app.parent
        data = root/'model data.gguf'
        data.write_bytes(b'GGUF')
        extra = root/'config.txt'
        extra.write_bytes(b'value')
        opts = parser().parse_args(['run', '--input', str(data), '--input', str(extra), str(self.app)])
        app = Program.open(self.app)
        files = guest_inputs(opts.input)
        self.assertEqual(files, {'/Inputs/model data.gguf': data.resolve(), '/Inputs/config.txt': extra.resolve()})
        self.assertFalse(any(g.startswith('/Inputs/') for g in app.files))
        system = GuestProcess('/', files, run_child=None, pid=1, ppid=0)
        self.assertEqual(system.readonly, files)
        self.assertIn('/Inputs', system.dirs)
        self.assertNotIn('/Inputs/Hello World.app', system.dirs)
        self.assertNotIn('/Inputs/Hello World.app/Contents/MacOS/tool', system.readonly)
        self.assertNotIn('/Inputs/model data.gguf', system.files)

    def test_reject_input_directories_duplicates_and_output_conflicts(self):
        import contextlib
        import io
        import runner
        data = self.app.parent/'data.json'
        data.write_bytes(b'{}')
        other = self.root/'Resources/data.json'
        other.write_bytes(b'second')
        for paths in ([self.root], [data, other], [data, data], [self.root/'missing']):
            with self.assertRaises((OSError, ValueError)):
                guest_inputs(paths)
        with contextlib.redirect_stderr(io.StringIO()) as log:
            code = runner.main(['run', '--input', str(data), '--report', str(data), str(self.app)])
        self.assertEqual(code, 125)
        self.assertIn('outputs must be separate', log.getvalue())
        self.assertEqual(data.read_bytes(), b'{}')

    def test_discovery_and_explicit_entry(self):
        for name, contents in {
            'worker': fat(0x100000c), 'wide': fat(0x100000c, True),
            'intel': fat(0x1000007), ' Intel': thin(0x1000007),
            'lib': thin(kind=6), 'broken': fat(0x100000c)[:-12], 'shell': b'#!bin/sh',
        }.items():
            (self.root/'Resources'/name).write_bytes(contents)
        p = Program.open(self.app)
        self.assertEqual(p.candidates(), ['MacOS/tool', 'Resources/wide', 'Resources/worker'])
        self.assertEqual(p.entry, Program.open(self.tool).entry)
        self.assertTrue(Program.open(self.app, 'Resources/worker').entry.endswith('/worker'))
        with self.assertRaises(ValueError):
            Program.open(self.tool, 'MacOS/tool')

    def test_paths(self):
        for name in ('/tmp', '../sibling', 'MacOS/../tool', 'C:\\tmp', 'a//b', '\\\\network', 'a:stream', '.'):
            with self.assertRaises(ValueError, msg=name):
                entry_path(name)
        with self.assertRaises(ValueError):
            Program.open(self.app, 'MacOS/missing')
        (self.root/'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable='../tool')))
        with self.assertRaises(ValueError):
            Program.open(self.app)

    def test_cli_companion(self):
        with self.assertRaises(ValueError):
            Program.open(self.app).select_cli()
        (self.root/'Resources/T_o-ol').write_bytes(fat(0x100000c))
        (self.root/'Resources/tool_arm64').write_bytes(thin())
        p = Program.open(self.app)
        p.select_cli()
        self.assertTrue(p.entry.endswith('/Resources/T_o-ol'))
        (self.root/'Helpers').mkdir()
        (self.root/'Helpers/tool').write_bytes(thin())
        with self.assertRaises(ValueError):
            Program.open(self.app).select_cli()
        self.assertEqual(Program.open(self.app).entry.split('/')[-2:], ['MacOS', 'tool'])

    def test_cli_discovery_without_a_gui_binary(self):
        self.tool.unlink()
        (self.root/'Resources/tool').write_bytes(thin())
        with self.assertRaises(ValueError):
            Program.open(self.app)
        p = Program.open(self.app, discover=True)
        self.assertFalse(p.entry)
        p.select_cli()
        self.assertTrue(p.entry.endswith('/Resources/tool'))

    def test_wrapper_and_malformed_executable_name(self):
        self.tool.write_bytes(b'#!/bin/sh\n')
        (self.root/'Resources/tool').write_bytes(thin())
        p = Program.open(self.app)
        with self.assertRaisesRegex(ValueError, 'not Mach-O'):
            p.image(p.entry)
        self.assertEqual(p.cli_entry(p.candidates()), 'Resources/tool')
        (self.root/'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable=123)))
        with self.assertRaises(ValueError):
            Program.open(self.app)
        p = Program.open(self.app, 'Resources/tool')
        self.assertIsNone(p.cli_entry(p.candidates()))

    def test_libraries_are_scoped(self):
        lib = self.root/'Resources/engine.dylib'
        lib.write_bytes(dylib('@rpath/engine.dylib'))
        p = Program.open(self.app)
        image = SimpleNamespace(libs=['@rpath/engine.dylib', '/tmp/evil.dylib',
                                     '@rpath/engine.dylib'],
                                rpaths=['@loader_path/../Resources'])
        match, = p.libraries(p.entry, image)
        self.assertEqual(match.path, lib.resolve())
        self.assertEqual(match.sha256, hashlib.sha256(lib.read_bytes()).hexdigest())
        with self.assertRaises(ValueError):
            p.libraries(p.entry, image, [lib, lib])
        lib.write_bytes(dylib('@loader_path/engine.dylib'))
        with self.assertRaisesRegex(ValueError, 'unmatched'):
            p.libraries(p.entry, image)

    def test_transitive_directory_and_order(self):
        plugins = self.root/'Resources/Plug'
        plugins.mkdir()
        left = '@rpath/Plug/left.dylib'
        right = '@executable_path/../Resources/right.dylib'
        shared = '@rpath/shared.dylib'
        core = '@loader_path/core.dylib'
        image = SimpleNamespace(libs=[left, right], rpaths=['@executable_path/../Resources'])
        (plugins/'left.dylib').write_bytes(dylib(left, [core, shared], ['@loader_path']))
        (plugins/'core.dylib').write_bytes(dylib(core, [shared, '/tmp/absent.dylib']))
        (self.root/'Resources/right.dylib').write_bytes(dylib(right, [shared]))
        base = self.root/'Resources/shared.dylib'
        base.write_bytes(dylib(shared))
        p = Program.open(self.app)
        libs = p.libraries(p.entry, image)
        self.assertEqual([lib.image.install_name for lib in libs], [left, right, core, shared])
        ordered = initialization_order(image, {lib.image.install_name: lib.image for lib in libs})
        self.assertEqual([lib.install_name for lib in ordered[:-1]], [shared, core, left, right])
        self.assertIs(ordered[-1], image)
        base.write_bytes(dylib(shared, [left]))
        with self.assertRaisesRegex(ValueError, 'cyclic'):
            p.libraries(p.entry, image)
        base.write_bytes(dylib(shared))
        (plugins/'shared.dylib').write_bytes(dylib(shared))
        p = Program.open(self.app)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            p.libraries(p.entry, image)

    def test_flat_and_main_imports_respect_two_level_bindings(self):
        from loader import GuestLibrary, LinkedImage

        class Image:
            def __init__(self, name, base):
                self.style = "chained"
                self.base = self.entry = base
                self.install_name = name
                self.sections, self.symbols, self.exports, self.binds, self.ordinals = {}, {}, {}, {}, {}
                self.initializers, self.libs, self.weak_imports = [], [], set()
                self.segments = [SimpleNamespace(address=base, size=4096)]

            def slide(self, delta):
                assert not delta

        main, plugin = Image('main', 0x100000000), Image('plugin', 0x140000000)
        main.libs.append('plugin')
        main.exports['_shared'] = main.base + 4
        plugin.exports['_shared'] = plugin.base + 4
        main.binds[0] = '_shared'
        main.ordinals[0] = 1
        plugin.binds = dict.fromkeys(range(4), '_shared')
        plugin.ordinals = dict(enumerate([-1, -2, -3, 0]))
        linked = LinkedImage(main, [GuestLibrary(Path('plugin'), plugin, '')])
        self.assertEqual(linked.resolved[main][0], plugin.base+4)
        self.assertEqual(linked.resolved[plugin], {0: main.base+4, 1: main.base+4, 2: main.base+4, 3: plugin.base+4})

    def test_transitive_limits_and_host_scope(self):
        refs = ['@loader_path/lib%d.dylib' % i for i in range(MAX_LIBRARIES + 1)]
        for i, ref in enumerate(refs):
            (self.root/'MacOS'/f'lib{i}.dylib').write_bytes(dylib(ref, refs[i+1:i+2]))
        p = Program.open(self.app)
        with self.assertRaisesRegex(ValueError, 'too many'):
            p.libraries(p.entry, SimpleNamespace(libs=refs[:1], rpaths=[]))
        self.assertEqual(len(p.libraries(p.entry, SimpleNamespace(libs=refs[1:2], rpaths=[]))), MAX_LIBRARIES)
        outside = self.app.parent/'lib.dylib'
        external = '@loader_path/../../../lib.dylib'
        outside.write_bytes(dylib(external))
        image = SimpleNamespace(libs=[external], rpaths=[])
        self.assertEqual(p.libraries(p.entry, image), [])
        self.assertEqual(p.libraries(p.entry, image, [outside])[0].path, outside.resolve())

    def test_engine_selection_rejects_silent_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dll = root/'unicorn.dll'
            dll.write_bytes(b'engine')
            expected = hashlib.sha256(b'engine').hexdigest()
            self.assertEqual(engine_digest(dll, None), expected)
            self.assertEqual(engine_digest(dll, str(root)), expected)
            other = root/'other'
            other.mkdir()
            for missing in (True, False):
                if not missing:
                    (other/'unicorn.dll').write_bytes(b'engine')
                with self.assertRaisesRegex(ValueError, 'LIBUNICORN_PATH') as error:
                    engine_digest(dll, str(other))
                self.assertNotIn(str(root), str(error.exception))

    def test_failure_report(self):
        info = failure(None, RuntimeError(str(self.app)))
        self.assertEqual(info, {'kind': 'RuntimeError'})
        self.assertNotIn(str(self.app), diagnostic(RuntimeError(str(self.app))))
        self.assertEqual(failure(None, ValueError('guest execution timeout'))['kind'], 'GuestTimeout')
        self.assertEqual(failure(None, NotImplementedError('import foo')),
                         {'kind': 'UnresolvedImport', 'symbol': 'foo'})
        self.assertNotIn('symbol', failure(None, NotImplementedError('import /private/work')))
        try:
            entry_path('../private/text')
        except ValueError as exc:
            detail = failure(None, exc)
            self.assertEqual(detail['operation'], 'bundle.entry_path')
            self.assertGreater(detail['line'], 0)
            self.assertNotIn('private', str(detail))
        else:
            self.fail('expected invalid entry')

    def test_stdout_offsets(self):
        enc = SimpleNamespace(submissions=2, completed_dispatches=41)
        log = []
        record_lines(log, b'line', 4, enc, 0)
        record_lines(log, b'1\nline2\nl', 13, enc, 0)
        enc.completed_dispatches = 43
        record_lines(log, b'ine3\r\n', 19, enc, 0)
        self.assertEqual([(item['bytes'], item['dispatches']) for item in log],
                         [(6, 41), (12, 41), (19, 43)])
        record_lines(log, b'\n'*2000, 2019, enc, 0)
        self.assertEqual(len(log), 1024)

    def test_readback_checkpoint_is_cumulative(self):
        enc = SimpleNamespace(submissions=0, completed_dispatches=0, hashed_buffers=0,
                              readback_hash=hashlib.sha256())
        log = []
        for n, chunk in enumerate((b'', b'one', b'two')):
            enc.hashed_buffers = n
            enc.readback_hash.update(chunk)
            record_lines(log, b'\n', n+1, enc, 0)
        self.assertEqual([(m['hashedBuffers'], m['managedSha256']) for m in log], [
            (0, None), (1, hashlib.sha256(b'one').hexdigest()), (2, hashlib.sha256(b'onetwo').hexdigest())])


class DyldTests(unittest.TestCase):
    @staticmethod
    def decode(rebases=b'', binds=b'', weak=b'', lazy=b'', prot=3):
        image = SimpleNamespace(
            raw=struct.pack('<8Q', *range(8)), rebases={}, binds={}, ordinals={}, addends={},
            segment_table=[SimpleNamespace(address=4096, offset=0, filesz=64, prot=prot)])
        fields = []
        for stream in (rebases, binds, weak, lazy):
            fields.extend([len(image.raw), len(stream)])
            image.raw += stream
        fixups(image, fields)
        return image

    def test_dyld_rebase_weak_and_lazy(self):
        image = self.decode(
            rebases=b'\x11\x20\x08\x80\x03\x08\x00',
            binds=b'\x12\x40_plain\0\x51\x60\x7d\x70\x00\x90\0',
            weak=b'\x40_weak\0\x70\x10\x90\0',
            lazy=b'\x11\x40_lazy\0\x70\x08\x90\0\x3e\x40_lazy2\0\x70\x18\x90\0')
        self.assertEqual(image.rebases, {4104: 1, 4120: 3, 4136: 5})
        self.assertEqual(image.binds, {4096: '_plain', 4112: '_weak', 4104: '_lazy', 4120: '_lazy2'})
        self.assertEqual(image.ordinals, {4096: 2, 4112: -3, 4104: 1, 4120: -2})
        self.assertEqual(image.addends, {4096: -3, 4112: 0, 4104: 0, 4120: 0})

    def test_optional_slots_do_not_mask_required_uses(self):
        from image import Image
        image = self.decode(binds=b'\x11\x41_item\0\x70\x00\x90\x40_item\0\x90\0',
                            weak=b'\x40_coalesced\0\x70\x10\x90\0',
                            lazy=b'\x11\x41_lazy\0\x70\x18\x90\0')
        self.assertEqual(image.weak_imports, {4096, 4120})
        self.assertEqual(image.ordinals[4112], -3)
        image.segments = []
        output = {}
        memory = SimpleNamespace(mem_write=lambda p, raw: output.update({p: struct.unpack('<Q', raw)[0]}))
        with self.assertRaisesRegex(NotImplementedError, '_item'):
            Image.map(image, memory, {'_coalesced': 5})
        Image.map(image, memory, {'_coalesced': 5}, traps={'_item': 50, '_lazy': 75})
        self.assertEqual(output, {4096: 0, 4104: 50, 4112: 5, 4120: 0})
        Image.map(image, memory, {'_item': 91, '_coalesced': 5, '_lazy': 92})
        self.assertEqual(output, {4096: 91, 4104: 91, 4112: 5, 4120: 92})

    def test_optional_chains_and_slide(self):
        from image import Image, Segment
        for fmt, layout, flag in ((1, 'I', 1 << 8), (2, 'Ii', 1 << 8), (3, 'Qq', 1 << 16)):
            image = Image.__new__(Image)
            image.raw = struct.pack('<QQ', (1 << 63) | (2 << 51), (1 << 63) | 1)
            image.style, image.base, image.dylib = 'chained', 0, True
            image.binds, image.ordinals, image.addends, image.weak_imports = {}, {}, {}, set()
            image.exports, image.sections, image.rebases, image.symbols, image.initializers = {}, {}, {}, {}, []
            image.segments = [Segment('__DATA', 0, 4096, 0, 16, 3)]
            entries = b''.join(struct.pack('<'+layout, i, *([] if fmt == 1 else [0]))
                               for i in (flag+1, 2))
            header = struct.pack('<7I', 0, 28, 60, 60+len(entries), 2, fmt, 0)
            page = struct.pack('<IIIHHQIHH', 1, 8, 24, 4096, 2, 0, 0, 1, 0)
            image.chains(header+page+entries+b'_name\0')
            self.assertEqual(image.weak_imports, {0})
            self.assertEqual(image.ordinals, {0: 1, 8: 2})
            image.slide(16384)
            self.assertEqual(image.weak_imports, {16384})

    def test_dyld_rejects_invalid_streams(self):
        for payload in (b'\x20\x80', b'\x20\x80'*20, b'\x01', b'\x51', b'\x20\x39\x51',
                        b'\x00\x51', b'\x21\x00', b'\x20\x00\x60\x81\x80\x40'):
            with self.assertRaises(ValueError, msg=payload):
                self.decode(rebases=payload)
        for payload in (b'\x70\x00\x90', b'\x40no-end', b'\x20'+b'\xff'*10+b'\0',
                        b'\x40a\0\x70\x00\xc0\x09\x00'):
            with self.assertRaises(ValueError, msg=payload):
                self.decode(binds=payload)
        with self.assertRaises(ValueError):
            self.decode(rebases=b'\x20\0\x51', prot=5)


class ForkTests(unittest.TestCase):
    def setUp(self):
        self.vm = vm = Guest(False, timed=True)
        self.cwd = '/Applications/Test.app/Contents/Resources'
        self.calls = []
        def run(*args):
            self.calls.append(args[:3])
            return 7
        self.proc = p = GuestProcess(self.cwd, {self.cwd+'/worker': Path(__file__)},
                                     run_child=run, pid=100, ppid=1, timed_slices=True)
        p.vm = vm
        vm.extension = p
        p.get, p.put = SwiftABI.get.__get__(vm), SwiftABI.put.__get__(vm)
        vm.metal, vm.audio = None, None
        p.threads = SimpleNamespace(threads={1: None})
        vm.uc.reg_write(LR, RETURN)
        vm.uc.mem_write(LEFT, b'parent\0')
        vm.uc.mem_write(RIGHT, struct.pack('<QQ', LEFT, 0))

    def invoke(self, name, *args):
        return self.proc.call(name, *args, *([0]*(8-len(args))))

    def test_ilp64_sgemm_uses_registers_stack_and_padded_leading_dimensions(self):
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        uc, stack, out = self.vm.uc, LEFT+512, RIGHT+512
        uc.reg_write(SP, stack)
        for i, value in enumerate((2., -3.)):
            uc.reg_write(S0+i, int.from_bytes(struct.pack('<f', value), 'little'))

        def store(address, values, swap):
            if swap:
                values = list(zip(*values))
            stride = len(values[0])+1
            data = [v for row in values for v in (*row, 77.)]
            uc.mem_write(address, struct.pack(f'<{len(data)}f', *data))
            return stride

        for order in (101, 102):
            for ta in (111, 112, 113):
                for tb in (111, 112, 113):
                    col = order == 102
                    lda = store(LEFT, [(1, 2, 3), (4, 5, 6)], col != (ta != 111))
                    ldb = store(RIGHT, [(2, 0, 1, 0), (0, 2, 0, 1), (0, 0, 2, 2)], col != (tb != 111))
                    ldc = store(out, [(1, 1, 1, 1), (2, 2, 2, 2)], col)
                    uc.mem_write(stack, struct.pack('<4Q', RIGHT, ldb, out, ldc))
                    self.assertEqual(self.invoke('cblas_sgemm$NEWLAPACK$ILP64', order, ta, tb,
                                                 2, 4, 3, LEFT, lda), 0)
                    expected = [(1, 5, 11, 13), (10, 14, 26, 28)]
                    if col:
                        expected = list(zip(*expected))
                    for i, row in enumerate(expected):
                        data = uc.mem_read(out + i*ldc*4, 4*ldc)
                        self.assertEqual(struct.unpack(f'<{ldc}f', data), (*row, 77.))

    def test_sgemm_skips_unused_inputs_and_rejects_invalid_spans(self):
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        uc, stack, out = self.vm.uc, LEFT+512, RIGHT+512
        uc.reg_write(SP, stack)
        uc.mem_write(stack, struct.pack('<4Q', 0, 3, out, 3))
        uc.mem_write(out, struct.pack('<6f', *([float('nan')]*6)))
        name = 'cblas_sgemm$NEWLAPACK$ILP64'
        self.invoke(name, 101, 111, 111, 2, 3, 4, 0, 4)
        self.assertEqual(bytes(uc.mem_read(out, 24)), bytes(24))
        uc.reg_write(S0, 0x3f800000)
        self.invoke(name, 101, 111, 111, 2, 3, 0, 0, 1)
        self.invoke(name, 101, 111, 111, 0, 3, 2, 0, 2)
        for order, m, k, addr, ld in [(104, 2, 4, LEFT, 4), (101, 2, 4, LEFT, 2),
                                      (101, 2, 4, LEFT, 1 << 30), (101, 2, 4, (1 << 64)-1, 4),
                                      (101, 1 << 19, 4, LEFT, 4), (101, 1 << 17, 1 << 16, LEFT, 1 << 16)]:
            with self.assertRaises(ValueError):
                self.invoke(name, order, 111, 111, m, 3, k, addr, ld)

    def test_float_vector_operations_include_strides_and_in_place_results(self):
        write, read, call = self.vm.uc.mem_write, self.vm.uc.mem_read, self.invoke
        write(LEFT, struct.pack('<5f', 1, 99, 2, 98, 4))
        write(RIGHT, struct.pack('<3f', 4, 6, 8))
        out = RIGHT+40
        for name, result in [('vDSP_vsub', (3, 4, 4)), ('vDSP_vdiv', (4, 3, 2)),
                             ('vDSP_vmul', (4, 12, 32)), ('vDSP_vadd', (5, 8, 12))]:
            self.assertEqual(call(name, LEFT, 2, RIGHT, 1, out+8, (1 << 64)-1, 3), 0)
            self.assertEqual(struct.unpack('<3f', read(out, 12)), result[::-1])
        for name, value in [('vDSP_sve', 7), ('vDSP_maxv', 4), ('vDSP_measqv', 7)]:
            call(name, LEFT+16, (1 << 64)-2, out, 3)
            self.assertEqual(struct.unpack('<f', read(out, 4))[0], value)
        call('vDSP_vsmsa', LEFT, 2, RIGHT, RIGHT+4, LEFT, 2, 3)
        self.assertEqual(struct.unpack('<5f', read(LEFT, 20)), (10, 99, 14, 98, 22))
        call('vDSP_vsmul', RIGHT, 1, RIGHT, RIGHT, 1, 3)
        call('vDSP_vsadd', RIGHT, 1, RIGHT, RIGHT, 1, 3)
        self.assertEqual(struct.unpack('<3f', read(RIGHT, 12)), (32, 40, 48))
        for stride, n in ((0, 1), (1, 0), (1, (1 << 22)+1), (1 << 48, 3)):
            with self.assertRaises(ValueError):
                call('vDSP_maxv', LEFT, stride, out, n)

    def test_stream_fileno_shares_offsets_and_releases_guest_descriptor(self):
        vm, system, call = self.vm, self.proc, self.invoke
        system.threads.current = SimpleNamespace(errno=RIGHT+400)
        system.stdin, vm.stdout_file, system.stderr = 100, 101, 102
        vm.alloc = lambda n: LEFT+1024
        vm.uc.mem_write(LEFT, b'worker\0')
        vm.uc.mem_write(RIGHT, b'rb\0')
        stream = call('fopen$DARWIN_EXTSN', LEFT, RIGHT)
        fd = call('fileno', stream)
        self.assertEqual(fd, 3)
        self.assertEqual(call('fileno', stream), fd)
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        vm.uc.reg_write(SP, RIGHT+48)
        system.put(RIGHT+48, 'Q', 1)
        self.assertEqual(call('fcntl', fd, 1), 0)
        self.assertEqual(call('fcntl', fd, 2), 0)
        self.assertEqual(call('fcntl', fd, 1), 1)
        self.assertEqual(call('read', fd, RIGHT+16, 8), 8)
        self.assertEqual(call('ftell', stream), 8)
        self.assertEqual(call('tcgetattr', fd, RIGHT+16), -1)
        self.assertEqual(system.get(system.errno, 'I'), 25)
        self.assertEqual(call('fclose', stream), 0)
        self.assertNotIn(fd, system.fds)
        self.assertEqual(call('fileno', stream), -1)
        self.assertEqual(system.get(system.errno, 'I'), 9)
        fd = call('open', LEFT)
        self.assertEqual(call('fcntl', fd, 1), 0)
        stream = call('fdopen', fd, RIGHT)
        self.assertEqual(call('fileno', stream), fd)
        self.assertEqual(call('close', fd), 0)
        self.assertNotIn(stream, system.streams)
        self.assertEqual(system.stream_fds, {})

    def test_guest_private_protection_and_atfork(self):
        vm, system, call = self.vm, self.proc, self.invoke
        system.threads.current = SimpleNamespace(errno=RIGHT+400)
        vm.page = 0x500000000
        base = call('mmap', 0, 32768, 0, 0x1002, -1)
        self.assertEqual(base, 0x500000000)
        self.assertEqual(call('mprotect', base, 1, 3), 0)
        self.assertIn((base, base+16383, 3), list(vm.uc.mem_regions()))
        self.assertEqual(call('mprotect', base+16384, 4, (1 << 32) | 1), 0)
        for p, size, prot, err in ((base+1, 1, 3, 22), (base, 32769, 1, 12),
                                    (base, 8, 4, 13), (LEFT, 16, 3, 12)):
            self.assertEqual(call('mprotect', p, size, prot), -1)
            self.assertEqual(system.get(RIGHT+400, 'I'), err)
        system.borrowed[base+4096] = 4
        self.assertEqual(call('mprotect', base, 1, 0), -1)
        self.assertEqual(system.get(RIGHT+400, 'I'), 16)
        system.borrowed.clear()
        self.assertEqual(call('munmap', base, 32768), 0)
        vm.image = SimpleNamespace(segments=[SimpleNamespace(address=LEFT, filesz=64, prot=5)])
        self.assertEqual(call('pthread_atfork', 0, RIGHT, 0), 22)
        self.assertEqual(call('pthread_atfork', LEFT, 0, LEFT+4), 0)
        self.assertEqual(call('fork'), -1)
        self.assertEqual(system.get(RIGHT+400, 'I'), 35)
        self.assertFalse(self.calls)

    def test_guest_identity_limits_and_case_comparison(self):
        vm, system, call = self.vm, self.proc, self.invoke
        system.threads.current = SimpleNamespace(errno=RIGHT+400)
        write, read = vm.uc.mem_write, vm.uc.mem_read
        self.assertEqual(call('getrlimit', 8, LEFT), 0)
        self.assertEqual(struct.unpack('<QQ', read(LEFT, 16)), (256, 4096))
        for soft, hard, rc in ((100, 12, -1), (4096, 8192, -1), (4, 32, 0)):
            write(LEFT, struct.pack('<QQ', soft, hard))
            self.assertEqual(call('setrlimit', 8, LEFT), rc)
        self.assertEqual(system.nofile, (4, 32))
        self.assertEqual(call('getpwuid_r', 501, LEFT, RIGHT, 3, LEFT+128), 34)
        self.assertEqual(system.get(LEFT+128), 0)
        self.assertEqual(call('getpwuid_r', 501, LEFT, RIGHT, 200, LEFT+128), 0)
        self.assertEqual(system.get(LEFT+128), LEFT)
        self.assertEqual(system.get(LEFT+16, 'I'), 501)
        self.assertEqual(vm.text(system.get(LEFT+48)), system.env['HOME'])
        self.assertEqual(call('getpwuid_r', 999, LEFT, RIGHT, 200, LEFT+128), 0)
        self.assertEqual(system.get(LEFT+128), 0)
        write(LEFT+4092, b'Qyz\0')
        write(RIGHT, b'qYX\0')
        self.assertEqual(call('strncasecmp', LEFT+4092, RIGHT, 2), 0)
        self.assertGreater(call('strcasecmp', LEFT+4092, RIGHT), 0)
        write(RIGHT, b'qYZ\0')
        self.assertEqual(call('strcasecmp', LEFT+4092, RIGHT), 0)

    def test_guest_vm_ownership_and_private_readonly_no_copy_subranges(self):
        import ctypes as ct
        vm, system, call = self.vm, self.proc, self.invoke
        system.threads.current = SimpleNamespace(errno=RIGHT+400)
        vm.page = 0x500000000
        self.assertEqual(call('vm_allocate', 0, RIGHT, 16, 1), 4)
        self.assertEqual(call('vm_allocate', 0x101, RIGHT, 32769, 1), 0)
        base = system.get(RIGHT)
        self.assertEqual(system.map_live, 49152)
        self.assertEqual(call('posix_madvise', base, 32769, 2), 0)
        self.assertEqual(call('posix_madvise', base+1, 7, 2), 22)
        self.assertEqual(call('posix_madvise', base, 49153, 2), 12)
        api = MetalABI.__new__(MetalABI)
        api.vm, api.page_size, api.no_copy_buffers = vm, 16384, 0
        api.buffers, api.placements, api.devices = {}, {}, {9: 1}
        native = ct.create_string_buffer(16384)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda h: None)
        vm.ref = lambda p, delta: p
        vm.callbacks.copy_block = lambda block: (block, 0)
        api.lib = SimpleNamespace(rm_contents=lambda h: ct.addressof(native))
        def allocate(dev, size, options, source):
            api.buffer_bytes = size
            api.buffers[9] = dict(size=size, handle=7)
            vm.objects[9] = ['MTLBuffer', dict(length=size), 1]
            native.raw = bytes(vm.uc.mem_read(source, size))
            return 9
        api._buffer = allocate
        addr = base+16384
        vm.uc.mem_write(addr-4, b'edgeDATA')
        vm.uc.mem_write(addr+16380, b'tailNEXT')
        vm.uc.mem_protect(base, 49152, 1)
        self.assertEqual(api._borrow(1, addr+1, 64, 0, 0), 0)
        self.assertEqual(api._borrow(1, addr, 32769, 0, 0), 0)
        self.assertEqual(api._borrow(1, addr, 511, 0, 5), 9)
        self.assertEqual(vm.handle(9, 'MTLBuffer')['length'], 511)
        self.assertEqual(native.raw[:4]+native.raw[-4:], b'DATAtail')
        self.assertEqual(api._borrow(1, base, 32768, 0, 0), 0)
        self.assertEqual(call('vm_deallocate', 0x101, base, 49152), 1)
        def protection():
            return next(mode for lo, hi, mode in vm.uc.mem_regions() if lo <= addr <= hi)
        self.assertEqual(protection(), 1)
        native[2] = b'X'
        api.release_buffer(9)
        self.assertEqual(protection(), 1)
        self.assertEqual(vm.uc.mem_read(addr-4, 8), b'edgeDAXA')
        self.assertEqual(vm.uc.mem_read(addr+16380, 8), b'tailNEXT')
        self.assertEqual(vm.callbacks.deallocators, [(5, addr, 511)])
        self.assertFalse(system.borrowed)
        self.assertEqual(call('vm_deallocate', 0x101, base, 32769), 0)
        self.assertEqual(system.map_live, 0)

    def test_guest_foundation_directories_and_copies(self):
        from foundation import Foundation
        vm, system = self.vm, self.proc
        fs = Foundation.__new__(Foundation)
        fs.vm, fs.db = vm, None
        vm.cls = lambda name: 0
        vm.autorelease = lambda obj: obj
        vm.objc.array_taking_ownership = lambda seq: new('NSArray', list(seq))
        def new(kind, value, auto=False):
            ptr = len(vm.objects)+1
            vm.objects[ptr] = [kind, value, 1]
            return ptr
        fs._new = new
        manager = new('NSFileManager', {})
        def call(*arguments):
            return fs.message(manager, *arguments)
        self.assertFalse(call('changeCurrentDirectoryPath:', new('NSString', 'worker')))
        self.assertTrue(call('changeCurrentDirectoryPath:', new('NSString', '..')))
        self.assertEqual(system.cwd, self.cwd.rsplit('/', 1)[0])
        self.assertTrue(call('changeCurrentDirectoryPath:', new('NSString', 'Resources')))
        folder = '/tmp/example/sub'
        url = new('NSURL', folder)
        mkdir = 'createDirectoryAtURL:withIntermediateDirectories:attributes:error:'
        self.assertFalse(call(mkdir, url, 0, 0, RIGHT))
        self.assertEqual(vm.handle(system.get(RIGHT), 'NSError')['code'], 4)
        self.assertNotIn('/tmp/example', system.dirs)
        self.assertTrue(call(mkdir, url, 1))
        self.assertTrue(call(mkdir, url, 1))
        self.assertFalse(call(mkdir, url, 0))
        self.assertTrue(call('fileExistsAtPath:isDirectory:', new('NSString', folder), RIGHT))
        self.assertEqual(system.get(RIGHT, 'B'), 1)
        for path in (self.cwd+'/new', '/tmp/../private', '/tmp/Other.app/Contents'):
            self.assertFalse(call(mkdir, new('NSURL', path), 1))
        src = new('NSString', self.cwd+'/worker')
        dst = new('NSString', folder+'/copy')
        copy = 'copyItemAtPath:toPath:error:'
        self.assertTrue(call(copy, src, dst, 0))
        self.assertEqual(system.files[folder+'/copy'], Path(__file__).read_bytes())
        self.assertFalse(call(copy, src, dst, RIGHT))
        self.assertEqual(vm.handle(system.get(RIGHT), 'NSError')['code'], 516)
        self.assertFalse(call(copy, dst, src, RIGHT))
        self.assertEqual(vm.handle(system.get(RIGHT), 'NSError')['code'], 513)
        self.assertFalse(call(mkdir, new('NSURL', folder+'/copy/deeper'), 1))
        self.assertNotIn(folder+'/copy', system.dirs)
        paths = call('contentsOfDirectoryAtPath:error:', new('NSString', folder))
        self.assertEqual([vm.handle(p, 'NSString') for p in vm.handle(paths, 'NSArray')], ['copy'])
        urls = call('contentsOfDirectoryAtURL:includingPropertiesForKeys:options:error:', url)
        self.assertEqual([vm.handle(p, 'NSURL') for p in vm.handle(urls, 'NSArray')], [folder+'/copy'])
        self.assertIs(call(copy, new('NSString', folder), dst, RIGHT), NotImplemented)

    def test_release_large_allocations_and_preserve_failed_realloc(self):
        from runtime import u
        p, vm = self.proc, self.vm
        p.threads.current = SimpleNamespace(errno=RIGHT+32)
        vm.sizes, vm.allocation_limit = {}, 65536
        p.large_limit = 4*65536
        ptr = p.unary_imports['malloc'](65537)
        self.assertEqual(p.large_live, 131072)
        self.assertEqual((p.large_count, p.large_peak, ptr % 65536), (1, 131072, 0))
        vm.copy_memory(ptr, 7, 65537, True)
        self.assertEqual(vm.uc.mem_read(ptr+65536, 1), b'\x07')
        with self.assertRaisesRegex(ValueError, 'copy length'):
            vm.copy_memory(ptr+1, 7, 65553, True)
        self.assertEqual(p.call('realloc', ptr, 4*65536, 0, 0, 0, 0, 0, 0), 0)
        self.assertEqual(p.get(p.errno, 'I'), 12)
        self.assertEqual(vm.sizes[ptr], 65537)
        bigger = p.call('realloc', ptr, 70000, 0, 0, 0, 0, 0, 0)
        self.assertEqual(vm.uc.mem_read(bigger+65536, 1), b'\x07')
        with self.assertRaises(u.UcError):
            vm.uc.mem_read(ptr, 1)
        p.borrowed[bigger] = 65536
        with self.assertRaisesRegex(ValueError, 'borrowed'):
            p._free(bigger)
        p.borrowed.clear()
        p.unary_imports['_ZdlPv'](bigger)
        self.assertEqual((p.large_live, p.live, vm.sizes, p.free_by_size), (0, {}, {}, []))
        with self.assertRaisesRegex(ValueError, 'invalid guest free'):
            p._free(bigger)
        ptr = p.call('calloc', 65537, 2, 0, 0, 0, 0, 0, 0)
        self.assertEqual(vm.uc.mem_read(ptr+65536, 8), bytes(8))
        p._free(ptr)
        self.assertEqual(p.call('calloc', 1<<63, 4, 0, 0, 0, 0, 0, 0), 0)
        with self.assertRaises(MemoryError):
            p.unary_imports['_Znwm'](p.large_limit+1)
        self.assertEqual(p.large_failures, 3)

    def test_restores_parent_memory_and_registers(self):
        p, vm = self.proc, self.vm
        self.assertEqual(p._fork(), 0)
        vm.uc.mem_write(LEFT, b'./worker\0')
        vm.uc.reg_write(LR, 0)
        p._exec(LEFT, RIGHT)
        self.assertEqual(vm.uc.reg_read(PC), RETURN)
        self.assertEqual(vm.uc.reg_read(X0), 1001)
        self.assertEqual(vm.text(LEFT), 'parent')
        self.assertEqual(p._wait(-1, RIGHT, 0), 1001)
        self.assertEqual(self.calls, [(self.cwd + '/worker', ['./worker'], 1001)])
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 4)), struct.pack('<I', 7 << 8))
        self.assertEqual(p.child_codes, [7])
        p.check_exit()

    def test_rejects_unindexed_target(self):
        self.proc._fork()
        self.vm.uc.mem_write(LEFT, b'/usr/bin/sh\0')
        with self.assertRaises(ValueError):
            self.proc._exec(LEFT, RIGHT)
        self.assertEqual(self.calls, [])
        with self.assertRaises(ValueError):
            self.proc.check_exit()


class MemoryTests(unittest.TestCase):
    def test_memmove_overlap_guard_pages_and_fallback(self):
        for timed in (True, False):
            vm = Guest(True, timed=timed, symbols=('memset', 'memmove', 'memcpy', 'bzero'))
            vm.uc.mem_map(LEFT+4096, 4096, 3)
            vm.uc.mem_map(RIGHT+4096, 4096, 3)
            vm.allocation_limit = 1 << 20
            vm.audio = vm.foundation = None
            vm.callbacks.functions = ()
            vm.abi = SimpleNamespace(functions=())
            vm.extension.threads = SimpleNamespace(slice_end=float('inf'))
            _install_memory(vm, vm.stubs)
            def run(name, addr, arg, n):
                vm.uc.reg_write_batch([(X0, addr), (X0+1, arg), (X0+2, n), (LR, RETURN)])
                vm.uc.emu_start(vm.stubs['_'+name], RETURN)
                self.assertEqual(vm.uc.reg_read(PC), RETURN)
                self.assertEqual(vm.uc.reg_read(X0), addr)
            raw = bytes(range(256))*32
            for n in [0, 1, 7, 15, 16, 17, 31, 32, 65, 255, 4095, 4096, 4097]:
                for dest, src in [(0, 3), (3, 0), (7, 7)]:
                    vm.uc.mem_write(LEFT, raw)
                    run('memmove', LEFT+dest, LEFT+src, n)
                    self.assertEqual(bytes(vm.uc.mem_read(LEFT,8192)), raw[:dest]+raw[src:src+n]+raw[dest+n:])
                vm.uc.mem_write(LEFT, raw)
                vm.uc.mem_write(RIGHT, raw)
                dst = RIGHT+8192-n
                run('memset', dst, 0x121, n)
                self.assertEqual(bytes(vm.uc.mem_read(RIGHT,8192)), raw[:8192-n]+b'!'*n)
                run('memcpy', dst, LEFT+8192-n, n)
                self.assertEqual(bytes(vm.uc.mem_read(RIGHT,8192)), raw)
                run('bzero', dst, n, 0)
                self.assertEqual(bytes(vm.uc.mem_read(RIGHT,8192)), raw[:8192-n]+bytes(n))
            self.assertEqual(vm.events['memcpy'], 1)
            self.assertEqual(vm.events['memmove'], 3)
            self.assertEqual(vm.events['bzero'], 1)


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.vm = Guest(False)
        self.vm.heap_limit = 64 << 20
        self.system = self.vm.extension
        self.system.get, self.system.put = SwiftABI.get.__get__(self.vm), SwiftABI.put.__get__(self.vm)

    def call(self, name, *args):
        return self.system.call(name, *args, *([0]*(8-len(args))))

    def test_checked_strings_and_numeric_locale(self):
        vm = self.vm
        vm.alloc = lambda n: RIGHT + 1024
        del vm.bytes
        vm.uc.mem_write(LEFT, b'abc\0')
        vm.uc.mem_write(RIGHT, b'def\0')
        with self.assertRaisesRegex(ValueError, 'checked string'):
            self.call('__strcat_chk', LEFT, RIGHT, 6)
        self.assertEqual(vm.cstring(LEFT), b'abc')
        self.assertEqual(self.call('__strcat_chk', LEFT, RIGHT, 7), LEFT)
        self.assertEqual(vm.cstring(LEFT), b'abcdef')
        self.assertEqual(vm.cstring(self.call('nl_langinfo', 50)), b'.')

    def test_darwin_availability(self):
        from runner import parser
        def available(*entries):
            self.vm.uc.mem_write(LEFT, b''.join(struct.pack('<II', *e) for e in entries))
            return self.call('_availability_version_check', len(entries), LEFT)
        old = (1, 13 << 16)
        new = (1, 14 << 16)
        self.assertEqual(parser().parse_args(['run', 'demo']).guest_macos, '13.0')
        self.assertEqual(self.call('_availability_version_check', 0, 0), 1)
        self.assertEqual(available(old), 1)
        self.assertEqual(available((1, (13 << 16) | 1)), 0)
        self.assertEqual(available((6, 26 << 16), new), 0)
        self.assertEqual(available((2, 26 << 16)), 1)
        self.assertEqual(available(old, new), 1)
        self.assertEqual(available(new, old), 0)
        self.system.macos_version = (14, 0, 0)
        self.assertEqual(available((2, 26 << 16), new), 1)
        self.assertEqual(available((1, (14 << 16) | 0x100)), 0)
        self.assertEqual(self.call('_availability_version_check', (1 << 32)+1, LEFT), 0)
        for count, ptr in ((1, 0), (65, LEFT), (2, (1 << 64)-8)):
            with self.assertRaisesRegex(ValueError, 'version table'):
                self.call('_availability_version_check', count, ptr)

    def test_process_info_matches_sysctl(self):
        from appkit import AppKit
        from unicorn.arm64_const import UC_ARM64_REG_X8 as X8
        vm = self.vm
        vm.abi = self.system
        vm.objects = {1: ['NSProcessInfo', {}, 1]}
        kit = AppKit.__new__(AppKit)
        kit.vm, kit.nsstring = vm, lambda value, auto: value
        vm.uc.reg_write(X8, RIGHT)
        self.system.put(LEFT, '3q', 14, 0, 0)
        vm.uc.mem_write(LEFT+32, b'kern.osproductversion\0')
        for major in (13, 14):
            self.system.macos_version = (major, 0, 0)
            self.assertEqual(kit.message(1, 'operatingSystemVersion'), 0)
            self.assertEqual(struct.unpack('<3q', vm.uc.mem_read(RIGHT, 24)), (major, 0, 0))
            self.assertEqual(kit.message(1, 'isOperatingSystemAtLeastVersion:', LEFT), int(major >= 14))
            self.assertTrue(kit.message(1, 'operatingSystemVersionString').startswith(f'Version {major}.0 '))
            self.system.put(RIGHT+32, 'Q', 8)
            self.assertEqual(self.call('sysctlbyname', LEFT+32, RIGHT, RIGHT+32, 0, 0), 0)
            self.assertEqual(vm.text(RIGHT), f'{major}.0')
            self.assertEqual(self.system.get(RIGHT+32), 5)

    def test_integer_scan_stack_and_failures(self):
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        vm = self.vm
        vm.uc.reg_write(SP, RIGHT)
        self.system.put(RIGHT, 'QQQ', RIGHT+32, RIGHT+36, RIGHT+40)
        def scan(data, fmt=b'%d.%d.%d'):
            vm.uc.mem_write(LEFT, data+b'\0')
            vm.uc.mem_write(LEFT+256, fmt+b'\0')
            return self.call('sscanf', LEFT, LEFT+256)
        self.assertEqual(scan(b' 14.01.2 rc'), 3)
        self.assertEqual(struct.unpack('<iii', vm.uc.mem_read(RIGHT+32, 12)), (14, 1, 2))
        self.assertEqual(scan(b'15.4'), 2)
        self.assertEqual(scan(b'Ver -2 8 0xf%', b'Ver %d %u %x%%'), 3)
        self.assertEqual(struct.unpack('<iii', vm.uc.mem_read(RIGHT+32, 12)), (-2, 8, 15))
        self.assertEqual(scan(b'none'), 0)
        self.assertEqual(scan(b''), -1)
        for fmt in (b'%n', b'%s%n', b'%d%d%f', b'%', b'%llld'):
            with self.assertRaisesRegex(ValueError, 'sscanf'):
                scan(b'2 3 4', fmt)
        self.assertEqual(struct.unpack('<iii', vm.uc.mem_read(RIGHT+32, 12)), (-2, 8, 15))
        self.assertEqual(scan(b'-12500478001', b'%ld'), 1)
        self.assertEqual(struct.unpack('<q', vm.uc.mem_read(RIGHT+32, 8))[0], -12500478001)
        self.assertEqual(scan(b'70000', b'%zu'), 1)
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(RIGHT+32, 8))[0], 70000)
        self.assertEqual(scan(b'  abcdef g', b'%3s%s%c'), 3)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT+32, 9)), b'abc\0def\0 ')
        self.system.put(RIGHT, 'Q', 0)
        with self.assertRaisesRegex(ValueError, 'destination'):
            scan(b'2')

    def test_stream_rewind_and_assert(self):
        import io
        self.vm.stdout_file = 88
        self.system.stderr = 89
        stream = io.BytesIO(b'Q')
        stream.read()
        self.system.streams[1] = [stream, False, '', True]
        self.assertEqual(self.call('rewind', 1, 40, 1), 0)
        self.assertEqual(self.call('feof', 1), 0)
        self.assertEqual(stream.read(), b'Q')
        with self.assertRaisesRegex(RuntimeError, '^guest assertion failed$'):
            self.call('__assert_rtn', 1, 2, 3, 4)


class ScanTests(unittest.TestCase):
    def setUp(self):
        names = ('strcspn', 'strspn', 'strtol', 'strtoll', 'strtoul', 'strtoull', 'strtoll_l',
                 'strtoull_l', 'atoi', 'atol', 'atoll', 'strlen', 'strcmp', 'memchr', 'strchr',
                 'strtod', 'strtod_l', 'strtold', 'strtold_l', '__error', 'sscanf')
        self.fast, self.ref = [Guest(False, timed=True, symbols=names) for _ in range(2)]
        for vm in (self.fast, self.ref):
            vm.extension.threads = SimpleNamespace(current=SimpleNamespace(errno=RIGHT+32), slice_end=float('inf'))
            vm.extension.put = SwiftABI.put.__get__(vm)
            vm.abi = vm.callbacks = SimpleNamespace(functions=set(), deallocators=[])
            vm.audio = vm.foundation = None
        _install_scanners(self.fast, self.fast.stubs)

    def check(self, name, raw, charset=None, base=10, end=True):
        def call(vm):
            at = LEFT+4095-len(raw)
            vm.uc.mem_write(at, raw+b'\0')
            vm.uc.mem_write(RIGHT, bytes(64))
            if charset is not None:
                arg = RIGHT+4095-len(charset)
                vm.uc.mem_write(arg, charset+b'\0')
            else:
                arg = RIGHT if end else 0
            vm.uc.reg_write_batch([(X0, at), (X0+1, arg), (X0+2, base), (LR, RETURN)])
            vm.uc.emu_start(vm.stubs['_'+name], RETURN, count=100000)
            self.assertEqual(vm.uc.reg_read(PC), RETURN)
            self.assertEqual(vm.uc.reg_read(LR), RETURN)
            return vm.uc.reg_read(X0), bytes(vm.uc.mem_read(RIGHT, 40))
        result = call(self.fast)
        self.assertEqual(result, call(self.ref), (name, raw[:32], charset, base, end))
        return result[0]

    def test_decimal_fast_path_preserves_result_bits_endptr_and_errno(self):
        from unicorn.arm64_const import UC_ARM64_REG_D0 as D0, UC_ARM64_REG_FPSR as FPSR
        from unicorn.arm64_const import UC_ARM64_REG_FPCR as FPCR
        import random
        rng = random.Random(2393)
        fast = [b'0', b'1', b'+94.', b'-0', b'-0.0000', b'0.00000000000001', b'999999999999999']
        for _ in range(128):
            digits = str(rng.randrange(10**15))
            dot = rng.randrange(1, len(digits)+1)
            fast.append((rng.choice(['-', '', '+'])+digits[:dot]+'.'+digits[dot:]).encode())
        slow = [b'', b'+', b'.', b'1e-3', b'.5', b'-12.8abc', b' 42', b'0x1.5p3', b'1.2.3', b'inf',
                b'-NaN', b'1234567890123456', b'0.123456789012345', b'1e999', b'1e-999']

        def call(vm, name, data, end):
            p = LEFT + 4095-len(data)
            vm.uc.mem_write(p, data+b'\0')
            vm.uc.mem_write(RIGHT, b'\x55'*36)
            vm.uc.reg_write(FPSR, 2)
            vm.compare('_'+name, p, end, 0)
            return vm.uc.reg_read(D0), bytes(vm.uc.mem_read(RIGHT, 36)), vm.uc.reg_read(FPSR)

        for name in ('strtod', 'strtod_l', 'strtold', 'strtold_l'):
            for data in fast + slow:
                for end in (0, RIGHT):
                    self.assertEqual(call(self.fast, name, data, end), call(self.ref, name, data, end), data)
            self.assertEqual(self.fast.events[name], 2*len(slow))
            self.fast.uc.reg_write(FPCR, 1 << 22)
            self.assertEqual(call(self.fast, name, b'0.1', RIGHT), call(self.ref, name, b'0.1', RIGHT))
            self.fast.uc.reg_write(FPCR, 0)
            self.assertEqual(self.fast.events[name], 2*len(slow)+1)

    def test_errno_tracks_current_published_thread(self):
        from unicorn.arm64_const import UC_ARM64_REG_TPIDRRO_EL0 as TPIDRRO
        vm = self.fast
        self.assertEqual(vm.compare('___error', 0, 0, 0), RIGHT+32)
        for slot, ptr in ((LEFT, RIGHT+64), (LEFT+64, RIGHT+128), (LEFT, RIGHT+64)):
            vm.uc.mem_write(slot+8, struct.pack('<Q', ptr))
            vm.uc.reg_write(TPIDRRO, slot)
            self.assertEqual(vm.compare('___error', 0, 0, 0), ptr)
        self.assertEqual(vm.events['__error'], 1)

    def test_word_scan_matches_checked_guest_service(self):
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        import random
        def scan(vm, fmt, data):
            # Each input ends on a page boundary. Initialize each destination
            # with nonzero bytes to detect any extra writes or missing NUL.
            vm.uc.reg_write(SP, RIGHT)
            vm.uc.mem_write(RIGHT, struct.pack('<9Q', *(RIGHT+128+i*256 for i in range(9))))
            vm.uc.mem_write(RIGHT+128, b'\x87'*(9*256))
            vm.uc.mem_write(RIGHT+4095-len(fmt), fmt+b'\0')
            vm.uc.mem_write(LEFT+4095-len(data), data+b'\0')
            result = vm.compare('_sscanf', LEFT+4095-len(data), RIGHT+4095-len(fmt), 0)
            return result, bytes(vm.uc.mem_read(RIGHT+128, 9*256))

        def compare(fmt, data):
            self.assertEqual(scan(self.fast, fmt, data), scan(self.ref, fmt, data), (fmt, data))

        rng = random.Random(1823)
        for n in range(1, 8):
            for tail in (False, True):
                fmt = b' '.join([b'%s']*n + [b'%c']*tail)
                for data in [b'', b'abc', b' \r\n\t\v\f', b'-0.8 2 0.5', b'x'*255,
                             b' a \t  b\r1\n5\v6\n abc def 7.5 extra']:
                    compare(fmt, data)
                for _ in range(12):
                    data = bytes(rng.choice(b' \v\f\t\n\r12a.A-z\xff') for _ in range(rng.randrange(256)))
                    compare(fmt, data)
        self.assertEqual(self.fast.events['sscanf'], 0)
        for fmt, data in ((b'%s %s', b'x'*256), (b'%s%s', b'one two'), (b'%s %3s', b'a bcde'),
                          (b'%c', b' abc'), (b'%s%c', b'ab c'), (b'%s %d', b'abc 123')):
            compare(fmt, data)
        self.assertEqual(self.fast.events['sscanf'], 6)

    def test_memchr_early_result_and_full_size_limit(self):
        vm = self.fast
        vm.uc.mem_write(LEFT, b'a'*255+b'b'+b'c'*3840)
        self.assertEqual(vm.compare('_memchr', LEFT, ord('b'), 4096), LEFT+255)
        self.assertEqual(vm.events['memchr'], 0)
        self.assertEqual(vm.compare('_memchr', LEFT, ord('c'), 4096), LEFT+256)
        self.assertEqual(vm.events['memchr'], 1)
        with self.assertRaisesRegex(ValueError, 'oversized memchr'):
            vm.compare('_memchr', LEFT, ord('a'), (64 << 20)+1)

    def test_search_length_and_unsigned_comparison(self):
        import random
        rng = random.Random(901)
        # Terminate each input in the final accessible byte of its page.
        for size in (0, 1, 3, 64, 254, 255, 256, 257, 750, 4095):
            raw = bytes(rng.randrange(1, 256) for _ in range(size))
            self.assertEqual(self.check('strlen', raw), size)
            self.assertEqual(self.check('strcmp', raw, raw), 0)
            if size:
                self.assertEqual(self.check('strcmp', raw, raw[:-1]), 1)
                self.assertEqual(self.check('strcmp', raw[:-1], raw), (1 << 64)-1)
            for needle in (0, 1, 0xff, 0xffffffffffffffff, 0xabcd000180):
                for n in (size, size+1):
                    at = LEFT + 4095 - size
                    found = (raw + b'\0')[:n].find(bytes([needle & 255]))
                    expected = at + found if found >= 0 else 0
                    for vm in (self.fast, self.ref):
                        vm.uc.mem_write(at, raw + b'\0')
                        self.assertEqual(vm.compare('_memchr', at, needle, n), expected)
                        if n == size+1:
                            self.assertEqual(vm.compare('_strchr', at, needle, 0), expected)
        self.assertEqual(self.fast.compare('_memchr', 0, 11, 0), 0)
        self.assertEqual(self.check('strcmp', b'\xff', b'\x7f'), 1)
        self.assertEqual(self.check('strcmp', b'a'*260+b'\xfe', b'a'*260+b'\xff'), (1 << 64)-1)
        for name in ('strlen', 'memchr', 'strcmp', 'strchr'):
            self.assertGreater(self.fast.events[name], 0)
            self.assertLess(self.fast.events[name], self.ref.events[name])

    def test_short_set_scans_and_fallback(self):
        import random
        rng = random.Random(132)
        for name in ('strspn', 'strcspn'):
            self.assertEqual(self.check(name, b'', b''), 0)
            for n in (1, 4, 255, 256, 257, 1024):
                for k in (0, 1, 2, 14, 15, 16, 17, 32):
                    self.check(name, rng.randbytes(n), rng.randbytes(k))
            self.assertGreater(self.fast.events[name], 0)
            self.assertLess(self.fast.events[name], self.ref.events[name])
        self.assertEqual(self.check('strspn', b'\xff\xfe!', b'\xfe\xff'), 2)
        self.assertEqual(self.check('strcspn', b'\xff\xfe!', b'!'), 2)
        self.assertEqual(self.check('strspn', b'x'*260, b'x'), 260)
        self.assertEqual(self.check('strcspn', b'y'*260, b'xyz'), 0)

    def test_decimal_and_base_overflow_fallback(self):
        for name in ('strtol', 'strtoll', 'strtoul', 'strtoull', 'strtoll_l', 'strtoull_l'):
            for token in (b'0', b'-0', b'12/', b'-1467', b'+2', b'-3!', b'0x123', b' -2', b'009',
                          b'--1', b'999999999999999999', b'18446744073709551615', b'-9223372036854775809'):
                for base in (0, 10, 16):
                    for end in (True, False):
                        self.check(name, token, base=base, end=end)
            self.assertGreater(self.fast.events[name], 0)
            self.assertLess(self.fast.events[name], self.ref.events[name])

    def test_atoi_family_ignores_end_and_base_registers(self):
        import random
        rng = random.Random(377)
        for name in ('atoi', 'atol', 'atoll'):
            for s in [b'0', b'-0', b'00009', b'+2147483647?', b'2147483648', b'-2147483649',
                      b'-3114/13', b'123456789012345678!']:
                self.check(name, s, base=0)
            self.assertEqual(self.fast.events[name], 0)
            for _ in range(100):
                self.check(name, str(rng.randint(-10**17, 10**17)).encode()+b'/', base=0xdeadbeef)
            self.assertEqual(self.fast.events[name], 0)
            for s in [b'', b'-', b'\t 8', b'9223372036854775807', b'-9223372036854775809', b'  -7']:
                self.check(name, s, base=8)
            self.assertGreater(self.fast.events[name], 0)


class MathTests(unittest.TestCase):
    def test_ieee_domain_and_range_results(self):
        import math
        from runtime import LIBM
        from unicorn.arm64_const import UC_ARM64_REG_D0 as D0
        cases = [('logf', 0., 0., -math.inf), ('log1p', -1., 0., -math.inf),
                 ('pow', -0., -3., -math.inf), ('powf', -2., 0.5, math.nan),
                 ('sqrt', -1., 0., math.nan), ('sinf', math.inf, 0., math.nan),
                 ('expf', 100., 0., math.inf), ('exp', 1000., 0., math.inf),
                 ('__exp10f', 1000., 0., math.inf), ('atanhf', -1., 0., -math.inf),
                 ('fmodf', 1., 0., math.nan), ('sinh', -1000., 0., -math.inf)]
        vm = Guest(False, timed=True, symbols=tuple(LIBM))
        vm.audio = None
        vm.callbacks = SimpleNamespace(functions=set(), deallocators=[])
        vm.extension.threads = SimpleNamespace(slice_end=float('inf'))
        for name, a, b, expected in cases:
            fmt, reg = ('<f', S0) if name.endswith('f') else ('<d', D0)
            for fast in (False, True):
                with self.subTest(name=name, fast=fast):
                    for i, value in enumerate((a, b)):
                        vm.uc.reg_write(reg+i, int.from_bytes(struct.pack(fmt, value), 'little'))
                    if fast:
                        vm.uc.reg_write(LR, RETURN)
                        vm.uc.emu_start(vm.stubs['_'+name], RETURN, count=12)
                    else:
                        vm.service(name, 0, 0, 0, 0)
                    result, = struct.unpack(fmt, vm.uc.reg_read(reg).to_bytes(struct.calcsize(fmt), 'little'))
                    if math.isnan(expected):
                        self.assertTrue(math.isnan(result))
                    else:
                        self.assertEqual(result, expected)

    def test_scalar_call_gate(self):
        from runtime import LIBM
        from unicorn.arm64_const import UC_ARM64_REG_Q0 as Q0, UC_ARM64_REG_D0 as D0
        vm = Guest(False, timed=True, symbols=tuple(LIBM))
        vm.audio = None
        vm.callbacks = SimpleNamespace(functions=set(), deallocators=[])
        vm.extension.threads = SimpleNamespace(slice_end=float('inf'))
        for name in LIBM:
            is_float = name.endswith('f') and name != 'erf'
            fmt, reg = ('<f', S0) if is_float else ('<d', D0)
            for value in (0.5, 1.0, 0.125):
                a = 1 + value if name.startswith('acosh') else (0.99 if value == 1 and name.startswith('atanh') else value)
                for i, v in enumerate((a, -0.375)):
                    vm.uc.reg_write(Q0+i, (1 << 128)-1)
                    vm.uc.reg_write(reg+i, int.from_bytes(struct.pack(fmt, v), 'little'))
                initial = vm.uc.reg_read(Q0)
                before = vm.uc.reg_read(Q0+1)
                vm.service(name, 0, 0, 0, 0)
                reference = vm.uc.reg_read(Q0)
                vm.uc.reg_write(Q0, initial)
                vm.uc.reg_write(LR, RETURN)
                vm.uc.emu_start(vm.stubs['_'+name], RETURN, count=12)
                self.assertEqual(vm.uc.reg_read(Q0), reference, name)
                self.assertEqual(vm.uc.reg_read(Q0+1), before, name)
            self.assertEqual(vm.events[name], 3)

    def test_native_math_matches_reference_registers(self):
        import ctypes
        import math
        import random
        from runtime import LIBM
        from unicorn.arm64_const import UC_ARM64_REG_Q0 as Q0
        rng = random.Random(231)
        vm = Guest(False, timed=True, native=True, symbols=tuple(LIBM))
        vm.extension.threads = SimpleNamespace(current=SimpleNamespace(pending_return=0),
                                               slice_end=float('inf'))
        vm.uc.reg_write(LR, RETURN)
        vm.uc.reg_write(X0, 0x12345678)
        vm.uc.reg_write(FPSR, 0x10)
        vm.native_gate.refresh()
        attempts = 0
        edges = [0., -0., 1., -1., 0.25, 1.125, -1.25, 1.e-37, 1.e-44, 1.e34,
                 1.e-301, 1.e301, -1000., 1000., math.inf, -math.inf, math.nan]
        for name in LIBM:
            single, binary = math_abi.parameters(name)
            width = 4 if single else 8
            pack = '<f' if single else '<d'
            values = edges + [rng.uniform(-4., 4.) for _ in range(64)]
            for i, a in enumerate(values):
                b = values[(i*5+3) % len(values)] if binary else -0.5
                for j, v in enumerate((a, b)):
                    if single:
                        v = ctypes.c_float(v).value
                    bits = struct.pack(pack, v) + bytes([0xa5+j]) * (16-width)
                    vm.uc.reg_write(Q0+j, int.from_bytes(bits, 'little'))
                before = (vm.uc.reg_read(Q0), vm.uc.reg_read(Q0+1))
                vm.scalar_math.run(name)
                reference = vm.uc.reg_read(Q0)
                vm.uc.reg_write(Q0, before[0])
                vm.uc.emu_start(vm.stubs['_'+name], RETURN, count=12)
                self.assertEqual(vm.uc.reg_read(Q0), reference, (name, i))
                self.assertEqual(vm.uc.reg_read(Q0+1), before[1])
                self.assertEqual(vm.uc.reg_read(PC), RETURN)
                self.assertEqual(vm.uc.reg_read(X0), 0x12345678)
                self.assertEqual(vm.uc.reg_read(FPSR), 0x10)
                attempts += 1
        vm.native_gate.collect()
        self.assertGreater(vm.native_gate.math_calls, attempts//2)
        self.assertLess(vm.native_gate.math_calls, attempts)
        self.assertEqual(sum(vm.events[n] for n in LIBM), attempts)
        self.assertFalse({'hypot', 'hypotf', '__exp10'} & {name for name, _ in vm.native_gate.slots})

    def test_timebase_and_clocks(self):
        import time
        vm = Guest(False)
        def invoke(name, *args):
            return vm.extension.call(name, *args, *([0]*(8-len(args))))
        self.assertEqual(invoke('mach_timebase_info', LEFT), 0)
        self.assertEqual(bytes(vm.uc.mem_read(LEFT, 8)), struct.pack('<II', 1, 1))
        start = invoke('mach_absolute_time')
        self.assertLessEqual(start, invoke('clock_gettime_nsec_np', 6))
        self.assertGreaterEqual(invoke('clock'), 0)
        self.assertEqual(invoke('clock_gettime', 6, LEFT), 0)
        sec, ns = struct.unpack('<qq', vm.uc.mem_read(LEFT, 16))
        self.assertLessEqual(start, sec*10**9 + ns)
        self.assertLessEqual(sec*10**9 + ns, invoke('mach_continuous_time'))
        self.assertEqual(invoke('clock_getres', 6, LEFT), 0)
        sec, ns = struct.unpack('<qq', vm.uc.mem_read(LEFT, 16))
        self.assertEqual(sec, 0)
        self.assertTrue(0 < ns < 1_000_000)
        self.assertEqual(invoke('clock_gettime', 0, LEFT), 0)
        sec, ns = struct.unpack('<qq', vm.uc.mem_read(LEFT, 16))
        self.assertLess(abs(sec*10**9 + ns - time.time_ns()), 2*10**9)

    def test_float_conversion_cursor(self):
        from unicorn.arm64_const import UC_ARM64_REG_D0 as D0
        vm = Guest(False)
        vm.extension.put = SwiftABI.put.__get__(vm)
        vm.extension.threads = SimpleNamespace(current=SimpleNamespace(errno=RIGHT+16))
        for token, n, expected in ((b' -2.5e+1!test', 8, -25.0), (b'0x1.ap+2 rest', 8, 6.5),
                                    (b'+.E+03', 0, 0.0), (b'1.23e+?', 4, 1.23),
                                    (b'1e400', 5, float('inf'))):
            vm.uc.mem_write(LEFT, token+b'\0')
            self.assertIsNone(posix_abi._floating(vm.extension, 'strtod', LEFT, RIGHT))
            self.assertEqual(vm.extension.get(RIGHT), LEFT+n)
            self.assertEqual(struct.unpack('<d', vm.uc.reg_read(D0).to_bytes(8, 'little'))[0], expected)
        self.assertEqual(vm.extension.get(RIGHT+16, 'I'), 34)

    def test_no_host_network(self):
        vm = Guest(False)
        vm.extension.put = SwiftABI.put.__get__(vm)
        vm.extension.threads = SimpleNamespace(current=SimpleNamespace(errno=RIGHT+16))
        self.assertEqual(vm.extension.call('socket', 2, 1, 6, 0, 0, 0, 0, 0), -1)
        self.assertEqual(vm.extension.get(RIGHT+16, 'I'), 47)
        vm.uc.mem_write(RIGHT, b'X'*8)
        self.assertEqual(vm.extension.call('getaddrinfo', LEFT, 0, 0, RIGHT, 0, 0, 0, 0), 2)
        self.assertEqual(vm.extension.get(RIGHT), 0)

    def test_integer_exponents(self):
        vm = Guest(False)
        for value, exponent, expected in [(2.0, -1, 0.5), (-3.0, 3, -27.0), (3.0, 0, 1.0),
                                          (-0.0, -3, -float('inf')), (-1.0, -(1 << 31), 1.0)]:
            vm.uc.reg_write(S0, int.from_bytes(struct.pack('<f', value), 'little'))
            math_abi.call(vm, '__powisf2', exponent & 0xffffffff)
            bits = vm.uc.reg_read(S0).to_bytes(4, 'little')
            self.assertEqual(struct.unpack('<f', bits)[0], expected)

    def test_darwin_fenv_objects(self):
        vm = Guest(False)
        cursor = LEFT

        def store(data):
            nonlocal cursor
            addr = cursor
            cursor += (len(data)+7) & ~7
            vm.uc.mem_write(addr, data)
            return addr

        vm.bytes = store
        vm.extension.bind(vm.stubs)
        for symbol, control in (('__FE_DFL_ENV', 0), ('__FE_DFL_DISABLE_DENORMS_ENV', 1 << 24)):
            vm.uc.reg_write(FPCR, 1 << 22)
            vm.uc.reg_write(FPSR, 0x08000003)
            self.assertEqual(math_abi.call(vm, 'fesetenv', vm.stubs[symbol]), 0)
            self.assertEqual(vm.uc.reg_read(FPSR), 0)
            self.assertEqual(vm.uc.reg_read(FPCR), control)
            self.assertEqual(math_abi.call(vm, 'fegetenv', RIGHT), 0)
            self.assertEqual(vm.uc.mem_read(RIGHT, 16), struct.pack('<QQ', 0, control))

    def test_fp_state(self):
        vm = Guest(False)
        vm.uc.reg_write(FPCR, 0x01000000)
        vm.uc.reg_write(FPSR, 0x08000003)
        math_abi.call(vm, 'fegetenv', LEFT)
        self.assertEqual(struct.unpack('<QQ', vm.uc.mem_read(LEFT, 16)), (0x08000003, 0x01000000))
        math_abi.call(vm, 'feclearexcept', 0xffffffff)
        self.assertEqual(vm.uc.reg_read(FPSR), 0x08000000)
        self.assertEqual(math_abi.call(vm, 'fetestexcept', 0xffffffff), 0)
        vm.uc.reg_write(FPCR, 0)
        math_abi.call(vm, 'fesetenv', LEFT)
        self.assertEqual(math_abi.call(vm, 'fetestexcept', 0xffffffff), 3)
        self.assertEqual(vm.uc.reg_read(FPCR), 0x01000000)


class BenchmarkTests(unittest.TestCase):
    def test_frame_profile_checks_all_three_sample_classes(self):
        rows = [dict(offset=n, samples=4, unmapped=3, jitSamples=2, dropped=0,
                     elapsedSeconds=n+0.5, guestBlockVisits=(n+1)*4*4096) for n in (0, 1)]
        proc = dict(blockProfile=dict(samples=8, unmapped=6, jitSamples=4, dropped=0), guestBlockVisits=8*4096)
        check_frame_profile(proc, rows, (1,), [1.5])
        for change in (dict(jitSamples=3), dict(jitSamples=1), dict(jitSamples=False),
                       dict(unmapped=2), dict(samples=3), dict(dropped=1), dict(offset=2),
                       dict(elapsedSeconds=1.6), dict(guestBlockVisits=4*4096), dict(address=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_frame_profile(proc, [rows[0], dict(rows[1], **change)], (1,), [1.5])
        with self.assertRaises(ValueError):
            check_frame_profile(proc, rows[1:], (1,), [1.5])

    def test_jit_samples_are_a_subset_of_non_image_observations(self):
        def item(n, jit):
            return dict(samples=n, unmapped=n, jitSamples=jit, dropped=0, hotspots=[], intervalMilliseconds=10)

        mark = dict(guestBlockVisits=3*4096, blockProfile=item(3, 2))
        doc = dict(guestBlockVisits=4*4096, guestJitMaps=1, checkpoints=[mark],
                   blockProfile=dict(item(4, 3), checkpointCapacity=524288))
        check_profile(doc, [])
        with self.assertRaises(ValueError):
            check_profile(dict(doc, guestJitMaps=0), [])
        for count in (1, 4, 5, True, -1, 2.5):
            with self.assertRaises(ValueError):
                check_profile(dict(doc, blockProfile=dict(doc['blockProfile'], jitSamples=count)), [])
        with self.assertRaises(ValueError):
            check_profile(dict(doc, checkpoints=[dict(mark, blockProfile=item(3, 4))]), [])

    def test_bounded_executable_block_profiles(self):
        images = [SimpleNamespace(base=256, segments=[SimpleNamespace(address=260, size=8, prot=5),
                                                     SimpleNamespace(address=268, size=8, prot=3)])]
        x = dict(image=0, offset=4, samples=1)
        def profile(n):
            return dict(samples=n, unmapped=0, dropped=0, hotspots=[dict(x, samples=n)], intervalMilliseconds=10)
        marks = [dict(bytes=i, dispatches=i-1, guestBlockVisits=i*4096, blockProfile=profile(1))
                 for i in range(1, 4)]
        proc = dict(guestBlockVisits=4*4096, checkpoints=marks, blockProfile=profile(4))
        check_profile(proc, images)
        # A full interval can drop a sample and recover on the next line.
        limit = 524288
        checkpoint = dict(guestBlockVisits=(limit+1)*4096, blockProfile=dict(profile(limit), dropped=1))
        recovered = dict(guestBlockVisits=(limit+2)*4096, checkpoints=[checkpoint],
                         blockProfile=dict(profile(limit+1), dropped=1, checkpointCapacity=limit))
        check_profile(recovered, images)
        for invalid in [dict(profile(limit+1), dropped=1), dict(profile(limit+1), dropped=1, checkpointCapacity=0),
                        dict(profile(limit+1), dropped=2, checkpointCapacity=limit),
                        dict(profile(2*limit+1), dropped=1, checkpointCapacity=limit)]:
            with self.assertRaises(ValueError):
                check_profile(dict(recovered, blockProfile=invalid, guestBlockVisits=3*limit*4096), images)
        data = dict(check=dict(stageOffsets=[1, 3], stages=[dict(workload='check', dispatches=2)]),
                    execution=dict(processes=[{}, proc]))
        self.assertEqual(workload_profiles(data), [dict(workload='check', samples=2, unmapped=0, dropped=0,
                                                        hotspots=[((0, 4), 2)])])
        for error in [dict(samples=6), dict(dropped=1), dict(hotspots=[x, x]), dict(unmapped=1),
                      dict(hotspots=[dict(x, offset=n) for n in (0, 12, 16, 20)]),
                      dict(hotspots=[dict(x, image=1, samples=4)]), dict(hotspots=[dict(x, offset=6, samples=4)]),
                      dict(hotspots=[dict(x, offset=12, samples=4)])]:
            with self.assertRaises(ValueError):
                check_profile(dict(proc, blockProfile=dict(profile(4), **error)), images)
        with self.assertRaises(ValueError):
            check_profile(dict(proc, blockProfile=profile(2)), images)
        for mark in marks:
            mark['blockProfile']['cpuSamples'] = dict(highest=1, other=0, unknown=0)
        proc['blockProfile']['cpuSamples'] = dict(highest=3, other=1, unknown=0)
        check_profile(proc, images)
        self.assertEqual(workload_profiles(data)[0]['cpuSamples'], dict(highest=2, other=0, unknown=0))
        for error in [dict(highest=2, other=2), dict(highest=4), dict(other=True), dict(cpu=9)]:
            with self.assertRaises(ValueError):
                check_profile(dict(proc, blockProfile=dict(profile(4), cpuSamples=dict(
                    proc['blockProfile']['cpuSamples'], **error))), images)

    def test_import_bridge_report(self):
        check_imports(dict(processes=[{}, {}]))
        slow = dict(nativeImports=False, nativeMathCalls=0, nativeAllocatorCalls=0)
        fast = dict(nativeImports=True, nativeMathCalls=6, nativeAllocatorCalls=8)
        check_imports(dict(processes=[slow, slow]))
        record = dict(processes=[fast, fast], nativeImportsSha256='a'*64)
        check_imports(record)
        check_imports(dict(record, processes=[dict(fast, nativeObjCCalls=30)]))
        check_imports(dict(record, processes=[dict(fast, nativeObjCCalls=30, batchedIndirectDraws=29)]))
        check_imports(dict(record, processes=[dict(fast, nativeObjCCalls=30, nativeNilArcCalls=1, batchedIndirectDraws=29)]))
        combined = dict(fast, nativeObjCCalls=36, batchedIndirectDraws=12, nativeNilArcCalls=4,
                        nativeResourceCalls=19, nativeStrongStores=8, inlineImportCalls=27)
        check_imports(dict(record, processes=[combined]))
        counted = dict(combined, inlineLockCalls=9, inlineUnfairLockCalls=3, inlineMathCalls=5,
                       clockCalls=10, inlineClockCalls=7, inlineRWLockCalls=24, inlineThreadIdentityCalls=2)
        check_imports(dict(record, processes=[counted, counted]))
        with self.assertRaises(ValueError):
            check_imports(dict(record, processes=[counted, {k: v for k, v in counted.items()
                                                          if k != 'inlineClockCalls'}]))
        for change in (dict(inlineMathCalls=7), dict(inlineMathCalls=True), dict(inlineLockCalls=2),
                       dict(inlineUnfairLockCalls=-1), dict(inlineLockCalls=True),
                       dict(inlineRWLockCalls=-1), dict(inlineThreadIdentityCalls=True),
                       dict(inlineClockCalls=11), dict(inlineClockCalls=-1),
                       dict(inlineClockCalls=True), dict(clockCalls=None)):
            with self.assertRaises(ValueError):
                check_imports(dict(record, processes=[dict(counted, **change)]))
        with self.assertRaises(ValueError):
            check_imports(dict(record, processes=[dict(combined, inlineLockCalls=0)]))
        with self.assertRaises(ValueError):
            check_imports(dict(processes=[dict(slow, inlineLockCalls=1, inlineUnfairLockCalls=0)]))
        with self.assertRaises(ValueError):
            check_imports(dict(processes=[dict(slow, inlineRWLockCalls=0, inlineThreadIdentityCalls=1)]))
        with self.assertRaises(ValueError):
            check_imports(dict(record, processes=[dict(fast, inlineRWLockCalls=12)]))
        check_imports(dict(record, processes=[dict(combined, directAllocatorCalls=8, inlineAllocatorCalls=3)]))
        for change in (dict(directAllocatorCalls=4), dict(directAllocatorCalls=5, inlineAllocatorCalls=6),
                       dict(directAllocatorCalls=9, inlineAllocatorCalls=0),
                       dict(directAllocatorCalls=5, inlineAllocatorCalls=True)):
            with self.assertRaises(ValueError):
                check_imports(dict(record, processes=[dict(combined, **change)]))
        check_imports(dict(record, processes=[dict(combined, batchedComputeBindings=1, inlineImportCalls=28)]))
        mixed = dict(combined, nativeObjCCalls=41, batchedComputeBindings=1, batchedComputeDispatches=3,
                     batchedComputeBarriers=2, inlineImportCalls=30)
        check_imports(dict(record, processes=[mixed]))
        check_imports(dict(record, processes=[dict(mixed, nativeObjCCalls=43, batchedRenderBindings=2,
                                                  inlineImportCalls=32)]))
        check_imports(dict(record, processes=[dict(mixed, reusedBindingChecks=4)]))
        check_imports(dict(record, processes=[dict(mixed, nativeObjCCalls=43, batchedTextureQueries=2,
                                                  inlineImportCalls=32)]))
        check_imports(dict(record, processes=[dict(mixed, nativeObjCCalls=43, batchedAttachmentCalls=2,
                                                  inlineImportCalls=32)]))
        check_imports(dict(record, processes=[dict(mixed, nativeObjCCalls=43, batchedRenderStates=2,
                                                  inlineImportCalls=32, reusedBindingChecks=6)]))
        data = dict(mixed, inlineImportCalls=28, inlineStrongStores=8, inlineComputeDispatches=3,
                    inlineComputeBarriers=2)
        check_imports(dict(record, processes=[data]))
        for change in (dict(inlineStrongStores=9), dict(inlineComputeDispatches=4),
                       dict(inlineComputeBarriers=3), dict(inlineComputeBarriers=False),
                       dict(inlineImportCalls=29), dict(inlineComputeDispatches=-1)):
            with self.assertRaises(ValueError):
                check_imports(dict(record, processes=[dict(data, **change)]))
        with self.assertRaises(ValueError):
            check_imports(dict(record, processes=[dict(mixed, inlineStrongStores=0)]))
        for change in (dict(reusedBindingChecks=5), dict(reusedBindingChecks=-1), dict(reusedBindingChecks=True),
                       dict(batchedRenderBindings=1), dict(batchedRenderBindings=-1),
                       dict(batchedRenderStates=1), dict(batchedRenderStates=-1), dict(batchedRenderStates=True),
                       dict(batchedAttachmentCalls=1), dict(batchedAttachmentCalls=True),
                       dict(batchedAttachmentCalls=-1), dict(batchedTextureQueries=True),
                       dict(batchedTextureQueries=1), dict(batchedTextureQueries=-1),
                       dict(batchedComputeDispatches=4), dict(batchedComputeBarriers=True),
                       dict(inlineImportCalls=31), dict(batchedComputeDispatches=-1)):
            with self.assertRaises(ValueError):
                check_imports(dict(record, processes=[dict(mixed, **change)]))
        with self.assertRaises(ValueError):
            check_imports(dict(record, processes=[dict(combined, batchedComputeBarriers=1)]))
        for change in (dict(batchedComputeBindings=2), dict(batchedComputeBindings=True),
                       dict(batchedComputeBindings=1, inlineImportCalls=29)):
            with self.assertRaises(ValueError):
                check_imports(dict(record, processes=[dict(combined, **change)]))
        for change in (dict(nativeObjCCalls=34), dict(nativeResourceCalls=7), dict(inlineImportCalls=28),
                       dict(nativeStrongStores=True), dict(nativeResourceCalls=-1)):
            with self.assertRaises(ValueError):
                check_imports(dict(record, processes=[dict(combined, **change)]))
        check_imports(dict(record, processes=[dict(fast, nativeObjCCalls=30, nativeSwiftCalls=50)]))
        with self.assertRaises(ValueError):
            check_imports(dict(processes=[dict(slow, nativeObjCCalls=30)]))
        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp)/'bridge.dll'
            dll.write_bytes(b'test file')
            measured = dict(record, nativeImportsSha256=hashlib.sha256(dll.read_bytes()).hexdigest())
            check_imports(measured, dll)
            dll.write_bytes(b'changed file')
            with self.assertRaisesRegex(ValueError, 'bridge changed'):
                check_imports(measured, dll)
            with self.assertRaisesRegex(ValueError, 'not used'):
                check_imports(dict(processes=[slow, slow]), dll)
        for bad in (dict(processes=[slow, {}]), dict(processes=[fast]),
                    dict(processes=[dict(slow, nativeSwiftCalls=1)]),
                    dict(record, processes=[dict(fast, batchedIndirectDraws=1)]),
                    dict(record, processes=[dict(fast, nativeObjCCalls=2, nativeNilArcCalls=2, batchedIndirectDraws=1)]),
                    dict(record, processes=[dict(fast, nativeObjCCalls=1, nativeNilArcCalls=True)]),
                    dict(record, processes=[dict(fast, nativeNilArcCalls=0), fast]),
                    dict(record, processes=[dict(fast, nativeObjCCalls=2, batchedIndirectDraws=3)]),
                    dict(record, processes=[dict(fast, nativeObjCCalls=2, batchedIndirectDraws=True)]),
                    dict(record, processes=[dict(fast, nativeSwiftCalls=1), fast]),
                    dict(processes=[dict(slow, nativeMathCalls=1)]),
                    dict(record, nativeImportsSha256=None), dict(record, nativeImportsSha256='abc'),
                    dict(record, processes=[slow, fast]), dict(record, processes=[dict(fast, nativeMathCalls=True)]),
                    dict(record, processes=[dict(fast, nativeAllocatorCalls=-2)])):
            with self.assertRaises(ValueError):
                check_imports(bad)

    def setUp(self):
        self.version = '6.7.1'
        self.console = b'Metal GPU\n'
        self.worker = dict(parent=100, enteredMain=True, deviceEnumerations=1, device='GPU',
                           arm64Sha256=INPUTS[self.version]['geekbench_aarch64'], checkpoints=[],
                           dispatches=0, submissions=1, computePipelines=1, versionFallbacks=0,
                           pipelineFailures=0, mslRequests=1, acceptedLibraries=1, exitCode=0)
        parent = dict(pid=100, parent=None, arm64Sha256=PARENT[self.version], outputBytes=0,
                      enteredMain=True, forkRequests=1, execRequests=1, waits=1, childExitCodes=[0], exitCode=0)
        self.data = dict(backend='Vulkan', guestNetwork=False, status='guest-exited', exitCode=0,
                         processes=[parent, self.worker])
        for name in WORKLOADS[self.version]:
            self.console += b'  Running ' + name.encode() + b'\n'
            self.worker['checkpoints'].append(dict(bytes=len(self.console), dispatches=self.worker['dispatches']))
            self.worker['dispatches'] += 3

    def summary(self, suffix=b''):
        output = self.console + suffix
        self.worker['outputBytes'] = len(output)
        return summarize(self.version, self.data, output, True)

    def test_no_invented_score(self):
        self.assertEqual(self.summary()['outcome'], 'incomplete')
        result = self.summary(b'Uploading results\n')
        self.assertEqual(result['outcome'], 'workloads-complete-no-score')
        self.assertIsNone(result['score'])
        self.assertTrue(all(s['dispatches']==3 for s in result['stages']))

    def test_command_time_intervals(self):
        self.assertEqual(command_interval([]), (0, 0, 0, 0))
        self.assertEqual(command_interval([(1, 3, 5, 8), (7, 9, 12, 15)]), (1, 9, 5, 15))
        self.assertEqual(command_interval([(1, 3, 0, 0), (7, 9, 12, 15)]), (1, 9, 0, 0))
        self.assertEqual(command_interval([(1, 1, 2, 2)]), (1, 1, 2, 2))
        self.assertEqual(command_interval([(0, 1, 2, 1)]), (0, 0, 0, 0))

    def test_exact_timing_boundaries(self):
        end = b'Uploading results\n'
        marks = self.worker['checkpoints']
        marks.append(dict(bytes=len(self.console)+len(end), dispatches=24))
        for i, mark in enumerate(marks):
            mark.update(elapsedSeconds=i*2.5, backendSeconds=i*.5, sleepSeconds=i*.25, backendBatches=i*3,
                        computePipelines=i, linearTextures=0)
        self.worker.update({k: v for k, v in marks[-1].items() if k != 'bytes'})
        data = dict(check=self.summary(end), execution=self.data)
        rows = workload_timings(data)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[1], dict(workload='Face Detection', elapsedSeconds=2.5, backendSeconds=.5,
                                       sleepSeconds=.25, backendBatches=3, computePipelines=1, linearTextures=0))
        for key, value in [('elapsedSeconds', float('inf')), ('backendSeconds', 5.6), ('sleepSeconds', -1),
                           ('backendBatches', True), ('linearTextures', 1), ('dispatches', 2)]:
            old = marks[1][key]
            marks[1][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                workload_timings(data)
            marks[1][key] = old
        for i, mark in enumerate(marks):
            mark['guestBlockVisits'] = i * 100
        self.worker['guestBlockVisits'] = 900
        self.assertEqual(workload_timings(data)[4]['guestBlockVisits'], 100)
        for bad in (True, -1, 199, 1000):
            marks[3]['guestBlockVisits'] = bad
            with self.assertRaises(ValueError):
                workload_timings(data)
        marks[3]['guestBlockVisits'] = 300
        for i, mark in enumerate(marks):
            mark.update(gpuTimedBatches=2*i, gpuNanoseconds=47000*i)
        self.worker.update(gpuTimedBatches=marks[-1]['gpuTimedBatches'], gpuNanoseconds=marks[-1]['gpuNanoseconds'])
        row = workload_timings(data)[1]
        self.assertEqual((row['gpuTimedBatches'], row['gpuNanoseconds']), (2, 47000))
        for i, mark in enumerate(marks):
            mark.update(hostThreadNanoseconds=10000*i, allocatorImports=i*4,
                        reusedAllocationBytes=i*10, nativeMathCalls=i, nativeObjCCalls=i*2,
                        nativeAllocatorCalls=i*3)
        for k in ('hostThreadNanoseconds', 'allocatorImports', 'reusedAllocationBytes',
                  'nativeMathCalls', 'nativeObjCCalls', 'nativeAllocatorCalls'):
            self.worker[k] = marks[-1][k]
        row = workload_timings(data)[1]
        self.assertEqual((row['hostThreadNanoseconds'], row['allocatorImports'], row['nativeAllocatorCalls']),
                         (10000, 4, 3))
        for key, bad in [('hostThreadNanoseconds', 0), ('allocatorImports', 10), ('nativeMathCalls', True)]:
            before = marks[3][key]
            marks[3][key] = bad
            with self.assertRaises(ValueError):
                workload_timings(data)
            marks[3][key] = before
        for key, bad in [('gpuTimedBatches', 4), ('gpuTimedBatches', 8), ('gpuNanoseconds', 1),
                         ('gpuNanoseconds', 141000.), ('gpuNanoseconds', None)]:
            before = marks[3][key]
            marks[3][key] = bad
            with self.assertRaises(ValueError):
                workload_timings(data)
            marks[3][key] = before
        offsets = data['check'].pop('stageOffsets')
        self.assertEqual(workload_timings(data), [])
        for bad in (offsets[:-1], [False]+offsets[1:], list(reversed(offsets))):
            data['check']['stageOffsets'] = bad
            with self.assertRaises(ValueError):
                workload_timings(data)

    def test_incomplete_cannot_score(self):
        self.worker['dispatches'] -= 3
        self.assertEqual(self.summary(b'Metal Score 123\n')['outcome'], 'incomplete')
        self.assertIsNone(self.summary(b'Metal Score 123\n')['score'])

    def test_offline_is_distinct_from_a_guest_failure(self):
        self.worker['deniedNetworkCalls'] = 1
        self.assertEqual(self.summary(b'Uploading results\n')['outcome'], 'workloads-complete-offline')
        self.data['status'] = 'blocked'
        self.assertEqual(self.summary(b'Uploading results\n')['outcome'], 'workloads-complete-no-score')
        result = self.summary(b'Running confidential-text\nUploading results\n')
        self.assertEqual(result['outcome'], 'incomplete')
        self.assertNotIn('confidential', str(result))

    def test_counts_require_a_clean_worker_for_score(self):
        self.worker['exitCode'] = 1
        self.assertIsNone(self.summary(b'Metal Score 123\n')['score'])

    def test_early_stop_sanitized_and_incomplete(self):
        self.data.update(status='blocked', stop=dict(kind='GuestTimeout'), processes=[])
        result = self.summary(b'private\n')
        self.assertEqual(result['outcome'], 'incomplete')
        self.assertIsNone(result['score'])
        self.assertFalse(result['exitPropagated'])
        self.assertNotIn('private', str(result))
        self.data['status'] = 'guest-exited'
        with self.assertRaises(ValueError):
            self.summary()

    def test_reordered_workload_lines_fail_closed(self):
        self.console = self.console.replace(b'Running Face Detection', b'Running Edge Detection', 1)
        idx = self.console.rfind(b'Running Edge Detection')
        self.console = self.console[:idx] + self.console[idx:].replace(
            b'Running Edge Detection', b'Running Face Detection')
        self.assertEqual(self.summary(b'Uploading results\n')['outcome'], 'incomplete')

    def test_nonzero_exit_is_preserved(self):
        self.data['exitCode'] = self.data['processes'][0]['exitCode'] = self.worker['exitCode'] = 255
        self.data['processes'][0]['childExitCodes'] = [255]
        self.worker['deniedNetworkCalls'] = 1
        result = self.summary(b'Uploading results\nMetal Score 123\n')
        self.assertFalse(result['cleanExit'])
        self.assertTrue(result['exitPropagated'])
        self.assertEqual(result['exitCode'], 255)
        self.assertEqual(result['outcome'], 'workloads-complete-offline')
        self.assertIsNone(result['score'])

    def test_compare_readbacks(self):
        def result(first, last):
            worker = dict(managedReadbackBytes=8192, hashedBuffers=2,
                          managedSha256=last, synchronizedBuffers=2,
                          checkpoints=[dict(dispatches=3, hashedBuffers=1, managedSha256=first),
                                       dict(dispatches=24, hashedBuffers=2, managedSha256=last)])
            check_readbacks(worker)
            return dict(check=self.summary(b'Uploading results\n'), sha256=INPUTS[self.version],
                        execution=dict(processes=[{}, worker]))
        a, b, c = '1'*64, '2'*64, '3'*64
        self.assertEqual(compare_readbacks(result(a, b), result(a, b)), (2, b))
        with self.assertRaisesRegex(ValueError, 'Background Blur'):
            compare_readbacks(result(a, b), result(c, c))
        with self.assertRaisesRegex(ValueError, 'Particle Physics'):
            compare_readbacks(result(a, b), result(a, c))
        missing = result(a, b)
        missing['execution']['processes'][1]['hashedBuffers'] = 0
        with self.assertRaisesRegex(ValueError, 'digest-readbacks'):
            compare_readbacks(result(a, b), missing)

    def test_checkpoint_digest_invariants(self):
        mark = dict(hashedBuffers=1, managedSha256='1'*64)
        worker = dict(**mark, synchronizedBuffers=1, checkpoints=[mark])
        check_readbacks(worker)
        for bad in (dict(hashedBuffers=True), dict(hashedBuffers=2),
                    dict(managedSha256='2'*64), dict(managedSha256=None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_readbacks(dict(worker, checkpoints=[dict(mark, **bad)]))
        worker.update(hashedBuffers=2, synchronizedBuffers=2, managedSha256='3'*64)
        with self.assertRaisesRegex(ValueError, 'without a readback'):
            check_readbacks(dict(worker, checkpoints=[mark, dict(mark, managedSha256='2'*64)]))

    def test_cross_run_readback_intervals(self):
        from copy import deepcopy
        transfers, launches = [], []
        worker = dict(transferDigestsTruncated=False, dispatchDigestsTruncated=False, transferDigests=transfers,
                      dispatchDigests=launches, checkpoints=[dict(dispatches=n, submissions=n) for n in (4, 8)])
        data = dict(check=dict(mode='benchmark', version='example',
                               stages=[dict(workload=name, dispatches=4) for name in ('x', 'y')]),
                    sha256='id', execution=dict(processes=[{}, worker]))
        for n in range(1, 9):
            launches.append(dict(submission=n, count=1, directInvocations=64, gridSha256='g',
                                 extentSha256='e', groupSha256='s', functionSha256='f', constantSha256='c',
                                 limitsSha256='l', threadsSha256='t', bindingSha256='b', unknownFunctions=0,
                                 indirectGridDispatches=0, inlineBindings=0, inlineSha256=None))
            for digest in ('a','b'):
                transfers.append(dict(direction='upload', submission=n, offset=0, size=8, sha256=digest))
            if n % 2 == 0:
                transfers.append(dict(direction='readback', submission=n, offset=0, size=16, sha256='same'))
        other = deepcopy(data)
        transfers[0], transfers[1] = transfers[1], transfers[0]
        for record in transfers:
            if record['direction'] == 'readback':
                record['sha256'] = 'private'
        launches[2]['bindingSha256'] = 'different'
        transfers[5]['sha256'] = 'different'
        launches[4]['unknownFunctions'] = 1
        x, y = compare_intervals(data, other)
        self.assertEqual(x, dict(workload='x', aligned=True, readbacks=2, unavailable=0, sameInputs=1,
                                 noUploadsOrDispatches=0, differentWithoutUploadsOrDispatches=0,
                                 differentWithSameInputs=1, differentWithChangedInputs=1,
                                 differentWithUnknownInputs=0, changedFields=dict(uploads=1, bindings=1)))
        self.assertEqual(y['differentWithUnknownInputs'], 1)
        self.assertEqual(y['differentWithSameInputs'], 1)
        self.assertNotIn('private', str((x,y)))
        for report in (data, other):
            w = report['execution']['processes'][1]
            w['transferDigests'] = [r for r in w['transferDigests']
                                    if r['submission'] <= 6 or r['direction'] == 'readback']
            w['dispatchDigests'] = w['dispatchDigests'][:-2]
        second = compare_intervals(data, other)[1]
        self.assertEqual(second['differentWithoutUploadsOrDispatches'], 1)
        self.assertEqual(second['sameInputs'], 0)
        other['check']['stages'][0]['dispatches'] = 3
        other['execution']['processes'][1]['checkpoints'] = [
            dict(dispatches=n-1, submissions=n) for n in (4, 8)]
        self.assertEqual(compare_intervals(data, other)[0], dict(workload='x', aligned=False))
        other['check']['stages'][0]['dispatches'] = 4
        other['execution']['processes'][1]['checkpoints'] = worker['checkpoints']
        transfers[4]['size'] = 8
        self.assertEqual(compare_intervals(data, other)[0], dict(workload='x', aligned=False))
        worker['dispatchDigestsTruncated'] = True
        self.assertFalse(compare_intervals(data, other))
        data['sha256'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'different benchmark inputs'):
            compare_intervals(data, other)

    def test_repeated_readbacks_within_a_workload(self):
        transfers, launches = [], []
        worker = dict(transferDigestsTruncated=False, dispatchDigestsTruncated=False, transferDigests=transfers,
                      dispatchDigests=launches, checkpoints=[dict(dispatches=n, submissions=n) for n in (4, 8)])
        data = dict(check=dict(mode='benchmark', stages=[dict(workload=name, dispatches=4) for name in ('x', 'y')]),
                    execution=dict(processes=[{}, worker]))
        for n in range(1, 9):
            launches.append(dict(submission=n, count=1, directInvocations=64, gridSha256='g',
                                 extentSha256='e', groupSha256='s', functionSha256='f', constantSha256='c',
                                 limitsSha256='l', threadsSha256='t', bindingSha256='b', unknownFunctions=0,
                                 indirectGridDispatches=0, inlineBindings=0, inlineSha256=None))
            for digest in ('ab' if n % 2 else 'ba'):
                transfers.append(dict(direction='upload', submission=n, offset=0, size=8, sha256=digest))
            for digest in ('first', 'private' if n < 3 else 'last'):
                transfers.append(dict(direction='readback', submission=n, offset=0, size=16, sha256=digest))
        first, second = readback_repeats(data)
        self.assertEqual(first, dict(workload='x', readbacks=8, unavailable=0, groups=[
            dict(repetitions=4, buffers=2, variable=[dict(position=1, bytes=16, distinct=2)])]))
        self.assertEqual(second['groups'], [dict(repetitions=4, buffers=2, variable=[])])
        worker['digestRecords'] = True
        for item in transfers:
            if item['direction'] == 'readback':
                item['recordSha256'] = {'4': 'stable', '8': item['sha256']}
        first, _ = readback_repeats(data)
        self.assertEqual(first['groups'][0]['variable'][0]['sortedMatches'], [4])
        self.assertNotIn('private', str(first))
        worker['digestRecords'] = False
        launches[0]['constantSha256'] = 'different'
        launches[1]['unknownFunctions'] = 1
        launches[4]['indirectGridDispatches'] = 1
        transfers[-4]['offset'] = 3
        first, second = readback_repeats(data)
        for row in (first, second):
            self.assertEqual(row['unavailable'], 2)
            self.assertEqual(row['groups'], [dict(repetitions=2, buffers=2, variable=[])])
        worker['dispatchDigestsTruncated'] = True
        self.assertFalse(readback_repeats(data))
        worker['dispatchDigestsTruncated'] = False
        del launches[0]['bindingSha256']
        self.assertFalse(readback_repeats(data))

    def test_stage_comparison_does_not_propagate_a_mismatch(self):
        def result(seed):
            worker = dict(transferDigestsTruncated=False, dispatchDigestsTruncated=False,
                          transferDigests=[], dispatchDigests=[], checkpoints=[])
            for i in range(1, 9):
                worker['checkpoints'].append(dict(dispatches=3*i, submissions=i))
                worker['dispatchDigests'].append(dict(submission=i, count=3, gridSha256='1'*64,
                                                      inlineBindings=0, inlineSha256=None))
                for direction, digest in [('upload', '4'), ('readback', seed if i == 2 else '2')]:
                    worker['transferDigests'].append(dict(direction=direction, submission=i,
                        offset=0, size=16, sha256=digest*64))
            return dict(check=self.summary(b'Uploading results\n'), sha256=INPUTS[self.version],
                        execution=dict(processes=[{}, worker]))
        left, right = result('3'), result('5')
        rows = transfer_comparison(left, right)
        self.assertEqual([r['readbacks']['matches'] for r in rows], [1, 0, 1, 1, 1, 1, 1, 1])
        self.assertTrue(all(r['grids']['matches'] == r['uploads']['matches'] == 1 for r in rows))
        self.assertNotIn('3'*64, str(rows))
        for run in (left, right):
            for item in run['execution']['processes'][1]['dispatchDigests']:
                item.update(extentSha256='1'*64, groupSha256='2'*64, functionSha256=None,
                            constantSha256=None, limitsSha256=None, unknownFunctions=1,
                            indirectGridDispatches=0)
        right['execution']['processes'][1]['dispatchDigests'][0]['groupSha256'] = '4'*64
        rows = transfer_comparison(left, right)
        self.assertEqual(rows[0]['groups']['matches'], 0)
        self.assertEqual(rows[0]['extents']['matches'], 1)
        self.assertEqual(rows[0]['functions']['unavailable'], 1)
        self.assertEqual(rows[0]['functions']['matches'], 0)
        right['execution']['processes'][1]['transferDigestsTruncated'] = True
        self.assertEqual(transfer_comparison(left, right), [])

    def test_stage_comparison_uses_each_runs_own_stdout_boundaries(self):
        def run(extra):
            # The first workload copies a result after its last dispatch. A
            # diagnostic line precedes that copy. The following stage has a
            # variable grid count and the third always performs the same work.
            stages = [dict(workload=name, dispatches=n)
                      for name, n in zip(('a', 'b', 'c'), (1, 2+extra, 1))]
            marks = [dict(bytes=i, submissions=n, dispatches=d) for i, (n, d) in enumerate(
                [(1, 0), (2, 1), (3, 1), (4+extra, 3+extra), (5+extra, 4+extra)], 1)]
            entries = [dict(submission=n, direction='readback', offset=0, size=16,
                            sha256=str(i)*64, recordSha256={})
                       for i, n in enumerate((1, 3, 4+extra, 5+extra), 1)]
            worker = dict(checkpoints=marks, digestRecords=True, transferDigestsTruncated=False,
                          transferDigests=entries)
            return dict(sha256=INPUTS[self.version], execution=dict(processes=[{}, worker]),
                        check=dict(mode='benchmark', version=self.version,
                                   stages=stages, stageOffsets=[1, 3, 4, 5]))

        left, right = run(0), run(1)
        rows = transfer_comparison(left, right)
        self.assertEqual(rows[0]['readbacks'], dict(matches=1, first=1, second=1))
        self.assertEqual(rows[1], dict(workload='b', differentDispatches=[2, 3]))
        outputs = ordered_readbacks(left, right)
        self.assertEqual(outputs[1], dict(workload='b', dispatches=[2, 3], counts=[1, 1], aligned=True,
                                         matches=1, bytes=16))
        self.assertEqual(len(outputs), 3)
        changed = run(1)
        worker = changed['execution']['processes'][1]
        worker['transferDigests'][2]['sha256'] = 'f'*64
        self.assertEqual(ordered_readbacks(left, changed)[1]['matches'], 0)
        worker['transferDigests'][2]['offset'] = 1
        self.assertNotIn('matches', ordered_readbacks(left, changed)[1])
        worker['transferDigests'].pop(2)
        self.assertFalse(ordered_readbacks(left, changed)[1]['aligned'])
        self.assertTrue(ordered_readbacks(left, changed)[2]['aligned'])
        worker['transferDigestsTruncated'] = True
        self.assertEqual(ordered_readbacks(left, changed), [])
        self.assertEqual(rows[2]['readbacks'], dict(matches=1, first=1, second=1))
        self.assertEqual([r['aligned'] for r in record_comparison(left, right)], [True, False, True])
        with self.assertRaisesRegex(ValueError, 'dispatch counts'):
            compare_readbacks(left, right)
        right['check']['stages'].reverse()
        for fn in (transfer_comparison, record_comparison, compare_readbacks):
            with self.assertRaisesRegex(ValueError, 'workload order'):
                fn(left, right)
        right = run(0)
        right['check']['stageOffsets'][-1] = 99
        with self.assertRaisesRegex(ValueError, 'offsets'):
            transfer_comparison(left, right)

    def test_stage_geometry_matches_full_log_and_survives_truncation(self):
        stages = [dict(workload='one', dispatches=1), dict(workload='two', dispatches=3)]
        marks = [dict(submissions=0, dispatches=0, directInvocations=0, indirectGridDispatches=0),
                 dict(submissions=2, dispatches=1, directInvocations=128, indirectGridDispatches=0),
                 dict(submissions=4, dispatches=4, directInvocations=136, indirectGridDispatches=1)]
        log = [dict(submission=1, count=1, directInvocations=128),
               dict(submission=3, count=3, directInvocations=8)]
        worker = dict(**marks[-1], checkpoints=marks, dispatchDigests=log, dispatchDigestsTruncated=False)
        data = dict(check=dict(stages=stages), execution=dict(processes=[{}, worker]))
        check_geometry(worker)
        expected = [dict(stages[0], directInvocations=128, indirectGridDispatches=0),
                    dict(stages[1], directInvocations=8, indirectGridDispatches=1)]
        self.assertEqual(workload_geometry(data), expected)
        for bad in (dict(directInvocations=True), dict(indirectGridDispatches=-1),
                    dict(directInvocations=64), dict(indirectGridDispatches=3)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_geometry(dict(worker, checkpoints=[marks[0], dict(marks[1], **bad), marks[2]]))
        worker.update(dispatchDigests=log[:1], dispatchDigestsTruncated=True)
        check_geometry(worker)
        self.assertEqual(workload_geometry(data), expected)
        for mark in [*marks, worker]:
            del mark['directInvocations'], mark['indirectGridDispatches']
        self.assertEqual(workload_geometry(data), [])
        worker.update(dispatchDigests=log, dispatchDigestsTruncated=False)
        self.assertEqual(workload_geometry(data), [dict(d, indirectGridDispatches=None) for d in expected])

    def test_transfer_diagnostics(self):
        upload = dict(submission=1, dispatches=0, direction='upload', offset=4, size=4, sha256='a'*64)
        readback = dict(submission=1, dispatches=1, direction='readback', offset=0, size=64, sha256='b'*64)
        worker = dict(transferDigests=[upload, readback], transferDigestsTruncated=False,
                      submissions=1, dispatches=1, hashedBuffers=1, synchronizedBuffers=1,
                      managedUploadBytes=4, managedReadbackBytes=64)
        check_transfers(worker)
        hashes = record_digests(bytes(64))
        detailed = dict(worker, digestRecords=True, transferDigests=[upload, dict(readback, recordSha256=hashes)])
        check_transfers(detailed)
        for bad in (dict(digestRecords=True), dict(digestRecords=1),
                    dict(transferDigests=detailed['transferDigests']),
                    dict(digestRecords=True, transferDigests=[upload, dict(readback, recordSha256={})]),
                    dict(digestRecords=True, transferDigests=[dict(upload, recordSha256={}),
                         dict(readback, recordSha256=hashes)])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_transfers(dict(worker, **bad))
        check_transfers(dict(worker, synchronizedBuffers=2, managedReadbackBytes=128))
        grid = dict(submission=1, count=1, directInvocations=64, inlineBindings=0,
                    gridSha256='3'*64, inlineSha256=None)
        worker.update(dispatchDigestsTruncated=False, dispatchDigests=[grid])
        check_transfers(worker)
        for bad in (dict(count=2), dict(inlineBindings=1), dict(submission=-1), dict(gridSha256='oops')):
            with self.subTest(bad=bad), self.assertRaises((TypeError, ValueError)):
                check_transfers(dict(worker, dispatchDigests=[dict(grid, **bad)]))
        detail = dict(grid, extentSha256='1'*64, groupSha256='2'*64, functionSha256='3'*64,
                      constantSha256='4'*64, limitsSha256='5'*64, unknownFunctions=0, indirectGridDispatches=0)
        check_transfers(dict(worker, dispatchDigests=[detail]))
        layout = dict(detail, bindingSha256='6'*64, threadsSha256='7'*64)
        check_transfers(dict(worker, dispatchDigests=[layout]))
        for budget in (True, 65535, GRID_RUN_LIMIT + 1, GRID_RUN_LIMIT):
            with self.assertRaises(ValueError):
                check_transfers(dict(worker, dispatchDigests=[layout], gridRunLimit=budget))
        indirect = dict(layout, indirectGridDispatches=1, directInvocations=0, threadsSha256=None)
        check_transfers(dict(worker, dispatchDigests=[indirect]))
        for bad in (dict(detail, threadsSha256='7'*64), dict(layout, threadsSha256=None),
                    dict(layout, bindingSha256=None), dict(indirect, threadsSha256='7'*64)):
            with self.assertRaises(ValueError):
                check_transfers(dict(worker, dispatchDigests=[bad]))
        for bad in (dict(extentSha256='invalid'), dict(unknownFunctions=1), dict(unknownFunctions=False),
                    dict(indirectGridDispatches=1), dict(limitsSha256=None), dict(groupSha256=None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_transfers(dict(worker, dispatchDigests=[dict(detail, **bad)]))
        for bad in (dict(transferDigestsTruncated=True), dict(managedUploadBytes=5), dict(dispatches=0),
                    dict(transferDigests=[readback, upload]), dict(transferDigests=[upload]),
                    dict(transferDigests=[upload, dict(readback, offset=1)])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_transfers(dict(worker, **bad))


    def test_permutations_are_diagnostics_only(self):
        def run(data):
            records = []
            for i in range(1, 9):
                raw = data if i == 2 else bytes(16)
                records.append(dict(submission=i, direction='readback', dispatches=i*3, offset=0, size=16,
                                    sha256=hashlib.sha256(raw).hexdigest(), recordSha256=record_digests(raw)))
            worker = dict(digestRecords=True, transferDigests=records, transferDigestsTruncated=False,
                          checkpoints=[dict(submissions=i, dispatches=i*3) for i in range(1, 9)],
                          submissions=8, dispatches=24, synchronizedBuffers=8, hashedBuffers=8,
                          managedSha256=hashlib.sha256(data).hexdigest(), managedUploadBytes=0, managedReadbackBytes=128)
            check_transfers(worker)
            return dict(check=self.summary(b'Uploading results\n'), sha256=INPUTS[self.version],
                        execution=dict(processes=[{}, worker]))

        left = run(b'aaaabbbbaaaacccc')
        right = run(b'aaaaccccaaaabbbb')
        narrow = run(b'aaaaccccbbbbaaaa')
        different = run(b'aaaaccccbbbbcccc')
        for item, expected in [(right, {'4': 1, '8': 1}), (narrow, {'4': 1, '8': 0}),
                               (different, {'4': 0, '8': 0})]:
            stages = record_comparison(left, item)
            self.assertEqual(stages[1]['bySize'][16], dict(mismatches=1, permutations=expected))
            self.assertEqual(sum(bool(row['bySize']) for row in stages), 1)
            with self.assertRaisesRegex(ValueError, 'digest'):
                compare_readbacks(left, item)
        self.assertEqual(record_widths(4), [])
        self.assertEqual(record_widths((4 << 20) + 64), [])
        self.assertIn(4, record_widths(4 << 20))
        worker = right['execution']['processes'][1]
        worker['transferDigests'][1]['size'] = 8
        self.assertFalse(record_comparison(left, right)[1]['aligned'])
        worker['transferDigestsTruncated'] = True
        self.assertFalse(record_comparison(left, right))


class IndirectTests(unittest.TestCase):
    def setUp(self):
        self.table = dict(device=1, size=8, commands={}, commandTypes=icb.GROUPS,
                          inheritBuffers=False, inheritPipelineState=False, maxKernelBufferBindCount=1)
        self.state = dict(device=1, records=[], computeBindings={}, pipeline=0)
        self.vm = Guest(False)
        self.vm.objects[10] = [icb.ICB, self.table, 1]
        self.vm.objects[11] = [icb.COMMAND, dict(owner=10), 1]
        self.vm.objc.owned_arrays = {}
        self.vm.pipeline = SimpleNamespace(compute={})
        self.table['commands'][2] = 11
        self.encoder = SimpleNamespace(vm=self.vm, _hold=lambda *_: None)
        self.send('reset')

    def send(self, name, *args):
        return icb.message(self.vm, 11, icb.COMMAND, self.vm.objects[11][1], name, args)

    def test_indirect_boundaries_and_disabled_types(self):
        for first, length in ((-1, 1), (8, 1), (9, 0), (0, 9), (2, -1)):
            with self.assertRaises(ValueError):
                icb.encode(self.encoder, 1, self.state, 10, first, length)
        icb.encode(self.encoder, 1, self.state, 10, 8, 0)
        self.assertEqual(self.state['records'], [])
        with self.assertRaisesRegex(ValueError, 'indirect dispatch'):
            self.send('concurrentDispatchThreads:threadsPerThreadgroup:', LEFT, LEFT)
        with self.assertRaisesRegex(ValueError, 'indirect compute binding'):
            self.send('setKernelBuffer:offset:atIndex:', 0, 0, 1)
        self.state['indirectUnsupportedBindings'] = True
        with self.assertRaisesRegex(ValueError, 'resource type'):
            icb.encode(self.encoder, 1, self.state, 10, 0, 1)

    def test_indirect_late_reset_and_barrier_position(self):
        vm = self.vm
        self.table.update(inheritBuffers=True, inheritPipelineState=True)
        self.state['pipeline'] = 12
        vm.objects[12] = ['MTLComputePipelineState', dict(supportIndirectCommandBuffers=1), 1]
        vm.uc.mem_write(LEFT, struct.pack('<3Q', 32, 1, 1))
        with self.assertRaises(ValueError):
            self.send('setKernelBuffer:offset:atIndex:', 0, 0, 0)
        self.send('concurrentDispatchThreadgroups:threadsPerThreadgroup:', LEFT, LEFT)
        self.send('setBarrier')
        icb.encode(self.encoder, 1, self.state, 10, 2, 1)
        before, count = icb.expand(self.encoder, 1, self.state)
        self.assertEqual(([r.op for r in before], count), ([21, 21, 19, 21], 1))
        self.send('clearBarrier')
        self.assertEqual([r.op for r in icb.expand(self.encoder, 1, self.state)[0]], [21, 19, 21])
        self.send('reset')
        after, count = icb.expand(self.encoder, 1, self.state)
        self.assertEqual(([r.op for r in after], count), ([21, 21], 0))


class BindingRangeTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(device=1, encoder=20, records=[], uniforms={}, data=[], computeBindings={},
                          buffers={}, textures={}, samplers={})
        self.refs = []
        self.data = {32: struct.pack('<3Q', 4, 0, 5), 64: struct.pack('<3Q', 16, 99, 32)}
        self.resources = {4: dict(device=1, length=64), 5: dict(device=1, length=64)}
        vm = SimpleNamespace(objects={20: ('MTLComputeCommandEncoder', 10, 1)},
                             uc=SimpleNamespace(mem_read=lambda p, n: self.data[p][:n]),
                             ref=lambda p, n: self.refs.append((p, n)) or p,
                             handle=lambda p, kind: self.state if p == 10 else self.resources[p],
                             pipeline=SimpleNamespace(native=lambda p: p+300),
                             metal_abi=SimpleNamespace(buffers={4: dict(handle=104), 5: dict(handle=105)},
                                                       textures={4: 204, 5: 205}))
        vm.objects.update({k: ('MTLBuffer', v, 1) for k, v in self.resources.items()})
        self.enc = EncoderABI(vm)
        self.enc.active[10] = set()

    def test_render_barrier_validates_before_retaining_and_checks_guest_widths(self):
        from metal_selectors import supports
        self.state['status'] = 0
        self.enc.vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
        send = self.enc.send
        scoped = 'memoryBarrierWithScope:afterStages:beforeStages:'
        listed = 'memoryBarrierWithResources:count:afterStages:beforeStages:'
        both = 'setStencilFrontReferenceValue:backReferenceValue:'
        bad = [(listed, (32, 3, 2, 1)), (listed, (0, 1, 1, 2)),
               (listed, (32, 4097, 1, 2)), (listed, (32, 1, 0, 2)),
               (scoped, (0, 1, 2)), (scoped, (8, 1, 2)), (scoped, (1, 4, 1)),
               (scoped, (1, 1, 0)), ('setTriangleFillMode:', (2,)), ('setDepthClipMode:', (1<<32,))]
        for selector, args in bad:
            self.assertTrue(supports(self.enc.vm, 'MTLRenderCommandEncoder', 10, selector))
            self.assertFalse(supports(self.enc.vm, 'MTLComputeCommandEncoder', 10, selector))
            with self.assertRaises(ValueError):
                send(20, selector, args)
        self.data[48] = struct.pack('<2Q', 4, 5)
        self.resources[5]['device'] = 2
        with self.assertRaisesRegex(ValueError, 'resource'):
            send(20, listed, (48, 2, 3, 2))
        self.assertEqual((self.state['records'], self.refs), ([], []))
        self.resources[5]['device'] = 1
        send(20, listed, (48, 2, 3, 2))
        send(20, scoped, (4, 2, 1))
        send(20, both, (0x100000009, 0x100))
        send(20, 'setStencilReferenceValue:', (0xffffffff,))
        self.assertEqual([(r.op, list(r.args[:3])) for r in self.state['records']],
                         [(53, [7,3,2]), (53, [4,2,1]), (54, [9,256,0]), (54, [0xffffffff]*2+[0])])
        self.assertEqual(self.refs, [(4,1), (5,1)])
        self.enc._cancel(10)
        self.assertCountEqual(self.refs, [(4,1), (5,1), (4,-1), (5,-1)])

    def test_compute_and_render_fences_retain_until_completion(self):
        from metal_selectors import supports
        self.state['status'] = 0
        self.enc.fences[4] = 1004
        self.enc.fences[5] = 1005
        self.resources[5]['device'] = 2
        send = self.enc.send
        for fence in (0, 5):
            with self.assertRaisesRegex(ValueError, 'device'):
                send(20, 'updateFence:', (fence,))
        self.assertEqual(send(20, 'updateFence:', (4,)), 0)
        self.assertEqual(self.refs, [(4, 1)])
        self.enc.vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
        wait, update = 'waitForFence:beforeStages:', 'updateFence:afterStages:'
        for kind in ('MTLRenderCommandEncoder', 'MTLComputeCommandEncoder', 'MTLBlitCommandEncoder'):
            self.assertEqual(supports(self.enc.vm, kind, 10, wait), kind == 'MTLRenderCommandEncoder')
            self.assertEqual(supports(self.enc.vm, kind, 10, 'updateFence:'), kind != 'MTLRenderCommandEncoder')
        for mask in (0, 4, 7, 1 << 32):
            with self.assertRaisesRegex(ValueError, 'stages'):
                send(20, wait, (4, mask))
        self.assertEqual(send(20, wait, (4, 1)), 0)
        self.assertEqual(send(20, update, (4, 3)), 0)
        self.state['status'] = 4
        with self.assertRaisesRegex(ValueError, 'inactive'):
            send(20, update, (4, 2))
        records = self.state['records']
        self.assertEqual([(r.op, r.a, r.args[0]) for r in records], [(40,1004,0),(39,1004,1),(40,1004,3)])
        self.assertEqual((self.enc.fence_updates, self.enc.fence_waits), (0, 0))
        self.enc._completed_batch(records)
        self.assertEqual((self.enc.fence_updates, self.enc.fence_waits, self.enc.completed_dispatches), (2, 1, 0))
        self.assertEqual(self.refs, [(4, 1)])
        self.enc._cancel(10)
        self.assertEqual(self.refs, [(4, 1), (4, -1)])

    def test_relaxed_debug_markers_report_imbalance_without_leaking_scope(self):
        self.state['status'] = 0
        self.enc.vm.objects[10] = ('MTLCommandBuffer', self.state, 1)
        self.enc.vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
        self.enc.relaxed_debug_groups = True
        send = self.enc.send
        send(10, 'pushDebugGroup:', (4,))
        send(20, 'popDebugGroup', ())
        send(20, 'pushDebugGroup:', (4,))
        send(20, 'pushDebugGroup:', (4,))
        self.enc.finish_debug_groups(self.state, 'encoder')
        self.assertEqual(self.state['encoderDebugDepth'], 0)
        self.assertEqual(self.state['commandDebugDepth'], 1)
        self.enc.finish_debug_groups(self.state, 'command')
        send(10, 'popDebugGroup', ())
        self.assertEqual((self.enc.unmatched_debug_pops, self.enc.unclosed_debug_groups), (2, 3))
        self.assertEqual(self.state['records'], [])
        self.state['encoderDebugDepth'] = 256
        with self.assertRaisesRegex(ValueError, 'nested'):
            send(20, 'pushDebugGroup:', (4,))
        self.state['status'] = 4
        with self.assertRaisesRegex(ValueError, 'submitted'):
            send(10, 'popDebugGroup', ())

    def test_debug_groups_are_scoped_bounded_and_not_render_records(self):
        self.state['status'] = 0
        self.enc.vm.objects[10] = ('MTLCommandBuffer', self.state, 1)
        self.enc.vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
        send = self.enc.send
        send(10, 'pushDebugGroup:', (4,))
        with self.assertRaisesRegex(ValueError, 'empty'):
            send(20, 'popDebugGroup', ())
        send(20, 'pushDebugGroup:', (4,))
        send(20, 'insertDebugSignpost:', (4,))
        with self.assertRaisesRegex(ValueError, 'unclosed'):
            send(20, 'endEncoding', ())
        send(20, 'popDebugGroup', ())
        send(10, 'popDebugGroup', ())
        self.assertEqual(self.state['records'], [])
        self.assertEqual((self.enc.debug_groups, self.enc.debug_signposts, self.enc.debug_peak), (2, 1, 1))
        self.state['encoderDebugDepth'] = 256
        with self.assertRaisesRegex(ValueError, 'nested'):
            send(20, 'pushDebugGroup:', (4,))
        self.state['status'] = 4
        with self.assertRaisesRegex(ValueError, 'submitted'):
            send(10, 'pushDebugGroup:', (4,))

    def test_ranged_resources_preserve_indices_and_unbind(self):
        for stage, opcodes in [('', (12, 15, 16)), ('Vertex', (23, 26, 27)), ('Fragment', (28, 31, 32))]:
            if stage:
                self.enc.vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
            for (suffix, args, base), opcode in zip((
                    ('Buffers:offsets:withRange:', (32, 64, 7, 3), 100),
                    ('Textures:withRange:', (32, 7, 3), 200),
                    ('SamplerStates:withRange:', (32, 7, 3), 300)), opcodes):
                self.assertEqual(self.enc.send(20, 'set'+stage+suffix, args), 0)
                encoded = self.state['records'][-3:]
                self.assertEqual([(r.op, r.slot, r.a) for r in encoded],
                                 [(opcode, 7, base+4), (opcode, 8, None), (opcode, 9, base+5)])
                if base == 100:
                    self.assertEqual([r.args[0] for r in encoded], [16, 0, 32])
        self.assertEqual(self.refs, [(4, 1), (5, 1)])
        self.assertIs(self.enc.send(20, 'setTextures:withRange:', (32, 0, 2)), NotImplemented)
        self.enc.send(20, 'setVertexBytes:length:atIndex:', (64, 8, 7))
        with self.assertRaisesRegex(ValueError, 'offset'):
            self.enc.send(20, 'setVertexBufferOffset:atIndex:', (0, 7))
        self.enc.send(20, 'setVertexBuffers:offsets:withRange:', (32, 64, 7, 1))
        self.assertFalse(self.state['uniforms'])
        self.enc.send(20, 'setVertexBufferOffset:atIndex:', (12, 7))

    def test_sparse_sampler_slots_are_opt_in_and_render_only(self):
        vm = self.enc.vm
        vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
        op = 'setVertexSamplerStates:withRange:'
        with self.assertRaisesRegex(ValueError, 'binding range'):
            self.enc.send(20, op, (32, 16, 1))
        vm.extension = SimpleNamespace(experimental_family=4)
        self.enc.send(20, op, (32, 16, 1))
        self.enc.send(20, 'setFragmentSamplerState:atIndex:', (5, 31))
        self.assertEqual([(r.op, r.slot, r.a) for r in self.state['records']],
                         [(27, 16, 304), (32, 31, 305)])
        with self.assertRaisesRegex(ValueError, 'binding range'):
            self.enc.send(20, op, (32, 31, 2))
        vm.objects[20] = ('MTLComputeCommandEncoder', 10, 1)
        with self.assertRaisesRegex(ValueError, 'binding range'):
            self.enc.send(20, 'setSamplerStates:withRange:', (32, 16, 1))

    def test_dynamic_strides_use_vertex_slots_and_validate_whole_range(self):
        from encoder_abi import STRIDED_RANGE, STRIDED
        from metal_selectors import supports
        self.enc.vm.objects[20] = ('MTLRenderCommandEncoder', 10, 1)
        send = self.enc.send
        for op in (*STRIDED, STRIDED_RANGE):
            self.assertTrue(supports(self.enc.vm, 'MTLRenderCommandEncoder', 10, op))
            self.assertFalse(supports(self.enc.vm, 'MTLComputeCommandEncoder', 10, op))
        self.assertEqual(send(20, STRIDED_RANGE, (0, 0, 0, 31, 0)), 0)
        sentinel = (1 << 64)-1
        self.data[96] = struct.pack('<3Q', 20, sentinel, 24)
        for args in [(32, 64, 0, 2, 3), (32, 64, sentinel, 2, 3), (32, 64, 96, 29, 3)]:
            with self.assertRaises(ValueError):
                send(20, STRIDED_RANGE, args)
        self.resources[5]['length'] = 32
        with self.assertRaisesRegex(ValueError, 'offset'):
            send(20, STRIDED_RANGE, (32, 64, 96, 5, 3))
        self.assertEqual((self.state['records'], self.refs), ([], []))
        self.resources[5]['length'] = 64
        send(20, STRIDED_RANGE, (32, 64, 96, 5, 3))
        send(20, 'setVertexBufferOffset:attributeStride:atIndex:', (8, 16, 7))
        self.assertEqual([(r.op, r.slot, r.a, r.args[0], r.args[1]) for r in self.state['records']],
                         [(58, 5, 104, 16, 20), (23, 6, None, 0, 0), (58, 7, 105, 32, 24),
                          (60, 7, None, 8, 16)])
        self.assertEqual(self.refs, [(4, 1), (5, 1)])
        send(20, 'setVertexBytes:length:attributeStride:atIndex:', (64, 8, 12, 7))
        self.data[64] = bytes(8)
        self.assertEqual(self.state['uniforms'][(24, 7)], struct.pack('<Q', 16))
        r = self.state['records'][-1]
        self.assertEqual((r.op, r.slot, r.args[1], r.length), (59, 7, 12, 8))
        with self.assertRaisesRegex(ValueError, 'offset'):
            send(20, 'setVertexBufferOffset:attributeStride:atIndex:', (0, 8, 7))
        send(20, 'setVertexBuffer:offset:attributeStride:atIndex:', (5, 0, 0, 7))
        self.assertEqual(self.state['uniforms'], {})
        self.assertEqual(self.state['records'][-1].args[1], 0)
        self.assertEqual(self.refs, [(4, 1), (5, 1)])

    def test_invalid_range_fails_before_binding(self):
        buffers = 'setBuffers:offsets:withRange:'
        self.assertEqual(self.enc.send(20, buffers, (0, 0, 31, 0)), 0)
        for selector, args in [(buffers, (32, 64, 29, 3)), (buffers, (32, 0, 0, 1)),
                               (buffers, (2**64-1, 64, 0, 1)),
                               ('setTextures:withRange:', (32, 127, 2)),
                               ('setSamplerStates:withRange:', (32, 14, 3)),
                               ('useResources:count:usage:', (32, 4097, 1))]:
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                self.enc.send(20, selector, args)
        for desc in [dict(device=2, length=64), dict(device=1, length=32)]:
            self.resources[5] = desc
            with self.assertRaisesRegex(ValueError, 'device or offset'):
                self.enc.send(20, buffers, (32, 64, 0, 3))
        self.assertFalse(self.state['records'])
        self.assertFalse(self.refs)


class CommandQueueTests(unittest.TestCase):
    def setUp(self):
        self.refs = []
        self.objects = {1: ['MTLDevice', 315, 1], 2: ['MTLBuffer', {}, 1]}
        def make(kind, value, auto=False):
            ptr = max(self.objects) + 1
            self.objects[ptr] = [kind, value, 1]
            return ptr
        def handle(ptr, kind):
            self.assertEqual(self.objects[ptr][0], kind)
            return self.objects[ptr][1]
        self.vm = SimpleNamespace(obj=make, objects=self.objects, handle=handle, autorelease=lambda p: p,
                                  ref=lambda p, d: self.refs.append((p,d)) or p, extension=None,
                                  objc=SimpleNamespace(owned_arrays={}), metal_abi=SimpleNamespace(lib=None))
        self.enc = EncoderABI(self.vm)

    def test_dynamic_vertex_stride_uses_64_bit_guest_sentinel(self):
        from pipeline_abi import DEFAULTS, VERTEX
        p = PipelineABI(self.vm)
        vertex = self.vm.obj(VERTEX, DEFAULTS[VERTEX].copy())
        array = p.send(vertex, 'layouts', ())
        layout = p.send(array, 'objectAtIndexedSubscript:', (4,))
        for stride in (8, (1 << 64)-1, 12):
            p.send(layout, 'setStride:', (stride,))
            self.assertEqual(p.send(layout, 'stride', ()), stride)
            g, _, _ = p._graphics(dict(vertexDescriptor=vertex))
            self.assertEqual(g.layouts[4][:], [stride & 0xffffffff, 1, 1])
        for bad in (0xffffffff, 1 << 32, (1 << 64)-2):
            with self.assertRaisesRegex(ValueError, 'stride'):
                p.send(layout, 'setStride:', (bad,))
        self.assertEqual(p.send(layout, 'stride', ()), 12)

    def test_compute_dispatch_type_lifetime_and_barriers(self):
        from metal_selectors import METHODS
        from pipeline_abi import DEFAULTS
        kind = 'MTLComputePassDescriptor'
        self.assertIn('dispatchType', METHODS['MTLComputeCommandEncoder'])
        self.assertIn('setDispatchType:', METHODS[kind])
        direct = 'computeCommandEncoderWithDispatchType:'
        via_descriptor = 'computeCommandEncoderWithDescriptor:'
        self.assertTrue({direct, via_descriptor} <= METHODS['MTLCommandBuffer'])
        p = PipelineABI(self.vm)
        descriptor = self.vm.obj(kind, DEFAULTS[kind].copy())
        self.assertEqual(p.send(descriptor, 'dispatchType', ()), 0)
        queue = self.enc.queues.create(1, 1)
        cmd = self.enc.send(queue, 'commandBuffer', ())
        send = self.enc.send
        records = self.vm.objects[cmd][1]['records']
        for invalid in (-1, 2, (1 << 32) + 1):
            with self.assertRaisesRegex(ValueError, 'dispatch type'):
                p.send(descriptor, 'setDispatchType:', (invalid,))
            with self.assertRaisesRegex(ValueError, 'dispatch type'):
                send(cmd, direct, (invalid,))
        with self.assertRaisesRegex(ValueError, 'uninitialized'):
            send(cmd, via_descriptor, (self.vm.obj(kind, None),))
        self.assertEqual(p.send(descriptor, 'dispatchType', ()), 0)
        self.assertFalse(records)
        p.send(descriptor, 'setDispatchType:', (1,))
        enc = send(cmd, via_descriptor, (descriptor,))
        with self.assertRaisesRegex(ValueError, 'active'):
            send(cmd, direct, (1,))
        p.send(descriptor, 'setDispatchType:', (0,))
        self.assertEqual(send(enc, 'dispatchType', ()), 1)
        for invalid in (0, 4, 7, 1 << 32 | 1):
            with self.assertRaisesRegex(ValueError, 'scope'):
                send(enc, 'memoryBarrierWithScope:', (invalid,))
        self.objects[2][1]['device'] = 1
        tex = self.vm.obj('MTLTexture', dict(device=9))
        self.vm.uc = SimpleNamespace(mem_read=lambda a, n: struct.pack('<2Q', 2, tex))
        barrier = 'memoryBarrierWithResources:count:'
        with self.assertRaisesRegex(ValueError, 'barrier resource'):
            send(enc, barrier, (64, 2))
        self.assertNotIn((2, 1), self.refs)
        self.assertEqual([r.op for r in records], [56])
        self.objects[tex][1]['device'] = 1
        send(enc, barrier, (64, 2))
        send(enc, 'memoryBarrierWithScope:', (3,))
        send(enc, 'endEncoding', ())
        for op, args, mode in ((via_descriptor, (descriptor,), 0), (direct, (1,), 1),
                               ('computeCommandEncoder', (), 0)):
            other = send(cmd, op, args)
            self.assertEqual(send(other, 'dispatchType', ()), mode)
            self.assertEqual(send(enc, 'dispatchType', ()), 1)
            send(other, 'endEncoding', ())
        self.assertEqual([r.op for r in records], [56, 21, 21, 4, 2, 4, 56, 4, 2, 4])
        self.enc._completed_batch(records)
        self.assertEqual(self.enc.completed_concurrent_encoders, 2)
        self.assertEqual(self.enc.completed_compute_barriers, 2)
        self.enc._cancel(cmd)

    def test_depth_stencil_copies_faces_and_rejects_invalid_ops(self):
        from pipeline_abi import DEFAULTS, DEPTH, FACE
        p = PipelineABI(self.vm)
        self.vm.trace = []
        d = self.vm.obj(DEPTH, DEFAULTS[DEPTH].copy())
        f = self.vm.obj(FACE, DEFAULTS[FACE].copy())
        self.assertEqual(p.depth_record(p._depth(1, d)), (7, 0))
        p.send(f, 'setStencilFailureOperation:', (6,))
        p.send(f, 'setDepthFailureOperation:', (7,))
        p.send(f, 'setWriteMask:', (0x0000ff00,))
        p.send(d, 'setFrontFaceStencil:', (f,))
        p.send(f, 'setStencilCompareFunction:', (0,))
        p.send(f, 'setDepthStencilPassOperation:', (4,))
        p.send(d, 'setBackFaceStencil:', (f,))
        s = p._depth(1, d)
        front = p.send(d, 'frontFaceStencil', ())
        back = p.send(d, 'backFaceStencil', ())
        self.assertEqual(len({f, front, back}), 3)
        for key in ('StencilCompareFunction', 'DepthStencilPassOperation',
                    'StencilFailureOperation', 'DepthFailureOperation'):
            old = self.objects[front][1].copy()
            p.send(front, 'set' + key + ':', (8,))
            with self.assertRaisesRegex(ValueError, 'stencil'):
                p._depth(1, d)
            self.objects[front][1] = old
        p.send(d, 'setFrontFaceStencil:', (0,))
        p.send(d, 'setBackFaceStencil:', (0,))
        self.assertNotIn(d, p._owned)
        self.assertEqual(p.depth_record(s), (7, 0, 0x00070607, 0xffffffff, 0xff00,
                                            0x04070600, 0xffffffff, 0xff00))

    def test_queue_reservations_preserve_order_and_implicit_enqueue(self):
        queue = self.enc.queues.create(1, 4)
        send = lambda cmd, op: self.enc.send(cmd, op, ())
        a, b, c, d = [send(queue, 'commandBuffer') for _ in range(4)]
        order, called = [], []
        self.vm.callbacks = SimpleNamespace(group_handlers=lambda groups: called.extend(groups))
        def submit(ptr, state):
            self.assertEqual(state['status'], 0)
            order.append(ptr)
            state['status'] = 4
            if 'queueCallbacks' in state:
                state['queueCallbacks'].append((ptr, [ptr+8]))
            self.enc._cancel(ptr)
            return 0
        self.enc._submit = submit
        for cmd in (a, b, c):
            self.assertEqual(send(cmd, 'enqueue'), 0)
            self.assertEqual(send(cmd, 'status'), 1)
            with self.assertRaisesRegex(ValueError, 'enqueue'):
                send(cmd, 'enqueue')
        send(d, 'commit')
        send(b, 'commit')
        self.assertEqual(send(b, 'status'), 2)
        with self.assertRaisesRegex(ValueError, 'commit'):
            send(b, 'commit')
        self.assertFalse(order)
        send(a, 'commit')
        self.assertEqual(order, [a, b])
        self.assertEqual(send(c, 'status'), 1)
        self.assertEqual(send(d, 'status'), 2)
        send(c, 'commit')
        self.assertEqual(order, [a, b, c, d])
        self.assertEqual(called, [(p, [p+8]) for p in order])
        self.assertTrue(all(send(p, 'status') == 4 for p in order))
        self.assertEqual(self.enc.queues.queues[queue].active, 0)
        self.assertFalse(self.enc.queues.deferred)
        for ptr in (b, d):
            self.assertEqual([delta for p, delta in self.refs if p == ptr], [1, -1])

    def test_unretained_resource_dies_before_commit(self):
        queue = self.enc.queues.create(1, 1)
        cmd = self.enc.send(queue, 'commandBufferWithUnretainedReferences', ())
        self.enc._hold(cmd, 2)
        self.assertNotIn((2,1), self.refs)
        # Even replacing the resource by an identical one at the same
        # address cannot make a previously recorded native handle valid.
        old = self.objects.pop(2)
        for replacement in (None, list(old)):
            if replacement:
                self.objects[2] = replacement
            with self.assertRaisesRegex(ValueError, 'released before commit'):
                self.enc.send(cmd, 'commit', ())
        self.enc._cancel(cmd)
        self.assertNotIn((2,-1), self.refs)
        self.assertFalse(self.enc.borrowed)
        self.assertFalse(self.enc.queues.commands)
        self.assertEqual(self.enc.queues.queues[queue].active, 0)

    def test_capacity_and_descriptor_validation_before_reservation(self):
        for count in (0, -1, 1 << 32):
            with self.assertRaisesRegex(ValueError, 'command buffer count'):
                self.enc.send(1, 'newCommandQueueWithMaxCommandBufferCount:', (count,))
        queue = self.enc.queues.create(1, 1)
        config = dict(retainedReferences=1, errorOptions=1)
        descriptor = self.vm.obj('MTLCommandBufferDescriptor', config)
        with self.assertRaisesRegex(ValueError, 'extended command'):
            self.enc.send(queue, 'commandBufferWithDescriptor:', (descriptor,))
        self.assertFalse(self.enc.active)
        config['errorOptions'] = 0
        cmd = self.enc.send(queue, 'commandBufferWithDescriptor:', (descriptor,))
        config['retainedReferences'] = 0
        self.assertEqual(self.enc.send(cmd, 'retainedReferences', ()), 1)
        self.enc._hold(cmd, 2)
        self.enc._hold(cmd, 2)
        with self.assertRaisesRegex(ValueError, 'no free buffer'):
            self.enc.send(queue, 'commandBuffer', ())
        self.enc._cancel(cmd)
        self.assertEqual([d for p,d in self.refs if p == 2], [1,-1])
        self.assertTrue(self.enc.send(queue, 'commandBuffer', ()))


class EventTests(unittest.TestCase):
    def setUp(self):
        self.objects = {10: dict(device=1, completed=7), 11: dict(device=2, completed=3)}
        self.refs = []
        vm = SimpleNamespace(handle=lambda p, kind: self.objects[p],
                             ref=lambda p, d: self.refs.append((p, d)) or p)
        self.enc = EncoderABI(vm)
        self.enc.events = {10: 91, 11: 92}
        self.enc.active[20] = set()
        self.state = dict(device=1, records=[], status=0, encoder=0)

    def encode(self, target, signal=False, ptr=10):
        return self.enc._encode_event(20, self.state, ptr, target, signal)

    def test_signal_before_wait_retain_and_cancel(self):
        self.encode(7)
        self.encode(1<<48, True)
        self.encode(1, True)
        self.encode(1<<48)
        records = self.state['records']
        self.assertEqual([r.op for r in records], [41, 42, 42, 41])
        self.assertEqual([r.args[0] for r in records], [7, 1<<48, 1, 1<<48])
        self.assertEqual(self.enc._event_values(self.state), {10: 1<<48})
        self.assertEqual(self.objects[10]['completed'], 7)
        self.assertEqual(self.refs, [(10, 1)])
        self.enc._cancel(20)
        self.assertEqual(self.refs, [(10, 1), (10, -1)])

    def test_reject_unreachable_wait_and_wrong_device(self):
        with self.assertRaisesRegex(ValueError, 'device'):
            self.encode(1, ptr=11)
        for name in ('encoder', 'status'):
            self.state[name] = 1
            with self.assertRaisesRegex(ValueError, 'between passes'):
                self.encode(8, True)
            self.state[name] = 0
        self.assertFalse(self.refs)
        self.encode(8)
        self.encode(8, True)
        with self.assertRaisesRegex(NotImplementedError, 'future event'):
            self.enc._event_values(self.state)
        self.objects[10]['completed'] = 9  # An earlier commit delivered the signal.
        self.assertEqual(self.enc._event_values(self.state), {10: 9})


class BufferTests(unittest.TestCase):
    def test_final_shutdown_destroys_backing_storage_once_without_guest_arc(self):
        destroyed, unmapped = [], []
        borrowed = {0x4000: 4096, 0x8000: 8192}
        vm = SimpleNamespace(closing=True, metal=SimpleNamespace(destroy=destroyed.append),
                             uc=SimpleNamespace(query=lambda _: 4096,
                                                mem_unmap=lambda p, n: unmapped.append((p, n))),
                             ref=lambda *_: self.fail('ARC during final storage drain'),
                             abi=SimpleNamespace(layout={}, ref_offsets={}),
                             extension=SimpleNamespace(borrowed=borrowed))
        api = MetalABI(vm)
        api.heaps = {1: 11}
        api.heap_bytes = 65536
        api.placements = {2: 1, 5: 1}
        api.textures = {2: 12, 3: 13, 4: 14}
        api.texture_sizes = {2: 512, 3: 0, 4: 0}
        api.buffer_textures = {3: 5, 4: 5}
        api.texture_bytes = api.managed_texture_bytes = 512
        api.live_texture_views = 1
        api.buffers = {5: dict(handle=15, address=0, size=4096, staging=16),
                       6: dict(handle=17, address=0x4000, size=4096, borrowed=True, deallocator=88),
                       7: dict(handle=18, address=0x8000, size=8192, borrowed=True, shadow=True)}
        api.shadow_buffers.add(7)
        api.devices = dict.fromkeys(range(1, 8), 9)
        api.buffer_bytes, api.managed_bytes = 16384, 4096
        api.close()
        api.close()
        self.assertEqual(destroyed, [14, 13, 12, 16, 15, 17, 18, 11])
        self.assertEqual(unmapped, [(0x4000, 4096)])
        self.assertFalse(borrowed or api.shadow_buffers or api.devices or api.heaps or api.placements)
        self.assertFalse(api.textures or api.texture_sizes or api.buffers or api.buffer_textures)
        self.assertFalse(api.buffer_bytes or api.managed_bytes or api.texture_bytes or api.live_texture_views
                         or api.heap_bytes or api.managed_texture_bytes)

    def test_checked_upload_bytes_and_wrapped_memory(self):
        import ctypes as ct
        from metal_abi import _plain_memory, _upload_bytes
        from runtime import u

        uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        base = 0x10000
        length = (1 << 20) + 17
        uc.mem_map(base, 1 << 20, 1)
        uc.mem_map(base+(1 << 20), 65536, 3)
        payload = bytes(range(256))*4096 + b'x'*17
        uc.mem_write(base, payload)
        dst = ct.create_string_buffer(length+2)

        def check_copy():
            ct.memset(dst, 0xab, length+2)
            _upload_bytes(uc, base, ct.addressof(dst)+1, length)
            self.assertEqual(dst.raw, b'\xab'+payload+b'\xab')

        check_copy()
        read = uc.mem_read
        offsets = []

        def observe(address, n):
            offsets.append((address, n))
            return read(address, n)

        uc.mem_read = observe
        self.assertFalse(_plain_memory(uc))
        check_copy()
        self.assertEqual(offsets[-1], (base+(1 << 20), 17))
        uc.mem_read = read
        uc.mem_unmap(base+(1 << 20), 65536)
        with self.assertRaises(u.UcError):
            _upload_bytes(uc, base, ct.addressof(dst)+1, length)

    def test_local_restore_reuses_staging_and_checks_fences(self):
        import ctypes as ct
        from runtime import u

        cap, tail, base = 16 << 20, 65536, 0x12340000
        size = cap + tail
        memory = ct.create_string_buffer(cap)
        for fault in ('', 'wait', 'status', 'destination'):
            with self.subTest(fault=fault):
                uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
                uc.mem_map(base, cap if fault == 'destination' else size, 1)
                calls, destroyed = [], []
                api = MetalABI.__new__(MetalABI)
                api.vm = SimpleNamespace(uc=uc, metal=SimpleNamespace(
                    checked=lambda value: value or self.fail('unexpected null handle'), destroy=destroyed.append))

                def record(queue, rows, count):
                    self.assertEqual((queue, count, [r.op for r in rows]), (10, 3, [1, 5, 4]))
                    off, dest, n = rows[1].args[:3]
                    self.assertEqual((rows[1].a, rows[1].b, dest), (33, 20, 0))
                    calls.append(('copy', off, n))
                    return 100+off

                def wait(cmd, scheduled):
                    self.assertFalse(scheduled)
                    calls.append(('wait', cmd))
                    if fault == 'wait':
                        raise RuntimeError('transfer rejected')
                    ct.memset(memory, 0x12 if cmd == 100 else 0x34, cap if cmd == 100 else tail)
                    return True

                api.lib = SimpleNamespace(
                    rm_object=lambda d, k, n: calls.append(('queue', d, k, n)) or 10,
                    rm_buffer=lambda d, n, k, src: calls.append(('buffer', d, n, k, src)) or 20,
                    rm_record=record, rm_commit_unobserved=lambda _: True, rm_wait=wait,
                    rm_status=lambda _: 5 if fault == 'status' else 4,
                    rm_contents=lambda _: ct.addressof(memory))
                api.local_restore_bytes = 0
                if fault:
                    with self.assertRaises((RuntimeError, ValueError, u.UcError)):
                        api._restore_local({'handle': 33}, 9, base, size)
                else:
                    api._restore_local({'handle': 33}, 9, base, size)
                    self.assertEqual(uc.mem_read(base+cap-1, 2), b'\x12\x34')
                    self.assertEqual(uc.mem_read(base+size-1, 1), b'\x34')
                    self.assertEqual(calls, [('queue', 9, 1, 64), ('buffer', 9, cap, 0, None),
                                             ('copy', 0, cap), ('wait', 100),
                                             ('copy', cap, tail), ('wait', cap+100)])
                complete = fault in ('', 'destination')
                self.assertEqual(destroyed, [100, cap+100, 20, 10] if complete else [100, 20, 10])
                self.assertEqual(uc.mem_read(base, 1), b'\x12' if complete else b'\0')
                self.assertEqual(api.local_restore_bytes, size if not fault else cap if complete else 0)

    def test_local_borrow_restores_the_entire_protected_mapping_before_deallocation(self):
        # The GPU can write any byte of the final page even if the guest CPU
        # has read-only protection. Keep the public length for the callback.
        block, tail, base = 16 << 20, 16384, 0x12340000
        size, requested = block + tail, block + 41
        calls = []
        uc = SimpleNamespace(mem_map=lambda *args: calls.append(('map', *args)),
                             mem_unmap=lambda *args: calls.append(('unmap', *args)),
                             mem_write=lambda at, data: calls.append(('write', at, len(data), data[-1])))
        callbacks = SimpleNamespace(deallocators=[])
        api = MetalABI.__new__(MetalABI)
        api.vm = SimpleNamespace(uc=uc, extension=SimpleNamespace(borrowed={base: size}), callbacks=callbacks,
                                 metal=SimpleNamespace(destroy=lambda h: calls.append(('destroy', h))),
                                 ref=lambda h, n: calls.append(('ref', h, n)))
        api.lib = SimpleNamespace(rm_device_unified_memory=lambda _: False)
        api.placements, api.devices = {}, {3: 7}
        api._transfer, api.blit_status, api.local_restore_bytes = None, 2, 0
        api.local_shared_bytes = api.buffer_bytes = size
        api.buffers = {3: dict(handle=6, size=size, address=base, localSharedDevice=15, borrowed=True,
                               borrowedLength=requested, deallocator=99, guestProtection=1)}

        def download(dev, n, encode):
            self.assertFalse(callbacks.deallocators)
            record = Record()
            encode(record, 17)
            calls.append(('copy', dev, n, record.op, record.a, record.b, *record.args[:3]))
            api.blit_status = 4
            return b'z'*n

        api._download = download
        api.release_buffer(3)
        self.assertEqual(calls, [('unmap', base, size), ('map', base, size, 1),
                                 ('copy', 15, block, 5, 6, 17, 0, 0, block), ('write', base, block, 122),
                                 ('copy', 15, tail, 5, 6, 17, block, 0, tail), ('write', base+block, tail, 122),
                                 ('destroy', 6), ('ref', 7, -1)])
        self.assertEqual((api.local_restore_bytes, api.blit_status), (size, 2))
        self.assertEqual(callbacks.deallocators, [(99, base, requested)])
        self.assertFalse(api.vm.extension.borrowed or api.buffer_bytes or api.local_shared_bytes)

    def test_normal_release_still_checks_device_ownership(self):
        def reject(ptr, delta):
            raise ValueError('unrecognized object')
        api = MetalABI.__new__(MetalABI)
        api.vm = SimpleNamespace(metal=SimpleNamespace(destroy=lambda _: None), ref=reject)
        api.placements, api.devices = {}, {3: 7}
        api.buffers = {3: dict(handle=6, size=4096, address=0)}
        api.buffer_bytes = 4096
        with self.assertRaisesRegex(ValueError, 'unrecognized object'):
            api.release_buffer(3)

    def test_live_handle_and_byte_limits_fail_independently_before_allocation(self):
        api = MetalABI.__new__(MetalABI)
        api.max_buffer, api.page_size = 1 << 20, 4096
        api.buffer_bytes, api.buffer_limit = 4096, 8192
        api.buffers, api.buffer_handle_limit = {1: {}}, 1
        with self.assertRaisesRegex(ValueError, 'buffer handle limit'):
            api._buffer(1, 1, 0)
        api.buffer_handle_limit = 2
        with self.assertRaisesRegex(ValueError, 'buffer byte limit'):
            api._buffer(1, 4097, 0)
        self.assertEqual(api.buffer_bytes, 4096)
        self.assertEqual(len(api.buffers), 1)

    def test_opt_in_family_checks_limits_and_required_operations(self):
        from unittest.mock import Mock
        lib = SimpleNamespace(rm_device_compute_limit=Mock(return_value=32768),
                              rm_texture_with_samples=Mock(),
                              rm_supports_texture_sample_count=Mock(return_value=True))
        api = MetalABI.__new__(MetalABI)
        vm = api.vm = SimpleNamespace(metal=SimpleNamespace(lib=lib), extension=SimpleNamespace())
        self.assertFalse(api.supports_family(1, 1001))
        vm.extension.experimental_family = 4
        self.assertFalse(api.supports_family(1, 1004))
        lib.rm_device_cube_and_quad = Mock(return_value=True)
        self.assertTrue(all(api.supports_family(1, family) for family in range(1001, 1005)))
        for family in (0, 1000, 1005, 2001):
            self.assertFalse(api.supports_family(1, family))
        lib.rm_device_compute_limit.return_value = 16384
        self.assertFalse(api.supports_family(1, 1004))
        vm.extension.experimental_family = 1
        self.assertTrue(api.supports_family(1, 1001))
        self.assertFalse(api.supports_family(1, 1002))

    def test_simd32_profile_is_explicit_isolated_and_checks_each_limit(self):
        from unittest.mock import Mock
        lib = SimpleNamespace()
        api = MetalABI.__new__(MetalABI)
        vm = api.vm = SimpleNamespace(metal=SimpleNamespace(lib=lib), extension=SimpleNamespace())
        for profile in (0, 1, 4):
            vm.extension.experimental_family = profile
            self.assertFalse(api.supports_family(1, 5001))
        vm.extension.experimental_family = 5001
        self.assertFalse(api.supports_family(1, 5001))
        lib.rm_device_simd32_compute = Mock(return_value=False)
        limits = [1024, 1024, 64, 32768, 1024]
        lib.rm_device_compute_limit = Mock(side_effect=lambda dev, i: limits[i])
        self.assertFalse(api.supports_family(1, 5001))
        lib.rm_device_simd32_compute.return_value = True
        for i, value in enumerate(limits):
            limits[i] = 0
            self.assertFalse(api.supports_family(1, 5001))
            limits[i] = value
        self.assertTrue(api.supports_family(1, 5001))
        for family in (0, 1001, 1004, 1007, 2001, 5000, 5002):
            self.assertFalse(api.supports_family(1, family))
        self.assertEqual((api.simd32_queries, api.simd32_accepted), (8, 1))

    def test_volume_pitch_and_mips(self):
        from metal_abi import texture_size, transfer_bytes
        volume = dict(width=4, height=2, depth=8, mipmapLevelCount=4,
                      pixelFormat=250, textureType=7, arrayLength=1)
        self.assertEqual(texture_size(volume), 2 * (64 + 8 + 2 + 1))
        self.assertEqual(transfer_bytes(20, 4, 64, 3, 384), 980)
        for pitch in (0, 211):
            with self.assertRaisesRegex(ValueError, 'invalid blit'):
                transfer_bytes(20, 4, 64, 3, pitch)

    def test_bc_copy_matches_only_the_common_mip_edge(self):
        from metal_abi import bc_copy_extent
        tex = dict(width=2048, height=1024, pixelFormat=134)
        origin = (0, 0, 0)
        for level, extent in ((8, (8, 4)), (9, (4, 2)), (10, (2, 1)), (11, (1, 1))):
            self.assertEqual(bc_copy_extent(tex, level, origin, tex, level, origin,
                                            max(4, extent[0]), 4), extent)
        odd = dict(width=14, height=9, pixelFormat=130)
        point = (8, 4, 0)
        self.assertEqual(bc_copy_extent(odd, 0, point, odd, 0, point, 8, 8), (6, 5))
        self.assertEqual(bc_copy_extent(odd, 0, point, odd, 0, point, 6, 5), (6, 5))
        self.assertEqual(bc_copy_extent(tex, 10, origin, tex, 8, origin, 4, 4), (4, 4))
        linear = dict(tex, pixelFormat=70)
        self.assertEqual(bc_copy_extent(linear, 11, origin, linear, 11, origin, 4, 4), (4, 4))
        for pos, w in ((origin, 3), ((2, 0, 0), 4), (origin, 6)):
            with self.assertRaisesRegex(ValueError, 'unaligned BC'):
                bc_copy_extent(odd, 0, pos, odd, 0, origin, w, 4)

    def test_aspect_and_sample_layout(self):
        from metal_abi import blit_layout, texture_size
        desc = dict(pixelFormat=260, width=13, height=7, arrayLength=2,
                    sampleCount=4, mipmapLevelCount=1, textureType=8)
        self.assertEqual(texture_size(desc), 13*7*2*4*8)
        self.assertEqual(blit_layout(desc, 13, 7, 2), (52, 7, 1, 1))
        desc['sampleCount'] = 1
        self.assertEqual(blit_layout(desc, 13, 7, 1), (52, 7, 1, 4))
        self.assertEqual(blit_layout(desc, 13, 7, 2), (13, 7, 1, 1))
        for fmt, option in ((260, 0), (260, 3), (70, 1), (70, 2), (252, 2)):
            with self.assertRaisesRegex(ValueError, 'depth/stencil'):
                blit_layout(dict(pixelFormat=fmt), 13, 7, option)

    def test_copy_all_and_range_preflight(self):
        # An odd mip chain, a shorter destination and a nested alias.
        tex = dict(width=13, height=9, pixelFormat=70, textureType=3,
                   mipmapLevelCount=4, arrayLength=3, device=3)
        small = dict(tex, width=6, height=4, mipmapLevelCount=3, arrayLength=2)
        view = dict(small, parentTexture=1, parentRelativeSlice=1, parentRelativeLevel=1)
        leaf = dict(view, parentTexture=4, parentRelativeSlice=1, parentRelativeLevel=1,
                    width=3, height=2, mipmapLevelCount=2, arrayLength=1)
        state = dict(device=3, records=[], status=0, encoder=8)
        held, stack = [], bytearray(32)
        api = MetalABI.__new__(MetalABI)
        api.textures = {1: 101, 3: 103, 4: 104, 5: 105}
        objects = {1: tex, 2: state, 3: small, 4: view, 5: leaf}
        api.vm = SimpleNamespace(handle=lambda ptr, kind: objects[ptr],
            uc=SimpleNamespace(reg_read=lambda _: 400, mem_read=lambda p, n: stack[p-400:p-400+n]),
            encoder=SimpleNamespace(_hold=lambda cmd, ptr: held.append((cmd, ptr))))
        def copy(op, args, count=1, levels=1):
            struct.pack_into('<QQ', stack, 0, count, levels)
            return api._blit(8, 2, op, args)
        for key, bad in (('width', 5), ('height', 3), ('pixelFormat', 80), ('sampleCount', 2), ('device', 4)):
            objects[3] = dict(small, **{key: bad})
            with self.assertRaises(ValueError):
                copy(COPY_ALL, (1, 3))
        objects[3] = small
        for args, count, levels in (((1, 0, 1, 3, 0, 0), 0, 1), ((1, 0, 1, 3, 0, 0), 1, 0),
                                    ((1, 0, 1, 3, 0, 0), 1 << 32, 1), ((1, 0, 1, 3, 0, 0), 1, 4),
                                    ((1, 0, 0, 3, 0, 0), 1, 1), ((1, 0, 1, 3, 1, 0), 2, 1),
                                    ((1, 2, 2, 5, 0, 0), 1, 2), ((1, 0, 0, 1, 1, 0), 2, 2)):
            with self.assertRaises(ValueError):
                copy(COPY_RANGE, args, count, levels)
        for option in (3, 4, 1 << 32):
            struct.pack_into('<Q', stack, 24, option)
            for op in (DOWNLOAD, UPLOAD):
                with self.assertRaisesRegex(ValueError, 'unsupported texture blit options'):
                    copy(op+'options:', ())
        self.assertEqual((held, state['records']), ([], []))
        state['records'] = [None]*65530
        with self.assertRaisesRegex(ValueError, 'too many blit'):
            copy(COPY_ALL, (1, 3))
        self.assertEqual((held, len(state['records'])), ([], 65530))
        self.assertFalse(state.get('targets'))
        state['records'] = []
        copy(COPY_ALL, (1, 3))
        copy(COPY_RANGE, (3, 0, 0, 1, 1, 1), 2, 2)
        copy(COPY_RANGE, (1, 0, 2, 5, 0, 0), 1, 2)
        self.assertEqual(state['targets'], {3, 5})  # level 1, slice 1 is not the drawable
        self.assertEqual(held, [(2, k) for k in (1, 3, 3, 1, 1, 5)])
        self.assertEqual([r.op for r in state['records']], [7]*12)
        expected = [[0, 0, 0, i+1, j, 0, 0, 0, i, j, w, h]
                    for i, (w, h) in enumerate(((6, 4), (3, 2), (1, 1))) for j in range(2)]
        self.assertEqual([r.args[:] for r in state['records'][:6]], expected)
        self.assertEqual(state['records'][9].args[:], [0, 0, 0, 1, 1, 0, 0, 0, 2, 2, 3, 2])
        state['records'] = []
        small.update(textureType=5, width=4, height=4, arrayLength=1)
        tex.update(textureType=6, width=8, height=8, arrayLength=2)
        copy(COPY_ALL, (3, 1))
        self.assertEqual(len(state['records']), 18)
        self.assertEqual(state['records'][-1].args[:], [0, 0, 0, 2, 5, 0, 0, 0, 3, 5, 1, 1])

    def test_override_count_and_source_agree(self):
        sample = dict(inheritLinearStorage=True, linearStorageOverrides=1, linearTextures=2)
        check_linear_storage([sample])
        fields = dict(default=1, storageMode=0, resourceOptions=0)
        valid = dict(sample, linearStorageOverrideSources=fields)
        check_linear_storage([valid])
        for other in (sample, *(dict(sample, linearStorageOverrideSources=v) for v in (
                {}, dict(fields, extra=0), dict(fields, default=True),
                dict(fields, default=2, storageMode=-1), dict(fields, storageMode=1)))):
            with self.assertRaisesRegex(ValueError, 'source counters'):
                check_linear_storage([valid, other])

    def test_standalone_texture_budget_and_view_sizes(self):
        tex = dict(width=13, height=9, pixelFormat=70, textureType=3,
                   mipmapLevelCount=4, arrayLength=2)
        self.assertEqual(texture_size(tex), 1184)
        self.assertEqual(texture_size(tex, 1), 96)
        tex.update(pixelFormat=130, textureType=6, height=13)
        self.assertEqual(texture_size(tex), 12 * (16+4+1+1) * 8)
        self.assertEqual(texture_size(tex, 3), 8)
        api = MetalABI.__new__(MetalABI)
        tex.update(storageMode=1, usage=1)
        api.vm = SimpleNamespace(handle=lambda ptr, kind: tex)
        api.lib = object()
        api.texture_bytes = api.live_texture_views = 0
        api.textures = {}
        api.texture_handle_limit = 10
        api.texture_limit = 2 * texture_size(tex) - 1
        with self.assertRaisesRegex(ValueError, 'texture byte limit'):
            api._texture(1, 2)

    def test_large_linear_view_retains_layout_and_byte_limits(self):
        tex = dict(width=16384, height=8192, pixelFormat=53, textureType=2, mipmapLevelCount=1,
                   arrayLength=1, storageMode=2, usage=3)
        parent = dict(device=1, length=512 << 20, storageMode=2)
        api = MetalABI.__new__(MetalABI)
        api.lib = object()
        api._linear_api = lambda: None
        api.vm = SimpleNamespace(handle=lambda ptr, kind: {1: 42, 2: tex, 3: parent}[ptr])
        api.inherit_linear_storage = False
        api.buffers, api.textures = {3: {}}, {}
        api.texture_bytes = api.live_texture_views = 0
        api.texture_handle_limit = 8
        api.texture_limit = parent['length'] - 1
        with self.assertRaisesRegex(ValueError, 'texture size'):
            api._texture(1, 2)
        with self.assertRaisesRegex(ValueError, 'texture byte limit'):
            api._texture(1, 2, linear=(3, 0, 65536))
        with self.assertRaisesRegex(ValueError, 'linear texture layout'):
            api._texture(1, 2, linear=(3, 4, 65536))
        parent['length'] *= 2
        tex['height'] += 1
        with self.assertRaisesRegex(ValueError, 'texture size'):
            api._texture(1, 2, linear=(3, 0, 65536))

    def test_managed_sync_preserves_stream_position_and_checks_ranges(self):
        tex = dict(width=13, height=9, pixelFormat=70, textureType=3,
                   mipmapLevelCount=4, arrayLength=2, device=3, storageMode=1)
        state = dict(device=3, records=[], status=0, encoder=8)
        api = MetalABI.__new__(MetalABI)
        held = []
        api.vm = SimpleNamespace(handle=lambda ptr, kind: {1: tex, 2: state}[ptr],
                                 encoder=SimpleNamespace(_hold=lambda cmd, ptr: held.append((cmd, ptr))))
        api.textures, api.buffer_textures = {1: 123}, {}
        partial = 'synchronizeTexture:slice:level:'
        for args in ((1, 2, 0), (1, 0, 4), (1, 0, 1 << 32), (9, 0, 0)):
            with self.assertRaises(ValueError):
                api._blit(8, 2, partial, args)
        for changed in (dict(device=4), dict(storageMode=0), dict(storageMode=2)):
            old = tex.copy()
            tex.update(changed)
            with self.assertRaisesRegex(ValueError, 'managed texture'):
                api._blit(8, 2, 'synchronizeResource:', (1,))
            tex.update(old)
        self.assertEqual((state['records'], held), ([], []))
        api._blit(8, 2, partial, (1, 1, 2))
        state['records'].append(Record(op=7))
        api._blit(8, 2, 'synchronizeResource:', (1,))
        self.assertEqual([r.op for r in state['records']], [49, 7, 48])
        self.assertEqual(state['records'][0].args[:2], [1, 2])
        self.assertEqual(state['textureDownloads'], [24, 1184])
        self.assertEqual(held, [(2, 1), (2, 1)])

    def test_linear_storage_sources_follow_the_last_successful_setter(self):
        api = MetalABI.__new__(MetalABI)
        desc = dict(storageMode=0)
        api.vm = SimpleNamespace(objects={1: ('MTLTextureDescriptor', desc, 1)})
        self.assertEqual(desc.get('_storageSource', 0), 0)
        api.send(1, 'setResourceOptions:', (0,))
        self.assertEqual(desc['_storageSource'], 2)
        api.send(1, 'setStorageMode:', (0,))
        self.assertEqual(desc['_storageSource'], 1)
        api.send(1, 'setUsage:', (1,))
        with self.assertRaises(ValueError):
            api.send(1, 'setResourceOptions:', (0x30,))
        self.assertEqual(desc['_storageSource'], 1)
        self.assertIs(api.send(1, '_storageSource', ()), NotImplemented)

    def test_linear_options_round_trip_and_reject_reserved_bits(self):
        desc = dict(storageMode=2)
        for cpu in range(2):
            for mode in range(3):
                for hazard in range(3):
                    options = cpu | mode << 4 | hazard << 8
                    set_options(desc, options)
                    self.assertEqual(resource_options(desc), options)
                    self.assertEqual(desc['storageMode'], mode)
                    self.assertEqual(desc.get('cpuCacheMode', 0), cpu)
                    self.assertEqual(desc.get('hazardTrackingMode', 0), hazard)
        old = desc.copy()
        for invalid in (2, 0x30, 0x40, 0x80, 0x300, 0x400, 1 << 40, -1):
            with self.assertRaises(ValueError):
                set_options(desc, invalid)
            self.assertEqual(old, desc)

    def test_linear_storage_inheritance_is_explicit_and_one_way(self):
        for req in range(3):
            for backing in range(3):
                for inherit in (False, True):
                    if req == backing or (req, backing, inherit) == (0, 1, True):
                        self.assertEqual(linear_storage(req, backing, inherit), backing)
                    else:
                        with self.assertRaisesRegex(ValueError, 'linear texture storage'):
                            linear_storage(req, backing, inherit)

    def test_linear_aliases_submit_one_copy_per_dirty_run(self):
        e = dict(handle=100, staging=101, dirty=[])
        api = MetalABI.__new__(MetalABI)
        api.buffers = {1: e}
        api.buffer_textures = {2: 1, 3: 1}
        api._modify_ranges(e, ((i, i+32) for i in (512, 1024, 1536)))
        api._modify(e, 512, 16)
        for resources in ((2,), (1, 2, 3), (2, 3)):
            records, entries = api.pending_uploads(resources)
            self.assertEqual([r.op for r in records], [1, 5, 5, 5, 4])
            self.assertEqual([(r.a, r.b, *r.args[:3]) for r in records[1:-1]],
                             [(101, 100, i, i, 32) for i in (512, 1024, 1536)])
            self.assertEqual(entries, [e])

    def test_gpu_diagnostics_only_expose_numeric_layout_and_fixed_categories(self):
        vm = SimpleNamespace(metal_abi=SimpleNamespace(last_linear=dict(
            usage=2, pitch=1024, bufferMode=1, width=-1, height=1 << 40, storageMode='hidden',
            name='hidden', address=1024)), trace=[], last_selectors=[],
            pipeline_failures=[dict(reason='Lowering(Access) hidden')])
        result = failure(vm, ValueError('hidden'))
        self.assertEqual(result['lastLinearTexture'], dict(usage=2, pitch=1024, bufferMode=1))
        self.assertEqual(result['pipelineCategory'], 'Lowering(Access)')
        self.assertNotIn('hidden', str(result))

    def test_launch_parameters_are_separate_from_geometry(self):
        import ctypes as ct
        enc = EncoderABI(None)
        inline = ct.create_string_buffer(b'xyz')
        data = Record(op=13, data=ct.addressof(inline), slot=3, length=3)
        records = [Record(op=2), data, Record(op=18), Record(op=19), Record(op=20), Record(op=4)]
        for record in records[2:5]:
            record.args[:6] = 4, 3, 2, 4, 2, 1
        enc._digest_launches(records)
        inline.value = b'abc'
        enc._digest_launches(records)
        records[2].args[0] = 5
        enc._digest_launches(records)
        first, second, third = enc.dispatch_log
        enc._completed_batch(records)
        self.assertEqual((enc.completed_dispatches, enc.indirect_grids, enc.direct_invocations),
                         (3, 1, 30+24*8))
        self.assertEqual(enc.direct_invocations, third['directInvocations'])
        self.assertEqual(first['count'], 3)
        self.assertEqual(first['directInvocations'], 24+24*8)
        self.assertEqual(first['inlineBindings'], 1)
        self.assertEqual(first['gridSha256'], second['gridSha256'])
        self.assertNotEqual(first['inlineSha256'], second['inlineSha256'])
        self.assertEqual(second['inlineSha256'], third['inlineSha256'])
        self.assertNotEqual(second['gridSha256'], third['gridSha256'])
        self.assertNotIn('xyz', str(first))
        self.assertEqual(first['unknownFunctions'], 3)
        self.assertIsNone(first['threadsSha256'])
        self.assertEqual(first['indirectGridDispatches'], 1)
        self.assertIsNone(first['functionSha256'])
        self.assertNotEqual(second['extentSha256'], third['extentSha256'])
        self.assertEqual(second['groupSha256'], third['groupSha256'])
        records[3].args[4] = 8
        enc._digest_launches(records)
        self.assertEqual(third['extentSha256'], enc.dispatch_log[-1]['extentSha256'])
        self.assertNotEqual(third['groupSha256'], enc.dispatch_log[-1]['groupSha256'])

    def test_bounded_grid_runs_and_comparison(self):
        enc = EncoderABI(None)
        enc.grid_runs = True
        def dispatch(op, size, width):
            r = Record(op=op)
            if op == 20:
                r.args[:4] = size, width, 1, 1
            else:
                r.args[:6] = size, 1, 1, width, 1, 1
            return r

        x = dispatch(18, 1024, 32)
        y = dispatch(19, 16, 64)
        indirect = dispatch(20, 8, 32)
        enc._digest_launches([x]*4 + [indirect])
        enc._digest_launches([x, y, dispatch(19, 16, 32), dispatch(18, 80, 16), indirect])
        a, b = enc.dispatch_log
        sample = dict(transferDigests=[], transferDigestsTruncated=False, submissions=1,
                      dispatchDigests=[a], dispatchDigestsTruncated=False,
                      managedUploadBytes=0, managedReadbackBytes=0, synchronizedBuffers=0,
                      hashedBuffers=0, dispatches=a['count'])
        check_transfers(sample)
        check_transfers(dict(sample, gridRunLimit=GRID_RUN_LIMIT))
        for bad in (dict(gridRunLimit=1), dict(gridRunLimit=GRID_RUN_LIMIT + 1),
                    dict(gridRunLimit=GRID_RUN_LIMIT, dispatchDigests=[dict(a, gridRuns=None)])):
            with self.assertRaises(ValueError):
                check_transfers(dict(sample, **bad))
        self.assertEqual(a['gridRuns'], [[4, 18, 1024, 1, 1, 32, 1, 1], [1, 20, 8, 32, 1, 1]])
        for row in a, b:
            verify_grid_runs(row)
        self.assertEqual(compare_grid_runs([(1, a)], [(1, b)]),
                         dict(equal=1, groupOnly=1, extentOnly=1, both=1, indirect=1))
        self.assertIsNone(compare_grid_runs([(1, a)], [(2, b)]))
        self.assertIsNone(compare_grid_runs([(1, a)], [(1, dict(b, gridRuns=None))]))
        for change in (dict(count=4), dict(gridSha256='0'*64), dict(threadsSha256='0'*64),
                       dict(directInvocations=1000), dict(gridRuns=[[0, 20, 0, 1, 2, 3]]),
                       dict(gridRuns=[[1, 19, 2**32, 1, 1, 32, 1, 1]])):
            with self.assertRaises(ValueError):
                verify_grid_runs(dict(a, **change))
        enc.grid_rows = 65536
        enc._digest_launches([x, y])
        self.assertEqual(len(enc.dispatch_log[-1]['gridRuns']), 2)
        enc.grid_rows = GRID_RUN_LIMIT-1
        enc._digest_launches([x, x])
        self.assertEqual(enc.grid_rows, GRID_RUN_LIMIT)
        self.assertEqual(enc.dispatch_log[-1]['gridRuns'][0][0], 2)
        enc._digest_launches([x])
        self.assertIsNone(enc.dispatch_log[-1]['gridRuns'])
        self.assertEqual(enc.dispatch_log[-1]['count'], 1)
        enc.grid_rows = GRID_RUN_LIMIT-1
        enc._digest_launches([x, x, y])
        self.assertIsNone(enc.dispatch_log[-1]['gridRuns'])
        self.assertEqual(enc.grid_rows, GRID_RUN_LIMIT)
        self.assertEqual(enc.dispatch_log[-1]['count'], 3)

    def test_effective_extent_and_binding_aliases(self):
        enc = EncoderABI(None)
        def launch(op, dims, a, b, offset=4, begin=2):
            records = [Record(op=begin), Record(op=12, slot=0, a=a), Record(op=12, slot=1, a=b),
                       Record(op=op), Record(op=4)]
            records[2].args[0] = offset
            records[3].args[:6] = dims
            enc._digest_launches(records)
            return enc.dispatch_log[-1]
        x = launch(18, (64, 16, 1, 8, 8, 1), 123456789, 987654321)
        y = launch(19, (4, 8, 1, 16, 2, 1), 101, 102)
        z = launch(19, (8, 4, 1, 16, 2, 1), 101, 101)
        self.assertEqual(x['directInvocations'], z['directInvocations'])
        self.assertEqual(x['threadsSha256'], y['threadsSha256'])
        self.assertNotEqual(x['extentSha256'], y['extentSha256'])
        self.assertNotEqual(y['threadsSha256'], z['threadsSha256'])
        self.assertEqual(x['bindingSha256'], y['bindingSha256'])
        self.assertNotEqual(y['bindingSha256'], z['bindingSha256'])
        self.assertNotEqual(x['bindingSha256'], launch(18, (64, 16, 1, 8, 8, 1), 1, 2, 0)['bindingSha256'])
        concurrent = launch(18, (64, 16, 1, 8, 8, 1), 1, 2, begin=56)
        self.assertNotEqual(x['bindingSha256'], concurrent['bindingSha256'])
        self.assertNotIn('123456789', str(x))

    def test_pipeline_inputs_separated_by_type_and_private(self):
        from reflection import constant_key
        from pipeline_abi import launch_key
        constants = {'privateName': (29, b'abcd'), 1: (53, b'\x01')}
        key = constant_key(constants)
        self.assertEqual(key, constant_key(dict(reversed(list(constants.items())))))
        self.assertNotEqual(constant_key(constants, ordered=True),
                            constant_key(dict(reversed(list(constants.items()))), ordered=True))
        self.assertNotEqual(key, constant_key({'privateName': (33, b'abcd'), 1: (53, b'\x01')}))
        self.assertNotEqual(key, constant_key({'privateName': (29, b'abcd'), '1': (53, b'\x01')}))
        vm = SimpleNamespace(function_records={2: dict(sha256='e'*64, version='2.3', fastMath=False)},
                             metal_functions={2:'privateFunction'}, pipeline=SimpleNamespace(launch_keys={}))
        enc = EncoderABI(vm)
        records = [Record(op=2), Record(op=11, a=987654321), Record(op=18), Record(op=4)]
        records[2].args[:6] = (16, 1, 1, 16, 1, 1)
        for value, width in [(key, 32), (None, 32), (None, 64)]:
            vm.pipeline.launch_keys[987654321] = launch_key(
                vm, 2, value, dict(threadExecutionWidth=width, maxTotalThreadsPerThreadgroup=1024))
            enc._digest_launches(records)
        first, second, third = enc.dispatch_log
        self.assertEqual(first['unknownFunctions'], 0)
        self.assertEqual(first['functionSha256'], third['functionSha256'])
        self.assertNotEqual(first['constantSha256'], second['constantSha256'])
        self.assertEqual(first['limitsSha256'], second['limitsSha256'])
        self.assertNotEqual(second['limitsSha256'], third['limitsSha256'])

        def launch(**changes):
            vm.function_records[2].update(changes)
            vm.pipeline.launch_keys[987654321] = launch_key(
                vm, 2, key, dict(threadExecutionWidth=32, maxTotalThreadsPerThreadgroup=1024))
            enc._digest_launches(records)
            return enc.dispatch_log[-1]

        alternate = launch(version='3.1')
        self.assertNotEqual(first['functionSha256'], alternate['functionSha256'])
        self.assertEqual(first['sourceFunctionSha256'], alternate['sourceFunctionSha256'])
        for changes in (dict(fastMath=True), dict(fastMath=False, macroSha256='b'*64),
                        dict(optimization='-O2'), dict(sha256='d'*64)):
            self.assertNotEqual(launch(**changes)['sourceFunctionSha256'], first['sourceFunctionSha256'])
        self.assertNotIn('sourceFunctionSha256', launch(binary=True))
        self.assertNotIn('private', str(enc.dispatch_log))
        self.assertNotIn('987654321', str(enc.dispatch_log))

    def test_upload_exactly_the_modified_ranges(self):
        e = dict(handle=100, staging=101, dirty=[])
        api = MetalABI.__new__(MetalABI)
        api.buffers = {1: e, 2: dict(handle=102)}
        for start, size in [(20, 3), (2, 4), (19, 2), (6, 3), (15, 0)]:
            api._modify(e, start, size)
        self.assertEqual(e['dirty'], [(2, 9), (19, 23)])
        records, entries = api.pending_uploads({1, 2, 3})
        self.assertEqual([r.op for r in records], [1, 5, 5, 4])
        self.assertEqual([(r.a, r.b, *r.args[:3]) for r in records[1:3]],
                         [(101, 100, 2, 2, 7), (101, 100, 19, 19, 4)])
        self.assertEqual(entries, [e])
        self.assertTrue(e['dirty'])  # cleared only after a successful wait
        self.assertEqual(api.pending_uploads({2}), ([], []))

    def test_private_readback_capture_is_bounded_and_deduplicated(self):
        from unittest.mock import patch
        from readback import ReadbackCapture, LIMIT
        def no_copy():
            self.fail('unnecessary copy')
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/'capture'
            capture = ReadbackCapture(folder)
            raw = b'private'
            digest = hashlib.sha256(raw).hexdigest()
            with self.assertRaisesRegex(ValueError, 'changed'):
                capture.add(digest, len(raw), lambda: raw[::-1])
            with self.assertRaisesRegex(ValueError, 'changed'):
                capture.add('../unsafe', len(raw), lambda: raw)
            capture.add(digest, len(raw), lambda: raw)
            capture.add(digest, len(raw), no_copy)
            capture.add('a'*64, LIMIT+1, no_copy)
            with patch('readback.CAPTURE_BYTES', len(raw)):
                capture.add('b'*64, 1, no_copy)
            with patch('readback.CAPTURE_FILES', 1):
                capture.add('c'*64, 1, no_copy)
            self.assertEqual((folder/(digest+'.readback')).read_bytes(), raw)
            self.assertEqual((folder/'.gitignore').read_text(), '*\n')
            self.assertEqual(len(list(folder.iterdir())), 2)
            s = capture.summary()
            self.assertEqual([s[k] for k in ('files', 'bytes', 'duplicates', 'oversized', 'skipped')],
                             [1, len(raw), 1, 1, 2])
            self.assertNotIn('private', str(s))
            with self.assertRaises(ValueError):
                ReadbackCapture(folder)

    def test_transfer_digests_cross_chunk_boundary(self):
        import ctypes as ct
        enc = EncoderABI(None)
        enc.transfer_log = []
        data = bytes(range(251))*8683
        src = ct.create_string_buffer(data)
        address = ct.addressof(src)
        enc._digest_transfer('upload', address, len(data)-123, 117)
        control = hashlib.sha256()
        enc._digest_transfer('readback', address, len(data), cumulative=control)
        self.assertEqual(enc.transfer_log[0]['sha256'], hashlib.sha256(data[117:-6]).hexdigest())
        self.assertEqual(enc.transfer_log[1]['sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(control.digest(), hashlib.sha256(struct.pack('<Q', len(data))+data).digest())

    def test_split_between_encoders_only(self):
        def encoder(op):
            dispatch = Record(op=op)
            dispatch.args[:6] = 4, 1, 1, 2, 1, 1
            return [Record(op=2), Record(op=11), dispatch, Record(op=4)]
        ops = encoder(18) + encoder(18) + encoder(19) + encoder(20)
        batches = list(compute_batches(ops, 8))
        self.assertEqual([len(b) for b in batches], [8, 4, 4])
        self.assertEqual(sum(batches, []), ops)
        concurrent = [Record(op=56), *encoder(19)[1:-1], Record(op=21), *encoder(20)[1:]]
        combined = encoder(18) + concurrent + encoder(19)
        batches = list(compute_batches(combined, 8))
        self.assertEqual(batches, [combined[:4], concurrent, combined[-4:]])
        mixed = ops + [Record(op=1), Record(op=4)]
        self.assertEqual(list(compute_batches(mixed, 8)), [mixed])
        self.assertEqual(list(compute_batches([])), [[]])


if __name__ == '__main__':
    unittest.main()
