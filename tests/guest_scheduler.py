"""Real Unicorn preemption tests for the opt-in LibSystem scheduler."""

from collections import defaultdict
from itertools import product
from pathlib import Path
import struct
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from guest_compares import Guest, LEFT, RIGHT, RETURN, X0
from unicorn.arm64_const import UC_ARM64_REG_X19 as X19, UC_ARM64_REG_LR as LR, UC_ARM64_REG_X16 as X16
from unicorn.arm64_const import UC_ARM64_REG_SP as SP, UC_ARM64_REG_NZCV as NZCV
from threads import Thread, Threads
from dispatch_queue import DispatchQueues
import clocks

from native_gate import HASH_ARITY

SWIFT_RUNTIME = Path(__file__).resolve().parents[1] / 'pebble-lab/build/swiftCore.dll'
CODE = 0x30000
DATA_INDEX = '$s10Foundation4DataV15_RepresentationOys5UInt8VSicig'
STRING_COMPARE = '$ss27_stringCompareWithSmolCheck__9expectingSbs11_StringGutsV_ADs01_G16ComparisonResultOtF'


class SchedulerGuest(Guest):
    def __init__(self, timed=True, fast=True, native=False, resources=False, *, cpu_model=None):
        super().__init__(fast, timed=timed, native=native, resources=resources, cpu_model=cpu_model, symbols=(
            '_dyld_register_func_for_add_image', 'lab_image_added',
            'fgetc', 'flockfile', 'funlockfile', 'bsearch', 'lab_compare_done', 'qsort',
            'vDSP_vadd', 'vDSP_maxv', 'vDSP_vsmul', 'memset_pattern16',
            'probe', 'snprintf', 'usleep', 'poll', 'recv', 'accept', 'fread', 'strncmp', '__chkstk_darwin', 'malloc', 'free', 'cos', 'cosf',
            'sin', 'sinf', 'pow', 'powf', 'ldexp', 'ldexpf', '__sincos_stret', '__sincosf_stret',
            'pthread_mutex_lock', 'pthread_mutex_unlock', 'pthread_mutex_trylock',
            'pthread_cond_signal', 'pthread_cond_broadcast', 'pthread_cond_wait',
            'pthread_rwlock_init', 'pthread_rwlock_destroy', 'pthread_rwlock_rdlock', 'pthread_rwlock_tryrdlock',
            'pthread_rwlock_wrlock', 'pthread_rwlock_trywrlock', 'pthread_rwlock_unlock',
            'pthread_self', 'pthread_mach_thread_np',
            'os_unfair_lock_lock', 'os_unfair_lock_unlock', 'os_unfair_lock_trylock',
            '_Znwm', '_Znam', '_ZdlPv', '_ZdaPv',
            'objc_msgSend', 'objc_msgSendSuper2', 'objc_retain', 'objc_release', 'objc_storeStrong',
            'objc_autoreleaseReturnValue', 'objc_retainAutoreleasedReturnValue',
            'swift_bridgeObjectRetain', 'swift_bridgeObjectRelease', 'swift_beginAccess', 'swift_endAccess',
            DATA_INDEX, STRING_COMPARE, *HASH_ARITY, '_tlv_bootstrap',
            'pthread_getspecific', 'pthread_setspecific', 'mach_absolute_time', 'mach_continuous_time',
            'gettimeofday', 'clock_gettime', 'clock_gettime_nsec_np', 'objc_unsafeClaimAutoreleasedReturnValue',
            'pthread_join', 'pthread_exit', 'pthread_cond_timedwait', 'pthread_cond_timedwait_relative_np',
            'dispatch_time', 'dispatch_walltime', 'dispatch_semaphore_wait', 'dispatch_semaphore_signal',
        ))
        self.uc.mem_map(CODE, 4096, 5)
        self.pools = []
        self.audio = self.foundation = None
        self.callbacks = SimpleNamespace(continuations=[], metal_stack=[], deallocators=[], functions=set())
        self.exit_status = None
        self.abi = SimpleNamespace(
            functions=set(), put=lambda addr, fmt, n: self.uc.mem_write(addr, struct.pack('<' + fmt, n))
        )
        self.scheduler = self.extension.threads = Threads(self, 0)
        self.results = defaultdict(list)
        self.delay = False
        self.pause = False
        self.tail = False
        self.restore = False
        self.n = 0
        self.uc.reg_write_batch(
            [(X19, LEFT), (X19 + 3, self.stubs['_probe']), (X19 + 5, RETURN), (LR, RETURN)]
        )
        # loop: mov x0,x23 ; blr x22 ; add x25,x25,x0 ; subs x23,x23,1 ; b.ne loop ; ret x24
        self.code(0, 0xAA1703E0, 0xD63F02C0, 0x8B000339, 0xF10006F7, 0x54FFFF81, 0xD65F0300)
        self.code(64, 0x91001C00, 0xD65F03C0)  # add x0,x0,#7 ; ret
        self.code(96, 0x91002400, 0x17FFFFE9)  # add x0,x0,#9 ; b CODE+8
        # Initialize per-thread counter and sum, preserve LR, branch to loop.
        self.code(160, 0xAA0003F7, 0xD2800019, 0xAA1E03F8, 0x17FFFFD5)
        self.code(192, 0xF9400260, 0xB4FFFFE0, 0xD65F0300)  # spin until a worker writes 1
        self.code(208, 0xD2800020, 0xF9000260, 0xD65F03C0)  # store 1 then return
        self.code(224, 0xD4001001, 0xD65F03C0)  # svc #0x80 ; ret
        self.code(240, 0xD2800000, 0xD63F02C0, 0xD65F02A0)  # join workers and return via x21

    def code(self, offset, *words):
        self.uc.mem_write(CODE + offset, struct.pack('<%dI' % len(words), *words))

    def worker(self, offset, arg):
        # pthread_create normally calls pause inside a guest trap. Test setup
        # creates all workers before run() and lets the scheduler start them.
        result = self.scheduler.call('pthread_create', RIGHT, 0, CODE + offset, arg)
        if result:
            raise RuntimeError('worker creation failed')

    def service(self, name, a, *args):
        if name != 'probe':
            return super().service(name, a, *args)
        thread = self.scheduler.current.ident
        if a == 0 and thread == 1:
            if any(len(self.results[i]) < self.n for i in range(2, 5)):
                self.scheduler.pause('join')
            return 0
        values = self.results[thread]
        expected = (self.n * 3 if thread == 1 else self.n) - len(values)
        if a != expected:
            raise AssertionError(f'import replay or bad context in thread {thread}, {a} != {expected}')
        values.append(a)
        if a == 1 and thread != 1 and all(len(self.results[i]) == self.n for i in range(2, 5)):
            self.scheduler.wake(('join',))
        if self.delay and len(values) == 2:
            time.sleep(0.075)  # Must exceed the 25 ms wall-clock slice.
        if self.pause and len(values) % 13 == 0:
            self.scheduler.call('usleep', 1, 0, 0, 0)
        if self.tail:
            return self.branch(CODE + 64, a + 100)
        if self.restore:
            self.uc.reg_write(LR, CODE + 96)
        return a + 100


class RunLoopTests(unittest.TestCase):
    def setUp(self):
        from swift_abi import SwiftABI
        vm = self.vm = SchedulerGuest()
        vm.native_resource_type = type(None)
        vm.abi.get = SwiftABI.get.__get__(vm)
        vm.abi.immortal = vm.swift = vm.objc.records = {}
        vm.objc.drop_refs = lambda p: None
        vm.metal_labels = {}
        vm.pipeline = None
        slots = iter(range(LEFT+512, LEFT+4096, 32))
        vm.alloc = lambda n: next(slots)
        vm.event_gate = RETURN
        vm.kit.application = vm.obj('NSApplication', dict(delegate=0))
        vm.kit._doubles = lambda n: [0., 0.]
        vm.callbacks.copy_then = lambda p, cb: cb(p)
        self.discarded = []
        vm.callbacks.discard_handlers = self.discarded.extend
        vm.scheduler.current = vm.scheduler.main
        self.mode = vm.obj('NSString', 'kCFRunLoopCommonModes')
        self.loop = self.cf('CFRunLoopGetCurrent')
        vm.abi.put(LEFT+16, 'Q', CODE+64)

    def cf(self, name, *args):
        from corefoundation import call
        return call(self.vm.extension, name, *args, *([0] * (8-len(args))))

    def test_run_loop_manual_source_coalesces_and_holds_context(self):
        from cf_loop import pump
        from guest_compares import PC
        vm = self.vm
        info = vm.obj('NSString', 'context')
        vm.imports = {CODE+16: '_CFRetain', CODE+20: '_CFRelease'}
        vm.uc.mem_write(RIGHT, struct.pack('<10Q', 0, info, CODE+16, CODE+20, 0, 0, 0, 0, 0, CODE+64))
        source = self.cf('CFRunLoopSourceCreate', 0, 7, RIGHT)
        self.assertEqual(vm.objects[info][2], 2)
        for _ in range(2):
            self.cf('CFRunLoopAddSource', self.loop, source, self.mode)
            self.cf('CFRunLoopSourceSignal', source)
        self.assertEqual(vm.objects[source][2], 2)
        self.assertEqual(self.cf('CFRunLoopContainsSource', self.loop, source, self.mode), 1)
        self.assertEqual(self.cf('CFRunLoopSourceGetOrder', source), 7)
        pump(vm)
        self.assertEqual(vm.uc.reg_read(X0), info)
        self.assertEqual(vm.uc.reg_read(PC), CODE+64)
        self.assertFalse(vm.handle(source, 'CFRunLoopSource')['signaled'])
        vm.uc.emu_start(CODE+64, RETURN)
        self.cf('CFRunLoopSourceInvalidate', source)
        self.assertFalse(self.cf('CFRunLoopContainsSource', self.loop, source, self.mode))
        self.assertFalse(self.cf('CFRunLoopSourceIsValid', source))
        self.cf('CFRelease', source)
        self.cf('CFRunLoopWakeUp', self.loop)
        pump(vm)
        self.assertNotIn(source, vm.objects)
        self.assertEqual(vm.objects[info][2], 1)

    def test_guest_pressure_is_masked_and_edge_triggered(self):
        from dispatch_data import DispatchData
        vm = self.vm
        service = vm.extension.dispatch_data = DispatchData(vm.extension)
        service.pressure_type = RIGHT
        queue = vm.obj('OS_dispatch_queue', {})
        vm.foundation = SimpleNamespace(main_queue=queue)
        events = []
        vm.callbacks.enqueue_main = events.append
        source = service.call('dispatch_source_create', RIGHT, 0, 3, queue)
        def send(name, arg=0):
            return service.call('dispatch_'+name, source, arg, 0, 0)
        send('source_set_event_handler', LEFT)
        send('activate')
        for level in (2, 2, 4, 1):
            service.pressure(level)
        self.assertEqual(events, [LEFT, LEFT])
        self.assertEqual(send('source_get_data'), 1)
        send('source_cancel')
        service.pressure(2)
        self.assertTrue(send('source_testcancel'))
        self.assertEqual(events, [LEFT, LEFT])
        vm.ref(source, -1)
        self.assertFalse(service.sources)
        self.assertEqual(self.discarded, [LEFT])

    def test_observer_runs_guest_and_is_live_during_removal(self):
        from cf_loop import pump
        from guest_compares import PC
        from guest_errors import EventLoopReady
        vm = self.vm
        ptr = self.cf('CFRunLoopObserverCreateWithHandler', 0, 32, 1, 0, LEFT)
        for _ in range(2):
            self.cf('CFRunLoopAddObserver', self.loop, ptr, self.mode)
        self.cf('CFRelease', ptr)
        pump(vm)
        self.assertEqual(vm.uc.reg_read(X0+1), ptr)
        self.assertEqual(vm.uc.reg_read(X0+2), 32)
        vm.uc.emu_start(vm.uc.reg_read(PC), RETURN)
        self.assertEqual(vm.uc.reg_read(X0), LEFT+7)
        self.cf('CFRunLoopWakeUp', self.loop)
        pump(vm)
        self.assertEqual(vm.uc.reg_read(PC), RETURN)
        pump(vm)
        self.cf('CFRunLoopRemoveObserver', self.loop, ptr, self.mode)
        self.assertIn(ptr, vm.objects)
        with self.assertRaises(EventLoopReady):
            pump(vm)
        self.assertNotIn(ptr, vm.objects)
        self.assertEqual(self.discarded, [LEFT])

    def test_objc_timer_runs_once_per_tick_and_owns_its_target(self):
        import cf_loop
        import time
        vm = self.vm
        target = vm.obj('NSObject')
        vm.objc.selector_name = lambda op: 'step:'
        vm.objc.resolve = lambda receiver, op: CODE+64 if (receiver, op) == (target, 'step:') else 0
        vm.objc.sel = lambda name: RIGHT
        obj = cf_loop.selector_timer(vm, .25, target, RIGHT, 0, True)
        ptr = vm.obj('NSTimer', obj)
        for mode in (*cf_loop.MODES, cf_loop.MODES[0]):
            cf_loop.add_timer(vm, self.loop, ptr, mode)
        self.assertEqual(vm.objects[ptr][2], 3)
        vm.ref(target, -1)
        vm.ref(ptr, -1)
        vm.uc.reg_write(LR, CODE+96)
        cf_loop.run(vm, self.loop)
        for _ in range(2):
            obj['deadline'] = time.monotonic() - 1
            cf_loop.pump(vm)
            self.assertEqual(vm.uc.reg_read(X0), target)
            self.assertEqual(vm.uc.reg_read(X0+2), ptr)
            self.assertGreater(obj['deadline'], time.monotonic()-.01)
        cf_loop.invalidate(vm, ptr, obj)
        self.assertEqual(cf_loop.pump(vm), 0)
        self.assertEqual(vm.uc.reg_read(LR), CODE+96)
        self.assertNotIn(ptr, vm.objects)
        self.assertNotIn(target, vm.objects)

    def test_initial_activation_runs_once_on_active_key_window_before_input(self):
        from cf_loop import pump
        vm, system = self.vm, self.vm.extension
        vm.abi.functions = set()
        app = vm.kit.application
        state = vm.handle(app, 'NSApplication')
        state.update(running=True, delegate=LEFT)
        info = dict(visible=True, keyWindow=False, delegate=RIGHT)
        guest = vm.obj('NSWindow', info)
        preview = system.drawable_preview = SimpleNamespace(
            window=SimpleNamespace(hwnd=1, guest=guest, events=[]), keyboard=True)
        calls = []
        def notify(observers, name, sender, *, delegate, action):
            self.assertTrue(vm.pools)
            self.assertTrue(state['active'])
            calls.append((sender, name, delegate, action))
            return vm.branch(CODE+64)
        vm.kit.post_notification = notify
        self.assertEqual(pump(vm), 0)
        self.assertFalse(calls)
        info['keyWindow'] = True
        for i in range(3):
            self.assertIsNone(pump(vm))
            self.assertEqual(len(calls), i+1)
            self.assertEqual(len(vm.pools), 1)
        self.assertEqual(pump(vm), 0)
        self.assertFalse(vm.pools)
        self.assertEqual(pump(vm), 0)
        self.assertEqual(calls, [
            (app, 'NSApplicationDidBecomeActiveNotification', LEFT, 'applicationDidBecomeActive:'),
            (guest, 'NSWindowDidBecomeMainNotification', RIGHT, 'windowDidBecomeMain:'),
            (guest, 'NSWindowDidBecomeKeyNotification', RIGHT, 'windowDidBecomeKey:')])
        self.assertFalse(preview.window.events)

    def test_virtual_key_window_activates_before_first_drawable(self):
        from cf_loop import pump
        vm, system = self.vm, self.vm.extension
        vm.abi.functions = set()
        app = vm.kit.application
        state = vm.handle(app, 'NSApplication')
        state.update(running=True, active=False)
        info = dict(visible=True, keyWindow=True)
        guest = vm.obj('NSWindow', info)
        vm.kit.window_order = [0, RIGHT, guest]
        from guest_errors import EventLoopReady
        system.drawable_preview = SimpleNamespace(window=None, keyboard=True)
        calls = []

        def notify(observers, name, sender, *, delegate, action):
            self.assertTrue(state['active'])
            calls.append((sender, action))
            return 0

        vm.kit.post_notification = notify
        for obj, key, value in ((state, 'running', False), (state, 'hidden', True),
                                (state, 'activationPolicy', 2), (info, 'visible', False),
                                (info, 'keyWindow', False), (info, 'miniaturized', True)):
            old = obj.get(key)
            obj[key] = value
            with self.assertRaises(EventLoopReady):
                pump(vm)
            self.assertFalse(calls or state['active'])
            obj[key] = old
        with self.assertRaises(EventLoopReady):
            pump(vm)
        self.assertTrue(state['active'])
        system.drawable_preview.window = SimpleNamespace(hwnd=1, guest=guest, events=[])
        state['active'] = False
        self.assertEqual(pump(vm), 0)
        self.assertFalse(state['active'] or vm.pools)
        self.assertEqual(calls, [(app, 'applicationDidBecomeActive:'),
                                 (guest, 'windowDidBecomeMain:'), (guest, 'windowDidBecomeKey:')])

    def test_live_swapchain_keeps_appkit_polling_without_spinning(self):
        from cf_loop import pump
        from guest_errors import EventLoopReady
        vm, system = self.vm, self.vm.extension
        app = vm.handle(vm.kit.application, 'NSApplication')
        app['running'] = True
        window = SimpleNamespace(hwnd=7, events=[])
        system.drawable_preview = SimpleNamespace(window=window, keyboard=True)
        with patch('cf_loop.time.monotonic', return_value=10.0):
            self.assertEqual(pump(vm), 0)
            self.assertEqual(system.threads.main.wait, ('sleep', 10.025))
            self.assertEqual(vm.uc.reg_read(LR), vm.event_gate)
            system.threads.main.wait = ()
            self.cf('CFRunLoopWakeUp', self.loop)
            self.assertIsNone(pump(vm))
            self.assertFalse(system.threads.main.wait)
            timer = self.cf('CFRunLoopTimerCreateWithHandler', 0, 0, 0, LEFT)
            self.cf('CFRunLoopAddTimer', self.loop, timer, self.mode)
            vm.handle(timer, 'CFRunLoopTimer')['deadline'] = 10.01
            self.assertEqual(pump(vm), 0)
            self.assertEqual(system.threads.main.wait, ('sleep', 10.01))
            self.cf('CFRunLoopTimerInvalidate', timer)
        window.hwnd = None
        with self.assertRaises(EventLoopReady):
            pump(vm)

    def test_expired_timer_fires_once_and_delegate_controls_exit(self):
        from cf_loop import pump
        from guest_compares import PC
        from guest_errors import EventLoopReady
        vm = self.vm
        timer = self.cf('CFRunLoopTimerCreateWithHandler', 0, 0, 0, LEFT)
        self.cf('CFRunLoopAddTimer', self.loop, timer, self.mode)
        pump(vm)
        self.assertEqual(vm.uc.reg_read(X0+1), timer)
        self.cf('CFRunLoopTimerInvalidate', timer)
        self.cf('CFRelease', timer)
        with self.assertRaises(EventLoopReady):
            pump(vm)
        self.assertNotIn(timer, vm.objects)
        app = vm.handle(vm.kit.application, 'NSApplication')
        app.update(terminationRequested=True, delegate=LEFT+64)
        vm.objc.sel = lambda key: RIGHT
        vm.objc.resolve = lambda obj, key: CODE + (64 if 'Should' in key else 96)
        pump(vm)
        self.assertEqual(vm.uc.reg_read(PC), CODE+64)
        vm.uc.reg_write(X0, 0)
        with self.assertRaises(EventLoopReady):
            pump(vm)
        self.assertFalse(app['terminationRequested'])
        app['terminationRequested'] = True
        pump(vm)
        vm.uc.reg_write(X0, 1)
        pump(vm)
        self.assertEqual(vm.uc.reg_read(PC), CODE+96)
        pump(vm)
        self.assertEqual(vm.exit_status, 0)

    def test_key_event_pairs_reach_guest_responder_at_present_boundaries(self):
        from cf_loop import pump
        from guest_errors import EventLoopReady
        from runner import key_events
        self.assertEqual(key_events(['3-7:up']), [(3, True, 126, '\uf700'), (7, False, 126, '\uf700')])
        self.assertEqual(key_events(['1:S', '3:a']), [(1, True, 1, 's'), (2, False, 1, 's'),
                                                    (3, True, 0, 'a'), (4, False, 0, 'a')])
        self.assertEqual(key_events(['4:2', '7:6']), [(4, True, 19, '2'), (5, False, 19, '2'),
                                                    (7, True, 22, '6'), (8, False, 22, '6')])
        for bad in [['1:quit'], ['1:return', '2:space'], ['-2:down'], ['4:left', '0:up'],
                    ['2-1:up'], ['3-3:space'], ['1-7:left', '6:right']]:
            with self.assertRaises(ValueError):
                key_events(bad)
        vm, system = self.vm, self.vm.extension
        vm.abi.functions = set()
        vm.encoder = SimpleNamespace(presented=1)
        system.key_events, system.keys_sent = key_events(['2:Return']), 0
        vm.kit.message = lambda p, name: dict(keyWindow=LEFT, firstResponder=RIGHT)[name]
        vm.objc.resolve = lambda p, op: CODE+64 if p == RIGHT else 0
        vm.objc.sel = lambda op: {'keyDown:': 55, 'keyUp:': 56}[op]
        with self.assertRaises(EventLoopReady):
            pump(vm)
        self.assertEqual(system.keys_sent, 0)
        for n in (2, 3):
            vm.encoder.presented = n
            pump(vm)
            self.assertEqual(vm.uc.reg_read(X0), RIGHT)
            self.assertEqual(vm.uc.reg_read(X0+1), 53+n)
            event = vm.uc.reg_read(X0+2)
            data = vm.handle(event, 'NSEvent')
            self.assertEqual((data['keyCode'], data['type']), (36, n+8))
            with self.assertRaises(EventLoopReady):
                pump(vm)
            self.assertNotIn(event, vm.objects)
        self.assertEqual(system.keys_sent, 2)
        self.assertFalse(system.key_events)

    def test_carbon_event_clock_uses_media_time_seconds(self):
        from unicorn.arm64_const import UC_ARM64_REG_D0
        vm = self.vm
        vm.abi.functions = set()
        with patch('time.perf_counter', return_value=12.125):
            for name in ('GetCurrentEventTime', 'CACurrentMediaTime'):
                self.assertEqual(vm.service(name, *([0]*8)), 0)
                self.assertEqual(struct.pack('<Q', vm.uc.reg_read(UC_ARM64_REG_D0)), struct.pack('<d', 12.125))

    def test_application_key_poll_respects_masks_and_dequeue(self):
        from cf_loop import poll_event, dispatch_event
        from runner import key_events
        vm, system = self.vm, self.vm.extension
        vm.abi.functions = set()
        vm.encoder = SimpleNamespace(presented=1)
        system.key_events, system.keys_sent = key_events(['2:tab']), 0
        vm.kit.message = lambda p, name: dict(keyWindow=LEFT, firstResponder=RIGHT)[name]
        vm.objc.resolve = lambda p, op: CODE+64 if p == RIGHT else 0
        vm.objc.sel = lambda op: {'keyDown:': 55, 'keyUp:': 56}[op]
        pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
        def poll(mask=-1, dequeue=True):
            return poll_event(vm, vm.kit.application, mask, dequeue)
        self.assertEqual(poll(), 0)
        vm.encoder.presented = 2
        self.assertEqual(poll(1 << 11), 0)
        peek = poll(1 << 10, False)
        self.assertEqual(vm.handle(peek, 'NSEvent')['keyCode'], 48)
        self.assertEqual(system.keys_sent, 0)
        down = poll()
        self.assertEqual(vm.handle(down, 'NSEvent')['characters'], '\t')
        dispatch_event(vm, down)
        self.assertEqual(vm.uc.reg_read(X0), RIGHT)
        self.assertEqual(vm.uc.reg_read(X0+1), 55)
        self.assertEqual(vm.uc.reg_read(X0+2), down)
        self.assertEqual(poll(), 0)
        vm.encoder.presented = 3
        up = poll(1 << 11)
        dispatch_event(vm, up)
        self.assertEqual(vm.uc.reg_read(X0+1), 56)
        self.assertEqual(system.keys_sent, 2)
        self.assertEqual(poll(), 0)
        vm.service('objc_autoreleasePoolPop', pool, *([0]*7))
        self.assertTrue(all(event not in vm.objects for event in (peek, down, up)))

    def test_live_keyboard_events_reach_the_guest_outside_win32_callbacks(self):
        from cf_loop import pump
        from drawable_preview import DrawablePreview
        from guest_errors import EventLoopReady
        from collections import deque
        vm, system = self.vm, self.vm.extension
        vm.abi.functions = set()
        vm.encoder = SimpleNamespace(presented=1)
        vm.kit.message = lambda p, name: dict(keyWindow=LEFT, firstResponder=RIGHT)[name]
        vm.objc.resolve = lambda p, op: CODE+64 if p == RIGHT else 0
        vm.objc.sel = lambda op: {'keyDown:': 55, 'keyUp:': 56}[op]
        record = {}
        preview = system.drawable_preview = DrawablePreview(vm, record, [])
        preview.window = SimpleNamespace(events=deque([
            ('keyDown:', 36, 0),
            ('keyUp:', 36, 0), ('keyDown:', 0, dict(characters='A', modifierFlags=1 << 17))]))
        for op, code, text, flags in ((55, 36, '\r', 0), (56, 36, '\r', 0), (55, 0, 'A', 1 << 17)):
            pump(vm)
            self.assertEqual(vm.uc.reg_read(X0), RIGHT)
            self.assertEqual(vm.uc.reg_read(X0+1), op)
            state = vm.handle(vm.uc.reg_read(X0+2), 'NSEvent')
            self.assertEqual((state['keyCode'], state['characters'], state['modifierFlags']), (code, text, flags))
        self.assertEqual(record['swapchain']['keyEvents'], 3)
        with self.assertRaises(EventLoopReady):
            pump(vm)

    def test_preview_pump_delivers_mouse_and_skips_unhandled_events(self):
        from cf_loop import pump
        from collections import deque
        from drawable_preview import DrawablePreview
        from guest_errors import EventLoopReady
        vm, system = self.vm, self.vm.extension
        vm.abi.functions = set()
        vm.encoder = SimpleNamespace(presented=1)
        vm.cg = SimpleNamespace(functions=set())
        screen = vm.obj('NSScreen', {'frame': (0, 0, 1200, 900)})
        guest = vm.obj('NSWindow', {'frame': (5, 10, 400, 200)})
        vm.kit.message = lambda p, name: dict(keyWindow=guest, contentView=RIGHT, screen=screen)[name]
        vm.objc.resolve = lambda p, op: CODE+64 if p == RIGHT and op == 'mouseDown:' else 0
        vm.objc.sel = lambda op: 55 if op == 'mouseDown:' else 0
        preview = system.drawable_preview = DrawablePreview(vm, {}, [])
        preview.window = SimpleNamespace(guest=guest, drawable_size=(800, 400),
                                         events=deque([('mouseMoved:', 28, 38), ('mouseDown:', 30, 40)]))
        pump(vm)
        self.assertEqual(preview.stats['unhandledEvents'], 1)
        pump(vm)
        event = vm.uc.reg_read(X0+2)
        self.assertEqual(vm.uc.reg_read(X0), RIGHT)
        self.assertEqual(vm.uc.reg_read(X0+1), 55)
        self.assertEqual(vm.handle(event, 'NSEvent')['locationInWindow'], (15., 180.))
        self.assertEqual(vm.cg.cursor, (20., 710.))
        with self.assertRaises(EventLoopReady):
            pump(vm)
        self.assertNotIn(event, vm.objects)
        self.assertEqual(preview.stats['pointerEvents'], 2)

    def test_null_dictionary_callbacks_preserve_pointer_keys_and_borrow_values(self):
        vm = self.vm
        key = vm.obj('NSString', 'family')
        other = vm.obj('NSString', 'family')
        value = vm.obj('NSString', 'Test')
        source = self.cf('CFDictionaryCreateMutable', 0, 0, 0, 0)
        self.cf('CFDictionarySetValue', source, key, value)
        self.cf('CFDictionaryAddValue', source, other, RIGHT)
        copied = self.cf('CFDictionaryCreateMutableCopy', 0, 0, source)
        self.cf('CFRelease', source)
        self.assertEqual(self.cf('CFDictionaryGetValue', copied, key), value)
        self.assertEqual(self.cf('CFDictionaryGetValue', copied, other), RIGHT)
        self.cf('CFRelease', copied)
        self.assertEqual(vm.objects[value][2], 1)


class SchedulerTests(unittest.TestCase):
    def test_foundation_lock_waiters_and_ui_handoff(self):
        from appkit import AppKit
        vm = SchedulerGuest()
        kit = AppKit.__new__(AppKit)
        kit.vm = vm
        vm.objects[LEFT] = ['NSLock', None, 1]
        kit._initialize(LEFT)
        state = vm.objects[LEFT][1]['guard']
        s = vm.scheduler
        first = s.main
        second = s.threads[2] = Thread(2, 0, 0, 0)
        third = s.threads[3] = Thread(3, 0, 0, 0)
        vm.window = SimpleNamespace(input_enabled=True, hwnd=1)
        s.prefer_main = True
        s.mutex[LEFT] = s.mutex[-LEFT] = first.ident

        def send(t, op):
            s.current = t
            return kit.message(LEFT, op)

        self.assertEqual(send(second, 'tryLock'), 1)
        self.assertEqual(send(second, 'tryLock'), 0)
        self.assertEqual(send(first, 'tryLock'), 0)
        self.assertFalse(first.wait)
        with self.assertRaisesRegex(ValueError, 'recursive'):
            send(second, 'lock')
        with self.assertRaisesRegex(ValueError, 'not owned'):
            send(first, 'unlock')
        self.assertEqual(send(first, 'lock'), 0)
        self.assertEqual(first.wait[:2], ('nslock', LEFT))
        self.assertIs(first.wait[2], state)
        s.ready.extend((third, second))
        self.assertIs(s._next_thread(), second)
        self.assertIs(s.ready.popleft(), third)
        self.assertEqual(send(third, 'lock'), 0)
        self.assertEqual((state.owner, state.waiters), (2, 2))
        self.assertEqual(send(second, 'unlock'), 0)
        self.assertTrue(s.main_handoff)
        self.assertIs(s._next_thread(), first)
        self.assertFalse(first.wait)
        self.assertEqual((state.owner, state.waiters), (1, 1))
        self.assertEqual(send(second, 'tryLock'), 0)
        self.assertEqual(send(first, 'unlock'), 0)
        self.assertEqual((state.owner, state.waiters), (3, 0))
        self.assertIs(s.ready.popleft(), third)
        self.assertEqual(send(third, 'unlock'), 0)
        self.assertEqual((state.owner, state.waiters), (0, 0))
        self.assertEqual(s.mutex, {LEFT: 1, -LEFT: 1})
        self.assertFalse(s.ready)
        vm.extension = None
        self.assertEqual(send(second, 'tryLock'), 1)
        self.assertEqual(send(second, 'tryLock'), 0)
        self.assertEqual(send(second, 'unlock'), 0)

    def test_unfair_lock_handoff_and_ownership(self):
        from audio_abi import AudioABI
        from swift_abi import SwiftABI
        vm = SchedulerGuest()
        vm.abi.get = SwiftABI.get.__get__(vm)
        audio = AudioABI.__new__(AudioABI)
        audio.vm, audio.locks = vm, {}
        s = vm.scheduler
        first = s.main
        second = s.threads[2] = Thread(2, 0, 0, 0)

        def call(thread, action):
            s.current = thread
            return audio.call('os_unfair_lock_' + action, LEFT, 0, 0, 0)

        self.assertEqual(call(first, 'trylock'), 1)
        self.assertEqual(call(second, 'trylock'), 0)
        with self.assertRaisesRegex(ValueError, 'unowned'):
            call(second, 'unlock')
        with self.assertRaisesRegex(ValueError, 'recursive'):
            call(first, 'lock')
        call(second, 'lock')
        self.assertEqual(second.wait, ('unfair', LEFT))
        call(first, 'unlock')
        self.assertEqual(second.wait, ())
        self.assertEqual(audio.locks[LEFT], 2)
        self.assertEqual(vm.abi.get(LEFT, 'I'), 1)
        call(second, 'unlock')
        self.assertEqual(vm.abi.get(LEFT, 'I'), 0)

    def test_lock_slot_collision_and_python_promotion(self):
        from lock_owners import LockOwners
        owners = LockOwners({})
        a, b = 0x1000, 0x5004
        self.assertEqual(owners.index(a), owners.index(b))
        owners[a] = 1
        del owners[a]
        i = owners.index(a)
        owners.slots[i+1] = 5
        owners[b] = 3
        del owners[b]
        self.assertEqual(owners.slots[i:i+2], [a, 5])
        self.assertEqual(len(owners), 1)
        self.assertEqual(dict(owners), {a: 5})
        self.assertEqual(owners.slots[i:i+2], [0, 0])
        del owners[a]
        self.assertFalse(owners)

    def test_checked_native_wall_time_and_clock_ids(self):
        vm = SchedulerGuest(native=True, resources=True)
        vm.scheduler.current.errno = RIGHT
        vm.extension.put = vm.abi.put
        vm.heap_size = 4096
        gate = vm.native_gate
        fast = int(gate.inline and bool(clocks.counter_scale()))
        transfer = int(fast and gate.short_writes)

        def invoke(name, a, b=0, hits=0):
            before = gate.clock_calls
            vm.uc.reg_write_batch([(X0, a), (X0+1, b), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0+1), b)
            self.assertEqual(gate.clock_calls-before, hits)
            return vm.uc.reg_read(X0)

        for clock_id in (0, 4, 5, 6, 8, 9, (1 << 63) + 4):
            now = clocks.uptime_ns if clock_id else clocks.realtime_ns
            start = now()
            stamp = invoke('clock_gettime_nsec_np', clock_id, hits=fast)
            self.assertTrue(start <= stamp <= now())
            self.assertEqual(invoke('clock_gettime', clock_id, LEFT+16, transfer), 0)
            sec, ns = struct.unpack('<qq', vm.uc.mem_read(LEFT+16, 16))
            self.assertTrue(0 <= ns < 10**9 and stamp <= sec*10**9+ns <= now())
        for clock_id in (12, 16):
            invoke('clock_gettime_nsec_np', clock_id)
        self.assertEqual(invoke('clock_gettime_nsec_np', 7), 0)
        self.assertEqual(vm.uc.mem_read(RIGHT, 4), struct.pack('<I', 22))
        vm.uc.mem_write(LEFT, b'?'*40)
        start = clocks.realtime_ns()
        self.assertEqual(invoke('gettimeofday', LEFT+8, 0, transfer), 0)
        sec, us, pad = struct.unpack('<qiI', vm.uc.mem_read(LEFT+8, 16))
        self.assertTrue(start-999 <= sec*10**9+us*1000 <= clocks.realtime_ns())
        self.assertEqual(pad, 0)
        self.assertEqual(vm.uc.mem_read(LEFT, 8) + vm.uc.mem_read(LEFT+24, 16), b'?'*24)
        self.assertEqual(invoke('gettimeofday', 0), 0)
        # The service handles a record straddling two mapped pages. Only a
        # single-page writable non-executable span may use the inline store.
        vm.uc.mem_map(LEFT+4096, 4096, 3)
        self.assertEqual(invoke('gettimeofday', LEFT+4096-8), 0)
        vm.uc.mem_protect(LEFT, 4096, 1)
        self.assertEqual(invoke('gettimeofday', LEFT), 0)
        self.assertEqual(vm.events['sys.116'], 4)
        self.assertEqual(vm.events['gettimeofday'], 4)
        self.assertEqual(gate.math_calls, 0)
        with patch.object(clocks, 'realtime_ns', return_value=123456789):
            vm = SchedulerGuest(native=True, resources=True)
            vm.heap_size = 4096
            gate = vm.native_gate
            self.assertEqual(invoke('clock_gettime_nsec_np', 0), 123456789)
            self.assertEqual(invoke('gettimeofday', LEFT), 0)
            self.assertEqual(vm.uc.mem_read(LEFT, 16), struct.pack('<qq', 0, 123456))

    def test_unsafe_claim_leaves_mismatched_arc_to_parent(self):
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        vm.extension.arc_returns = True
        thread, gate = vm.scheduler.current, vm.native_gate
        for pending in (0, LEFT, RIGHT):
            thread.pending_return = pending
            vm.uc.reg_write_batch([(X0, LEFT), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_objc_unsafeClaimAutoreleasedReturnValue'], RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), LEFT)
            self.assertEqual(thread.pending_return, 0)
        self.assertEqual(vm.events['objc_unsafeClaimAutoreleasedReturnValue'], 3)
        self.assertEqual(gate.unsafe_claims, int(gate.inline))
        self.assertEqual(gate.math_calls, 0)

    def test_mach_uptime_matches_slow_clock_and_drains_pending_work(self):
        def setup():
            vm = SchedulerGuest(native=True, resources=True)
            vm.heap_size = 4096
            vm.scheduler.slice_end = time.monotonic() + 15
            return vm, vm.native_gate

        def invoke(name):
            vm.uc.reg_write_batch([(X0, 123), (X0+1, 456), (LR, RETURN)])
            gate.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs['_'+name], RETURN)
                self.assertEqual(vm.uc.reg_read(X0+1), 456)
                return vm.uc.reg_read(X0)
            finally:
                gate.collect()

        vm, gate = setup()
        names = ('mach_absolute_time', 'mach_continuous_time')
        active = int(gate.inline and bool(clocks.counter_scale()))
        interrupted = []
        for i, name in enumerate(names):
            start = clocks.uptime_ns()
            now = invoke(name)
            self.assertLessEqual(start, now)
            self.assertLessEqual(now, clocks.uptime_ns())
            self.assertEqual(gate.clock_calls, active * (i+1))
            vm.pending_graphics = SimpleNamespace(
                interrupt=lambda op, *args, **kwargs: interrupted.append(op) or False)
            self.assertGreaterEqual(invoke(name), now)
            self.assertEqual(gate.clock_calls, active * (i+1))
            self.assertEqual(vm.events[name], 2)
            vm.pending_graphics = None
        self.assertEqual(interrupted, list(names))
        self.assertEqual(gate.math_calls, 0)
        with patch.object(clocks, 'uptime_ns', return_value=13579):
            self.assertEqual(clocks.counter_scale(), 0)
            vm, gate = setup()
            self.assertEqual([invoke(n) for n in names], [13579, 13579])
            self.assertEqual(gate.clock_calls, 0)

    def test_native_reader_writer_fallback_and_pthread_identity(self):
        from lock_owners import RWSlots
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        gate, scheduler = vm.native_gate, vm.scheduler
        scheduler.slice_end = time.monotonic() + 15
        one, two, three = scheduler.main, Thread(2, 0, 0, 0), Thread(3, 0, 0, 0)
        scheduler.threads.update({2: two, 3: three})

        def invoke(t, op, key=LEFT, attr=0):
            scheduler.current = t
            vm.uc.reg_write_batch([(X0, key), (X0+1, attr), (LR, RETURN)])
            gate.begin_slice()
            try:
                name = op if op.startswith('pthread_') else 'pthread_rwlock_'+op
                vm.uc.emu_start(vm.stubs['_'+name], RETURN)
                return vm.uc.reg_read(X0)
            finally:
                gate.collect()

        active = int(gate.inline)
        self.assertEqual(invoke(one, 'init'), 0)
        for mode in ('rdlock', 'wrlock', 'tryrdlock', 'trywrlock'):
            self.assertEqual(invoke(one, mode), 0)
            self.assertEqual(invoke(one, 'unlock'), 0)
        self.assertEqual(gate.state.rw_calls, 8*active)
        # Recursive and simultaneous readers must be materialized in Python.
        self.assertEqual(invoke(one, 'rdlock'), 0)
        self.assertEqual(invoke(one, 'rdlock'), 0)
        self.assertEqual(invoke(two, 'tryrdlock'), 0)
        self.assertEqual(scheduler.rwlocks[LEFT], {1: 2, 2: 1})
        self.assertEqual(invoke(three, 'trywrlock'), 16)
        self.assertEqual(invoke(three, 'unlock'), 1)
        self.assertEqual(invoke(one, 'destroy'), 16)
        invoke(three, 'wrlock')
        self.assertTrue(three.wait)
        self.assertEqual(invoke(one, 'unlock'), 0)
        self.assertEqual(invoke(one, 'unlock'), 0)
        self.assertTrue(three.wait)
        self.assertEqual(invoke(two, 'unlock'), 0)
        self.assertIs(scheduler.ready.pop(), three)
        self.assertEqual(invoke(one, 'tryrdlock'), 16)
        self.assertEqual(invoke(three, 'unlock'), 0)
        # A colliding free tag cannot evict an active writer.
        collision = LEFT ^ (1 << 17) ^ 8
        self.assertEqual(RWSlots.index(LEFT), RWSlots.index(collision))
        self.assertEqual(invoke(one, 'wrlock'), 0)
        self.assertEqual(invoke(two, 'init', collision), 0)
        self.assertEqual(invoke(two, 'trywrlock'), 16)
        self.assertEqual(invoke(one, 'unlock'), 0)
        self.assertEqual(invoke(one, 'destroy'), 0)
        self.assertEqual(invoke(one, 'init', LEFT, 1), 22)
        self.assertEqual(vm.events['pthread_rwlock_unlock'], 10)
        # A contended first owner must survive promotion. After the handoff
        # the slot stays cold until the new owner releases the lock.
        self.assertEqual(invoke(one, 'init'), 0)
        self.assertEqual(invoke(one, 'wrlock'), 0)
        before = gate.state.rw_calls
        invoke(two, 'rdlock')
        self.assertEqual(scheduler.rwlocks[LEFT], {1: -1})
        self.assertEqual(invoke(one, 'unlock'), 0)
        self.assertIs(scheduler.ready.pop(), two)
        self.assertEqual(scheduler.rwlocks[LEFT], {2: 1})
        self.assertEqual(invoke(two, 'unlock'), 0)
        self.assertEqual(gate.state.rw_calls, before)
        self.assertEqual(invoke(three, 'rdlock'), 0)
        self.assertEqual(invoke(three, 'unlock'), 0)
        self.assertEqual(gate.state.rw_calls, before+2*active)
        for published in (False, True):
            scheduler.publish_tsd = published
            for t in (one, two):
                t.pthread = LEFT + t.ident*512
                scheduler.pthread_ids[t.pthread] = t.ident
            for t, other in ((one, two), (two, one)):
                handle = lambda x: x.pthread if published else x.ident
                self.assertEqual(invoke(t, 'pthread_self'), handle(t))
                self.assertEqual(invoke(t, 'pthread_mach_thread_np', handle(t)), t.ident)
                self.assertEqual(invoke(t, 'pthread_mach_thread_np', handle(other)), other.ident)
                self.assertEqual(invoke(t, 'pthread_mach_thread_np', 0), 0)
        self.assertEqual(gate.state.identity_calls, 8*active)
        self.assertEqual(vm.events['pthread_self'], 4)
        self.assertEqual(vm.events['pthread_mach_thread_np'], 12)
        self.assertEqual(gate.math_calls, 0)

    def test_cached_locks_match_handoffs_trylock_and_recursive_ownership(self):
        from audio_abi import AudioABI
        from swift_abi import SwiftABI
        for prefix in ('pthread_mutex_', 'os_unfair_lock_'):
            vm = SchedulerGuest(native=True, resources=True)
            vm.abi.get = SwiftABI.get.__get__(vm)
            vm.audio = AudioABI.__new__(AudioABI)
            vm.audio.vm, vm.audio.locks = vm, {}
            gate = vm.native_gate
            gate.ownership.heap = LEFT
            vm.heap_size = 4096
            scheduler = vm.scheduler
            scheduler.slice_end = time.monotonic() + 15
            one, two = scheduler.main, Thread(2, 0, 0, 0)
            scheduler.threads[2] = two
            vm.uc.mem_write(LEFT, struct.pack('<III', 0x11111111, 0, 0x77777777))
            address = LEFT + 4

            def invoke(t, operation):
                scheduler.current = t
                vm.uc.reg_write_batch([(X0, address), (LR, RETURN)])
                gate.begin_slice()
                try:
                    vm.uc.emu_start(vm.stubs['_'+prefix+operation], RETURN)
                    return vm.uc.reg_read(X0)
                finally:
                    gate.collect()

            for _ in range(2):
                self.assertEqual(invoke(one, 'lock'), 0)
                self.assertEqual(invoke(one, 'unlock'), 0)
            # Older vector engines cannot perform a single four-byte transfer.
            active = int(gate.inline if prefix.startswith('pthread') else gate.state.unfair_calls > 0)
            self.assertEqual(gate.state.unfair_calls, 0 if prefix.startswith('pthread') else 2 * active)
            if gate.state.unfair_calls:
                self.assertTrue(gate.inline_data)
            self.assertEqual(gate.state.lock_calls, 2 * active)
            self.assertEqual(invoke(one, 'lock'), 0)
            self.assertEqual(gate.state.lock_calls, 3 * active)
            self.assertEqual(invoke(two, 'trylock'), 16 if prefix.startswith('pthread') else 0)
            invoke(two, 'lock')
            self.assertTrue(two.wait)
            self.assertEqual(invoke(one, 'unlock'), 0)
            self.assertFalse(two.wait)
            self.assertIs(scheduler.ready.pop(), two)
            self.assertEqual(invoke(two, 'unlock'), 0)
            handoff = int(prefix.startswith('pthread'))
            self.assertEqual(gate.state.lock_calls, (3 + handoff) * active)
            self.assertEqual(invoke(two, 'lock'), 0)
            self.assertEqual(gate.state.lock_calls, (4 + handoff) * active)
            self.assertEqual(invoke(two, 'unlock'), 0)
            self.assertEqual(vm.uc.mem_read(LEFT, 12), struct.pack('<III', 0x11111111, 0, 0x77777777))
            self.assertEqual(gate.math_calls, 0)
            self.assertEqual(vm.events[prefix+'lock'], 5)
            self.assertEqual(vm.events[prefix+'unlock'], 5)
            # Only a free slot is eligible. A busy trylock must run the
            # ordinary scheduler, promote the owner and leave neither blocked.
            success = int(prefix.startswith('os_'))
            calls = gate.state.lock_calls
            self.assertEqual(invoke(one, 'trylock'), success)
            self.assertEqual(gate.state.lock_calls, calls + active)
            self.assertEqual(invoke(two, 'trylock'), 0 if success else 16)
            self.assertFalse(two.wait)
            self.assertEqual(invoke(one, 'unlock'), 0)
            self.assertEqual(gate.state.lock_calls, calls + active)
            self.assertEqual(invoke(two, 'trylock'), success)
            self.assertEqual(invoke(two, 'unlock'), 0)
            self.assertEqual(gate.state.lock_calls, calls + 3 * active)
            self.assertEqual(vm.events[prefix+'trylock'], 4)
            self.assertEqual(vm.uc.mem_read(LEFT, 12), struct.pack('<III', 0x11111111, 0, 0x77777777))
            # A slow or invalid operation must see the cached owner, never
            # overwrite it. Even a failed release invalidates that slot.
            invoke(one, 'lock')
            calls = gate.state.lock_calls
            with self.assertRaisesRegex(ValueError, 'mutex not owned|unowned os_unfair_lock'):
                invoke(two, 'unlock')
            self.assertEqual(gate.state.lock_calls, calls)
            self.assertEqual(invoke(one, 'unlock'), 0)
            self.assertEqual(gate.state.lock_calls, calls)
            # Pending graphics work must be observed before a lock import.
            interrupted = []
            vm.pending_graphics = SimpleNamespace(
                interrupt=lambda name, *args, **kwargs: interrupted.append(name) or False)
            self.assertEqual(invoke(one, 'lock'), 0)
            self.assertEqual(invoke(one, 'unlock'), 0)
            self.assertEqual(gate.state.lock_calls, calls)
            self.assertEqual(interrupted, [prefix+'lock', prefix+'unlock'])
            vm.pending_graphics = None
            if prefix.startswith('pthread'):
                scheduler.mutex_types[address] = 2
                invoke(one, 'lock')
                self.assertEqual(invoke(one, 'trylock'), 0)
                self.assertEqual(scheduler.mutex_depth[address], 1)
                invoke(one, 'unlock')
                self.assertEqual(scheduler.mutex[address], one.ident)
                invoke(one, 'unlock')
                self.assertNotIn(address, scheduler.mutex)
            else:
                vm.abi.put(address, 'I', 1)
                with self.assertRaisesRegex(ValueError, 'invalid os_unfair_lock'):
                    invoke(one, 'lock')

    def test_mixed_math_preserves_lanes_registers_and_slow_exceptions(self):
        import math
        import random
        from unicorn import arm64_const as arm
        control, fast = SchedulerGuest(), SchedulerGuest(native=True)
        rng = random.Random(0xA64)
        regs = [X0, X0+1, arm.UC_ARM64_REG_Q0, arm.UC_ARM64_REG_Q1,
                arm.UC_ARM64_REG_FPCR, arm.UC_ARM64_REG_FPSR, arm.UC_ARM64_REG_NZCV, LR]
        for vm in (control, fast):
            vm._argument_batch()
            vm.scheduler.slice_end = time.monotonic() + 15

        def call(vm, name, values):
            vm.uc.reg_write_batch(list(zip(regs, values)))
            gate = vm.native_gate
            if gate:
                gate.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs['_'+name], RETURN)
                return vm.uc.reg_read_batch(regs)
            finally:
                if gate:
                    gate.collect()

        for single in (False, True):
            width = 32 if single else 64
            fmt = '<f' if single else '<d'
            def lane(value):
                bits = int.from_bytes(struct.pack(fmt, value), 'little')
                return (rng.getrandbits(128-width) << width) | bits
            scales = (-2147483648, -2049, -1075, -1023, -151, -149, -128, -2, 0, 3, 127, 1024, 2147483647)
            small = 2.**(-149 if single else -1074)
            samples = [0., -0., 1., -1., small, -small, 1.375, -13.5, math.inf, -math.inf, math.nan]
            for name in (('ldexpf', '__sincosf_stret', 'powf', 'sinf') if single else
                         ('ldexp', '__sincos_stret', 'pow', 'sin')):
                exponents = scales if name.startswith('ldexp') else (3,)
                for exp in exponents:
                    for value in samples:
                        vals = [0xDEADBEEF00000000 | (exp & 0xffffffff), LEFT,
                                lane(value), lane(-2.0), 0x400000, 0x14, 0xA0000000, RETURN]
                        before = fast.native_gate.state.inline_math
                        with self.subTest(name=name, value=value, exponent=exp):
                            self.assertEqual(call(control, name, vals), call(fast, name, vals))
                            if not math.isfinite(value) or abs(exp) > 2048:
                                self.assertEqual(fast.native_gate.state.inline_math, before)
                self.assertEqual(control.events[name], fast.events[name])
        self.assertEqual(fast.native_gate.state.inline_math > 0, fast.native_gate.inline_fp)

    def test_bounded_arm64_snprintf(self):
        import ctypes as ct
        import unicorn as u
        from unicorn.unicorn_py3.unicorn import uclib
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        uc, gate = vm.uc, vm.native_gate
        active = gate.inline_data and hasattr(uclib, 'congeal_import_cstring_v1')
        vm.scheduler.slice_end = time.monotonic() + 30
        totals = [0, 0]
        sp, dest, value = LEFT+512, RIGHT+128, LEFT+1024
        uc.mem_write(value, b'test-name\x00')
        uc.mem_write(CODE+768, b'%s_%d\x00')
        raw = ct.create_string_buffer(4096)
        uc.mem_map_ptr(LEFT+8192, 4096, 3, ct.addressof(raw))
        uc.mem_write(LEFT+8192, b'borrowed\x00')

        def invoke(fmt, args, capacity, expected, eligible=True, out=dest):
            if isinstance(fmt, bytes):
                uc.mem_write(LEFT, fmt+b'\0')
                fmt = LEFT
            uc.mem_write(sp, struct.pack('<%dQ' % len(args), *args))
            uc.mem_write(out-1, b'!'*259)
            uc.reg_write_batch([(X0, out if capacity else 0), (X0+1, capacity), (X0+2, fmt),
                                (SP, sp), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_snprintf'], RETURN, 1_000_000)
            totals[0] += 1
            totals[1] += int(active and eligible)
            self.assertEqual(uc.reg_read(X0), len(expected))
            raw = expected[:capacity-1]+b'\0' if capacity else b''
            self.assertEqual(bytes(uc.mem_read(out-1, 259)), b'!'+raw+b'!'*(258-len(raw)))
            self.assertEqual(vm.events['snprintf'], totals[0])
            self.assertEqual(gate.format_calls, totals[1])
            self.assertEqual(gate.math_calls, 0)

        for limit in (0, 1, 3, 11, 12, 13, 128, 4096, (1 << 64)-1):
            invoke(CODE+768, (value, 0xffffffff00000003), limit, b'test-name_3')
        invoke(b'%s %d,%lld %ju %x %zX %% %i', (0, 1<<31, 1<<63, (1<<64)-1, 0xab, 0xcdef, 0), 128,
               b'(null) -2147483648,-9223372036854775808 18446744073709551615 ab CDEF % 0')
        invoke(b'%s', (LEFT+8192,), 128, b'borrowed', False)
        invoke(b'prefix_%s', (value,), 128, b'prefix_test-name')
        invoke(b'%%'*32, (), 128, b'%'*32)
        invoke(b'x'*127, (), 256, b'x'*127)
        invoke(b'x'*128, (), 256, b'x'*128, False)
        invoke(b'%s'*16, (value,)*16, 256, b'test-name'*16, False)
        for count in (16, 17):
            invoke(b'%d'*count, (7,)*count, 128, b'7'*count, count == 16)
        for count in (124, 125, 126):
            invoke(b'#'*count+b'%d', (0xffffffff,), 128, b'#'*count+b'-1', count <= 125)
        for count in (107, 108):
            invoke(b'#'*count+b'%lld', (1 << 63,), 128,
                   b'#'*count+b'-9223372036854775808', count == 107)
        invoke(b'', (), 1, b'')
        invoke(b'%ld%lu%tX', (0xffffffffffffffff, 0xffffffffffffffff, 0xdeadc0de),
               0, b'-118446744073709551615DEADC0DE')
        invoke(b'%x/%x', (0x100000005, 0xabcde), 8, b'5/abcde')
        invoke(b'%s', (value,), 128, b'test-name')
        uc.mem_write(value, b'new-name\0')
        invoke(b'%s', (value,), 128, b'new-name')
        uc.mem_write(value, b'test-name\0')
        invoke(b'%03d', (5,), 8, b'005', False)
        invoke(b'%.*s', (4, value), 8, b'test', False)
        invoke(b'%d', (37,), 128, b'37', out=RIGHT+256)
        uc.mem_write(value, 'é'.encode()+b'\0')
        invoke(b'%s', (value,), 2, 'é'.encode(), False)
        uc.mem_write(LEFT+2046, b'abc\x00')
        invoke(LEFT+2046, (), 128, b'abc', False)
        uc.mem_write(LEFT+2046, b'x\x00')
        invoke(LEFT+2046, (), 128, b'x')
        hook = uc.hook_add(u.UC_HOOK_MEM_WRITE, lambda *_: None)
        invoke(b'%u', (1,), 8, b'1', False)
        uc.hook_del(hook)
        hook = uc.hook_add(u.UC_HOOK_MEM_READ, lambda *_: None)
        invoke(b'%d', (1,), 8, b'1', False)
        uc.hook_del(hook)

    def test_buffered_fread_preserves_bytes_and_descriptor_position(self):
        import tempfile
        from unicorn import UC_HOOK_MEM_WRITE
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        gate, proc = vm.native_gate, vm.extension
        vm.scheduler.slice_end = time.monotonic() + 20
        proc.stdin = LEFT+256
        token = LEFT+512
        data = bytes(range(256))*64
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'data.bin'
            path.write_bytes(data)
            proc.readonly['/data.bin'] = path
            proc.streams[token] = [path.open('rb'), False, '/data.bin', False]

            def call(name, *args):
                return proc.call(name, *args, *([0]*(8-len(args))))

            def take(ptr, size, count, handle=token):
                vm.uc.reg_write_batch([(X0, ptr), (X0+1, size), (X0+2, count), (X0+3, handle), (LR, RETURN)])
                gate.begin_slice()
                try:
                    vm.uc.emu_start(vm.stubs['_fread'], RETURN)
                    return vm.uc.reg_read(X0)
                finally:
                    gate.collect()

            try:
                # Warm via two ordinary reads. Reuse the same window over
                # slices, including unaligned destinations and embedded zeros.
                fd = call('fileno', token)
                self.assertEqual(take(RIGHT, 1, 2), 2)
                self.assertEqual(take(RIGHT, 2, 2), 2)
                pos = 6
                for n in (1, 3, 4, 8, 9, 127, 128):
                    ptr = RIGHT+4096-n
                    vm.uc.mem_write(ptr-1, bytes(n+1))
                    self.assertEqual(take(ptr, 1, n), n)
                    self.assertEqual(vm.uc.mem_read(ptr-1, n+1), b'\0'+data[pos:pos+n])
                    pos += n
                self.assertEqual(gate.state.file_calls, 7*int(gate.short_writes))
                self.assertEqual(gate.state.file_bytes, (pos-6)*int(gate.short_writes))
                self.assertEqual(take(RIGHT, 2, 0), 0)
                self.assertEqual(take(RIGHT, 2, 4), 4)
                pos += 8
                self.assertEqual(call('lseek', fd, 0, 1), pos)
                self.assertEqual(take(RIGHT, 1, 7), 7)
                self.assertEqual(take(RIGHT, 1, 8), 8)
                pos += 15
                self.assertEqual(call('read', fd, RIGHT, 2), 2)
                self.assertEqual(vm.uc.mem_read(RIGHT, 2), data[pos:pos+2])
                self.assertEqual(call('ftell', token), pos+2)
                self.assertEqual(call('fseeko', token, 0, 0), 0)
                self.assertEqual(take(RIGHT, 1, 3), 3)
                self.assertEqual(take(RIGHT, 1, 4), 4)
                self.assertEqual(call('ungetc', ord('Z'), token), ord('Z'))
                self.assertEqual(call('ftello', token), 6)
                self.assertEqual(take(RIGHT, 1, 3), 3)
                self.assertEqual(vm.uc.mem_read(RIGHT, 3), b'Z'+data[7:9])
                # No consumption before a rejected fast write. Fall back
                # for hooks, larger transfers, other streams and partial EOF.
                before = gate.state.file_calls
                hook = vm.uc.hook_add(UC_HOOK_MEM_WRITE, lambda *_: None)
                try:
                    self.assertEqual(take(RIGHT+3, 1, 7), 7)
                finally:
                    vm.uc.hook_del(hook)
                self.assertEqual(vm.uc.mem_read(RIGHT+3, 7), data[9:16])
                self.assertEqual(take(RIGHT, 1, 129), 129)
                self.assertEqual(vm.uc.mem_read(RIGHT, 129), data[16:145])
                proc.feed_stdin(b'other')
                self.assertEqual(take(RIGHT, 1, 5, proc.stdin), 5)
                self.assertEqual(vm.uc.mem_read(RIGHT, 5), b'other')
                self.assertEqual(call('ftell', token), 145)
                self.assertEqual(call('fseek', token, len(data)-7, 0), 0)
                self.assertEqual(take(RIGHT, 1, 2), 2)
                self.assertEqual(take(RIGHT, 2, 3), 2)
                self.assertEqual(vm.uc.mem_read(RIGHT, 5), data[-5:])
                self.assertEqual(call('feof', token), 1)
                self.assertEqual(gate.state.file_calls, before)
                self.assertEqual(call('rewind', token), 0)
                self.assertEqual(call('feof', token), 0)
                self.assertEqual(take(RIGHT, 1, 5), 5)
                self.assertEqual(take(RIGHT, 1, 5), 5)
                self.assertEqual(call('close', fd), 0)
                self.assertFalse(gate.state.file_token)
                self.assertNotIn(token, proc.streams)
                self.assertEqual(gate.math_calls, 0)
                self.assertEqual(vm.events['fread'], 23)
            finally:
                proc.close()

    def test_checked_pthread_words_follow_key_and_thread_lifetimes(self):
        from swift_abi import SwiftABI
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        vm.abi.get = SwiftABI.get.__get__(vm)
        sched = vm.scheduler
        sched.publish_tsd = True
        one, two = sched.main, Thread(2, 0, 0, 0)
        sched.threads[2] = two
        one.tsd, two.tsd = LEFT-256*8, RIGHT-256*8
        gate = vm.native_gate
        sched.slice_end = time.monotonic() + 10

        def invoke(thread, key, value=None):
            sched.current = thread
            op = '_pthread_getspecific' if value is None else '_pthread_setspecific'
            vm.uc.reg_write_batch([(X0, key), (X0+1, value or 0), (LR, RETURN)])
            gate.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs[op], RETURN)
                return vm.uc.reg_read(X0)
            finally:
                gate.collect()

        self.assertEqual(invoke(one, 256, 7), 22)
        self.assertEqual(invoke(one, 255), 0)
        self.assertEqual(invoke(one, 768), 0)
        self.assertEqual(sched.call('pthread_key_create', LEFT+128, CODE, 0, 0), 0)
        self.assertEqual(vm.abi.get(LEFT+128), 256)
        self.assertEqual(invoke(one, 256, CODE+12), 0)
        self.assertEqual(vm.abi.get(LEFT), CODE+12)
        self.assertEqual(invoke(two, 256), 0)
        vm.abi.put(RIGHT, 'Q', RIGHT)
        self.assertEqual(invoke(two, 256), RIGHT)
        self.assertEqual(invoke(one, 256), CODE+12)
        self.assertEqual(gate.state.tsd_calls, 4 if gate.inline_data else 0)
        self.assertEqual(sched.call('pthread_key_delete', 256, 0, 0, 0), 0)
        self.assertEqual((vm.abi.get(LEFT), vm.abi.get(RIGHT)), (0, 0))
        self.assertEqual(invoke(two, 256, CODE), 22)
        self.assertEqual(gate.state.tsd_calls, 4 if gate.inline_data else 0)
        self.assertEqual((vm.events['pthread_getspecific'], vm.events['pthread_setspecific']), (5, 3))
        self.assertEqual(gate.math_calls, 0)

    def test_native_tlv_requires_a_live_plain_rw_descriptor(self):
        import ctypes as ct
        vm = SchedulerGuest(native=True, resources=True)
        vm.image = SimpleNamespace(sections={('__DATA', '__thread_vars'): (LEFT, 24),
                                             ('__DATA', '__thread_bss'): (RIGHT, 64)})
        vm.alloc = lambda n: RIGHT+128
        vm.heap_size = 4096
        gate = vm.native_gate

        def invoke(offset, fast):
            vm.scheduler.slice_end = time.monotonic()+10
            vm.uc.reg_write_batch([(X0, LEFT), (LR, RETURN)])
            start = gate.state.inline_tlv
            gate.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs['__tlv_bootstrap'], RETURN)
            finally:
                gate.collect()
            self.assertEqual(vm.uc.reg_read(X0), RIGHT+128+offset)
            self.assertEqual(gate.state.inline_tlv-start, int(fast and gate.inline_data))

        vm.uc.mem_write(LEFT+16, struct.pack('<Q', 8))
        invoke(8, False)
        invoke(8, True)
        for prot in (1, 5, 3):
            vm.uc.mem_protect(LEFT, 4096, prot)
            invoke(8, prot == 3)
        # Replace the mapping at the same address. External guest RAM must
        # still read the current descriptor through the ordinary service.
        buf = ct.create_string_buffer(4096)
        struct.pack_into('<Q', buf, 16, 16)
        vm.uc.mem_unmap(LEFT, 4096)
        vm.uc.mem_map_ptr(LEFT, 4096, 3, ct.addressof(buf))
        invoke(16, False)
        invoke(16, False)
        vm.uc.mem_unmap(LEFT, 4096)
        vm.uc.mem_map(LEFT, 4096, 3)
        vm.uc.mem_write(LEFT+16, struct.pack('<Q', 24))
        invoke(24, False)
        invoke(24, True)

    def test_native_tlv_revalidates_live_mapping_in_same_slice(self):
        import ctypes as ct
        # All calls, including a host-side mutation, stay inside one
        # emu_start. A cache cleared only at slice boundaries is insufficient.
        for action in ('write', 'readonly', 'external', 'replace'):
            with self.subTest(action=action):
                vm = SchedulerGuest(native=True, resources=True)
                vm.image = SimpleNamespace(sections={('__DATA', '__thread_vars'): (LEFT, 24),
                                                     ('__DATA', '__thread_bss'): (RIGHT, 64)})
                vm.alloc = lambda n: RIGHT+128
                vm.heap_size = 4096
                gate, uc = vm.native_gate, vm.uc
                buf = ct.create_string_buffer(4096)
                new = 8 if action == 'readonly' else 16
                observed = []
                original = vm.service

                def service(name, *args):
                    if name != 'probe':
                        return original(name, *args)
                    observed.append(args[0])
                    if action == 'readonly':
                        uc.mem_protect(LEFT, 4096, 1)
                    elif action == 'write':
                        uc.mem_write(LEFT+16, struct.pack('<Q', new))
                    else:
                        uc.mem_unmap(LEFT, 4096)
                        if action == 'external':
                            struct.pack_into('<Q', buf, 16, new)
                            uc.mem_map_ptr(LEFT, 4096, 3, ct.addressof(buf))
                        else:
                            uc.mem_map(LEFT, 4096, 3)
                            uc.mem_write(LEFT+16, struct.pack('<Q', new))
                    return 0

                vm.service = service
                uc.mem_write(LEFT+16, struct.pack('<Q', 8))
                # mov x0,x19 / blr x22 twice, blr x23 (probe), twice again.
                call = (0xaa1303e0, 0xd63f02c0)
                vm.code(640, *call, *call, 0xd63f02e0, *call, *call, 0xd65f0300)
                vm.scheduler.slice_end = time.monotonic()+10
                uc.reg_write_batch([(X19, LEFT), (X19+3, vm.stubs['__tlv_bootstrap']),
                                    (X19+4, vm.stubs['_probe']), (X19+5, RETURN)])
                gate.begin_slice()
                try:
                    uc.emu_start(CODE+640, RETURN)
                finally:
                    gate.collect()
                self.assertEqual(observed, [RIGHT+136])
                self.assertEqual(uc.reg_read(X0), RIGHT+128+new)
                self.assertEqual(vm.events['_tlv_bootstrap'], 4)
                fast = 2 if action in ('write', 'replace') else 1
                self.assertEqual(gate.state.inline_tlv, fast if gate.inline_data else 0)

    def test_native_tlv_collision_and_replacement(self):
        vm = SchedulerGuest(native=True, resources=True)
        vm.image = SimpleNamespace(sections={('__DATA', '__thread_vars'): (LEFT, 24*129),
                                             ('__DATA', '__thread_bss'): (RIGHT, 64)})
        vm.alloc = lambda n: RIGHT+128
        vm.heap_size = 4096
        first, second, alias = (LEFT + 24*i for i in (0, 64, 128))
        for addr, offset in ((first, 4), (second, 8), (alias, 12)):
            vm.uc.mem_write(addr+16, struct.pack('<Q', offset))
        for addr, offset in ((first, 4), (second, 8), (first, 4), (second, 8),
                             (alias, 12), (second, 8), (first, 4), (first, 4)):
            vm.uc.reg_write_batch([(X0, addr), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['__tlv_bootstrap'], RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), RIGHT+128+offset)
        self.assertEqual(vm.events['_tlv_bootstrap'], 8)
        self.assertEqual(vm.native_gate.state.inline_tlv, 4*int(vm.native_gate.inline_data))

    def test_native_tlv_rechecks_offset_and_switches_threads(self):
        vm = SchedulerGuest(native=True, resources=True)
        vm.image = SimpleNamespace(sections={('__DATA', '__thread_vars'): (LEFT, 24),
                                             ('__DATA', '__thread_bss'): (RIGHT, 64)})
        vm.alloc = lambda n: RIGHT + vm.scheduler.current.ident * 128
        vm.heap_size = 4096
        gate = vm.native_gate
        vm.scheduler.slice_end = time.monotonic() + 10

        def invoke(thread, offset):
            vm.scheduler.current = thread
            vm.uc.mem_write(LEFT + 16, struct.pack('<Q', offset))
            vm.uc.reg_write_batch([(X0, LEFT), (LR, RETURN)])
            gate.begin_slice()
            try:
                vm.uc.emu_start(vm.stubs['__tlv_bootstrap'], RETURN)
                return vm.uc.reg_read(X0)
            finally:
                gate.collect()

        one, two = vm.scheduler.main, Thread(2, 0, 0, 0)
        for thread, offset in ((one, 8), (one, 8), (two, 8), (one, 16), (two, 8)):
            self.assertEqual(invoke(thread, offset), RIGHT + thread.ident * 128 + offset)
        self.assertEqual(vm.events['_tlv_bootstrap'], 5)
        self.assertEqual(gate.math_calls, 0)
        self.assertEqual(gate.state.inline_tlv, 2 if gate.inline_data else 0)
        with self.assertRaisesRegex(ValueError, 'thread local range'):
            invoke(one, 64)

    def test_profile_counts_inflight_native_calls_once(self):
        from runner import host_counters
        from native_gate import UNARY
        vm = SchedulerGuest(native=True)
        vm.extension.thread_start_ns = time.thread_time_ns()
        gate = vm.native_gate
        for name, entry in gate.slots:
            if name == 'cos':
                entry.calls = 5
            if name == 'objc_retain':
                entry.calls = 7
            if name == 'malloc':
                self.assertEqual(entry.kind, UNARY)
                entry.calls = 3
        vm.events['free'] = 2
        gate.state.enabled = 1
        def read():
            info = host_counters(vm)
            self.assertGreaterEqual(info.pop('hostThreadNanoseconds'), 0)
            return info
        snapshot = read()
        self.assertEqual(snapshot, dict(allocatorImports=5, nativeAllocatorCalls=3,
                                       nativeMathCalls=5, nativeObjCCalls=7, nativeNilArcCalls=7, inlineThreadLocalCalls=0,
                                       inlineVectorCalls=0,
                                       inlineReallocCalls=0, inlineCallocCalls=0,
                                       nativeSwiftCalls=0, reusedAllocationBytes=0))
        self.assertEqual(read(), snapshot)
        self.assertTrue(gate.state.enabled)
        self.assertEqual(vm.events['malloc'], 0)
        gate.collect()
        self.assertEqual(read(), snapshot)
        self.assertEqual(vm.events['malloc'], 3)
        self.assertEqual(vm.events['objc_retain'], 7)

    def dispatch_queues(self):
        vm = SchedulerGuest()
        vm.image = SimpleNamespace(binds={})
        vm.alloc = lambda _: 16 * (len(vm.objects) + 1)
        vm.objc = vm.abi = vm.pipeline = None
        vm.classes = vm.metal_labels = {}
        return DispatchQueues(vm.extension, {'_' + key: CODE for key in DispatchQueues.callbacks})

    def test_dispatch_group_wakes_each_generation_once(self):
        queues = self.dispatch_queues()
        s, run = queues.threads, queues.dispatch
        group = run('dispatch_group_create', 0, 0)
        self.assertEqual(run('dispatch_group_wait', group, 0), 0)
        for i in range(2):
            run('dispatch_group_enter', group, 0)
        self.assertEqual(run('dispatch_group_wait', group, 0), 49)
        for n in (2, 3):
            s.current = Thread(n, 0, 0, 0)
            run('dispatch_group_wait', group, clocks.FOREVER)
        s.current = s.main
        run('dispatch_group_leave', group, 0)
        self.assertFalse(s.ready)
        run('dispatch_group_leave', group, 0)
        run('dispatch_group_enter', group, 0)
        self.assertEqual(run('dispatch_group_wait', group, 0), 49)
        self.assertEqual([(t.ident, t.resume_value) for t in s.ready], [(2, 0), (3, 0)])
        self.assertFalse(s.semaphore_waiters)
        run('dispatch_group_leave', group, 0)
        self.assertEqual(len(s.ready), 2)
        with self.assertRaisesRegex(ValueError, 'unbalanced'):
            run('dispatch_group_leave', group, 0)
        queues.vm.ref(group, -1)
        self.assertNotIn(group, queues.vm.objects)

    def test_dispatch_notification_copy_can_span_a_group_reuse(self):
        queues = self.dispatch_queues()
        vm, run = queues.vm, queues.dispatch
        serial = run('dispatch_queue_create', 0, 0)
        group = run('dispatch_group_create', 0, 0)
        run('dispatch_group_enter', group, 0)
        def copy_then(block, enqueue):
            run('dispatch_group_leave', group, 0)
            run('dispatch_group_enter', group, 0)
            return enqueue(block)
        vm.callbacks.copy_then = copy_then
        run('dispatch_group_notify', group, serial, 17)
        self.assertEqual(queues.running[2][0].argument, 17)
        run('dispatch_group_leave', group, 0)
        self.assertFalse(vm.handle(serial, 'OS_dispatch_queue')['waiting'])
        vm.ref(group, -1)
        self.assertNotIn(group, vm.objects)

    def test_dispatch_queue_rejections_do_not_enqueue(self):
        queues = self.dispatch_queues()
        run = queues.dispatch
        with self.assertRaisesRegex(ValueError, 'attributes'):
            run('dispatch_queue_create', 0, 77)
        serial = run('dispatch_queue_create', 0, 0)
        with self.assertRaisesRegex(ValueError, 'missing dispatch'):
            run('dispatch_async_f', serial, 0, 0)
        queues.MAX_PENDING = 2
        run('dispatch_async_f', serial, 0, CODE)
        queues.threads.current = queues.threads.threads[2]
        with self.assertRaisesRegex(ValueError, 'active serial queue'):
            run('dispatch_sync_f', serial, 0, CODE)
        run('dispatch_async_f', serial, 0, CODE)
        with self.assertRaisesRegex(ValueError, 'too many'):
            run('dispatch_async_f', serial, 0, CODE)
        self.assertEqual((queues.pending, len(queues.vm.handle(serial, 'OS_dispatch_queue')['waiting'])), (2, 1))
        self.assertEqual(queues.vm.objects[serial][2], 3)

    def test_shared_once_waits_for_initializer_and_restores_link(self):
        vm = SchedulerGuest()
        s = vm.scheduler
        vm.abi.get = vm.extension.get
        vm.extension.symbols['_lab_once_return'] = CODE+80
        vm.uc.reg_write(LR, RETURN)
        self.assertIsNone(s.call('swift_once', LEFT, CODE+64, 0x45, 0))
        self.assertEqual(vm.uc.reg_read(X0), 0x45)
        self.assertEqual(vm.uc.reg_read(LR), CODE+80)
        with self.assertRaisesRegex(ValueError, 'recursive'):
            s.call('dispatch_once_f', LEFT, 0, CODE+64, 0)
        worker = s.start(CODE, 0)
        s.ready.popleft()
        s.current = worker
        s.call('dispatch_once_f', LEFT, 0, CODE+64, 0)
        self.assertTrue(worker.wait)
        self.assertEqual(vm.abi.get(LEFT), 0)
        s.current = s.main
        s.call('lab_once_return', 0, 0, 0, 0)
        self.assertEqual(vm.abi.get(LEFT), (1 << 64)-1)
        self.assertEqual(vm.uc.reg_read(LR), RETURN)
        self.assertFalse(worker.wait)
        self.assertFalse(s.once)
        self.assertEqual(s.ready.popleft(), worker)
        self.assertEqual(s.call('dispatch_once_f', LEFT, 0, CODE+64, 0), 0)
        with self.assertRaisesRegex(ValueError, 'predicate'):
            s.call('swift_once', LEFT+1, CODE+64, 0, 0)

    def test_apply_bounded_participants_and_unique_indices(self):
        queues = self.dispatch_queues()
        run = queues.dispatch
        queues.concurrent_attr = 8
        p = run('dispatch_queue_create', 0, 8)
        self.assertEqual(run('dispatch_apply_f', 0, p, 0, CODE), 0)
        self.assertFalse(queues.pending)
        self.assertFalse(queues.threads.current.wait)
        queues.MAX_PENDING = 3
        run('dispatch_apply_f', 41, p, 0, CODE)
        self.assertEqual((len(queues.running), queues.pending), (3, 3))
        visited = []
        jobs = [row[0] for row in queues.running.values()]
        while jobs:
            job = jobs.pop()
            visited.extend(job.outputs)
            if queues.another_iteration(job):
                jobs.insert(0, job)
            else:
                queues.finished(job)
                self.assertEqual(bool(queues.threads.main.wait), bool(jobs))
        self.assertEqual(sorted(visited), list(range(41)))
        self.assertEqual(queues.iterations, 41)
        self.assertEqual(queues.vm.objects[p][2], 1)

    def test_apply_budget_and_nested_serial_rejection(self):
        queues = self.dispatch_queues()
        run = queues.dispatch
        p = run('dispatch_queue_create', 0, 0)
        run('dispatch_apply_f', (1 << 64)-1, p, 0, CODE)
        self.assertEqual((len(queues.running), queues.pending), (1, 1))
        queues.threads.current = queues.threads.threads[2]
        with self.assertRaisesRegex(ValueError, 'exclusive queue'):
            run('dispatch_apply_f', 1, p, 0, CODE)
        with self.assertRaisesRegex(ValueError, 'missing apply'):
            run('dispatch_apply_f', 1, p, 0, 0)
        with self.assertRaisesRegex(ValueError, 'continuation'):
            run('lab_dispatch_apply_next', 0, 0, 0, 0)

    def test_barrier_cannot_overtake_runnable_jobs(self):
        queues = self.dispatch_queues()
        run = queues.dispatch
        queues.concurrent_attr = 8
        p = run('dispatch_queue_create', 0, 8)
        state = queues.vm.handle(p, 'OS_dispatch_queue')
        for i in range(6):
            run('dispatch_async_f', p, i, CODE)
        with self.assertRaisesRegex(ValueError, 'recursive Dispatch barrier'):
            queues.threads.current = queues.threads.threads[2]
            run('dispatch_barrier_sync_f', p, 88, CODE)
        queues.threads.current = queues.threads.main
        run('dispatch_barrier_async_f', p, 6, CODE)
        run('dispatch_async_f', p, 7, CODE)
        self.assertEqual(state['active'], 6)
        self.assertEqual([job.argument for job in queues.work], [4, 5])
        self.assertEqual([job.argument for job in state['waiting']], [6, 7])
        for worker in list(queues.running):
            queues.finished(queues.running.pop(worker)[0])
        self.assertFalse(state['barrier'])
        for i in range(2):
            queues.finished(queues.work.popleft())
        self.assertTrue(state['barrier'])
        self.assertEqual([job.argument for job in queues.work], [6])
        queues.finished(queues.work.popleft())
        self.assertFalse(state['barrier'])
        self.assertEqual([job.argument for job in queues.work], [7])
        queues.finished(queues.work.popleft())
        self.assertFalse(state['active'])
        self.assertEqual(queues.vm.objects[p][2], 1)

    def test_guest_loopback_poll_and_receive_resume_on_timeout(self):
        from local_streams import Loopback
        from swift_abi import SwiftABI
        for native in (False, True):
            vm = SchedulerGuest(native=native)
            proc = vm.extension
            proc.put = SwiftABI.put.__get__(vm)
            vm.scheduler.current.errno = RIGHT+256
            proc.loopback = Loopback(proc)
            self.assertEqual(proc.call('socketpair', 1, 1, 0, LEFT, 0, 0, 0, 0), 0)
            fd = proc.get(LEFT, 'I')
            proc.put(LEFT, 'iHH', fd, 1, 0xffff)
            vm.uc.reg_write_batch([(X0, LEFT), (X0+1, 1), (X0+2, 3), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_poll'], RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(proc.get(LEFT+6, 'H'), 0)
            proc.put(LEFT+64, 'qi4x', 0, 3000)
            self.assertEqual(proc.call('setsockopt', fd, 0xffff, 0x1006, LEFT+64, 16, 0, 0, 0), 0)
            vm.uc.reg_write_batch([(X0, fd), (X0+1, RIGHT), (X0+2, 8), (X0+3, 0), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_recv'], RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), (1 << 64)-1)
            self.assertEqual(proc.get(proc.errno, 'I'), 35)
            self.assertEqual((vm.events['poll'], vm.events['recv']), (1, 1))
            self.assertFalse(vm.scheduler.current.wait)

    def test_dispatch_timebase_and_saturation(self):
        vm = SchedulerGuest()
        def invoke(name, a, b):
            vm.uc.reg_write_batch([(X0, a), (X0+1, b & clocks.FOREVER), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_' + name], RETURN, 1_000_000)
            return vm.uc.reg_read(X0)
        with patch.object(clocks, 'uptime_ns', return_value=700), patch.object(clocks, 'realtime_ns', return_value=900):
            self.assertEqual(invoke('dispatch_time', 0, 7), 707)
            self.assertEqual(invoke('dispatch_time', 701, -5), 696)
            self.assertEqual(invoke('dispatch_time', clocks.CONTINUOUS, -32), clocks.CONTINUOUS + 668)
            self.assertEqual(invoke('dispatch_time', clocks.WALL_NOW, 1), (1 << 64) - 901)
            self.assertEqual(invoke('dispatch_time', (1 << 64) - 901, -7), (1 << 64) - 894)
            self.assertEqual(invoke('dispatch_time', 5, -10), 1)
            self.assertEqual(invoke('dispatch_time', 1, clocks.MAX_TICKS), clocks.FOREVER)
            self.assertEqual(invoke('dispatch_time', clocks.FOREVER, -1), clocks.FOREVER)
            self.assertEqual(invoke('dispatch_walltime', 0, -901), clocks.WALL_NOW)
            vm.uc.mem_write(LEFT, struct.pack('<qq', 3, 192))
            self.assertEqual(invoke('dispatch_walltime', LEFT, -61), (1 << 64)-3_000_000_131)
            self.assertEqual(clocks.semaphore_expiry(invoke('dispatch_walltime', 0, 7)), 707)
            self.assertEqual(clocks.semaphore_expiry(clocks.CONTINUOUS + 902), 902)
            self.assertIsNone(clocks.semaphore_expiry(clocks.FOREVER))
            self.assertEqual(clocks.semaphore_expiry(0), 0)

    def test_semaphore_deadline_in_translated_wait(self):
        for timed, native in ((False, False), (True, False), (True, True)):
            vm = SchedulerGuest(timed, native=native)
            vm.objects[97] = ['OS_dispatch_semaphore', dict(count=0), 1]
            def invoke(name, deadline):
                vm.uc.reg_write_batch([(X0, 97), (X0+1, deadline), (LR, RETURN)])
                vm.scheduler.run(vm.stubs['_' + name], RETURN, 1_000_000)
                self.assertEqual(vm.scheduler.main.wait, ())
                self.assertFalse(vm.scheduler.semaphore_waiters)
                return vm.uc.reg_read(X0)
            for base in (0, clocks.WALL_NOW, clocks.CONTINUOUS):
                before = clocks.uptime_ns()
                deadline = clocks.dispatch_time(base, 2_000_000)
                self.assertEqual(invoke('dispatch_semaphore_wait', deadline), 49)
                self.assertGreaterEqual(clocks.uptime_ns() - before, 1_900_000)
                self.assertEqual(invoke('dispatch_semaphore_signal', 0), 0)
                self.assertEqual(invoke('dispatch_semaphore_wait', deadline), 0)
                self.assertEqual(invoke('dispatch_semaphore_wait', 0), 49)

    def test_shared_event_fanout_deadlines_and_ownership(self):
        vm = SchedulerGuest()
        s, refs = vm.scheduler, []
        vm.ref = lambda ptr, change: refs.append((ptr, change))
        high = (1 << 44) + 5
        with patch.object(clocks, 'uptime_ns', return_value=100):
            self.assertEqual(s.wait_shared_event(80, high, 0), 0)
            self.assertFalse(refs)
            for i, target, ms in ((5, high, 1), (3, high, 2), (7, high-1, 2), (9, high+1, 3)):
                s.threads[i] = s.current = Thread(i, 0, 0, 0)
                s.wait_shared_event(80, target, ms)
        with patch.object(clocks, 'uptime_ns', return_value=1_000_100):
            s.signal_shared_event(81, high)
            self.assertFalse(s.ready)
            s.signal_shared_event(80, high)
            s.signal_shared_event(80, high)
            self.assertEqual([(t.ident, t.resume_value) for t in s.ready], [(5, 0), (3, 1), (7, 1)])
            self.assertEqual(s.threads[9].wait, ('shared_event', 80, high+1, 3_000_100))
            s.signal_shared_event(80, high+2)
            self.assertEqual([(t.ident, t.resume_value) for t in s.ready][-1], (9, 1))
        self.assertEqual(refs, [(80, 1)]*4 + [(80, -1)]*4)

    def test_semaphore_fifo_excludes_expired_signals(self):
        s = SchedulerGuest().scheduler
        # The first waiter has the largest thread number. A late signal
        # must find the next live waiter without consuming the permit twice.
        waiting = [Thread(i, 0, 0, 0) for i in (5, 3, 1)]
        with patch.object(clocks, 'uptime_ns', return_value=100):
            for thread, expiry in zip(waiting, (110, None, 300)):
                s.current = thread
                s.wait_semaphore(45, expiry)
        with patch.object(clocks, 'uptime_ns', return_value=110):
            self.assertFalse(s.signal_semaphore(44))
            self.assertTrue(s.signal_semaphore(45))
            self.assertEqual([t.ident for t in s.ready], [5, 3])
            self.assertTrue(s.signal_semaphore(45))
            self.assertFalse(s.signal_semaphore(45))
        self.assertEqual([t.resume_value for t in s.ready], [49, 0, 0])
        self.assertFalse(s.semaphore_waiters)

    def test_block_profile_filters_host_and_noncodable_ranges(self):
        from slice_clock import BlockProfile
        def image(base):
            return SimpleNamespace(base=base, segments=[SimpleNamespace(address=base, size=256, prot=5),
                                   SimpleNamespace(address=base+256, size=256, prot=3)])
        p = BlockProfile(SimpleNamespace(images=[image(CODE), image(0x710000)]), capacity=8, classes={3: 1, 260: 0})
        p.processors[:] = (3, 260, 3, 3, 0, 0, 260, 3)
        p.storage[:6] = (CODE+8, CODE+8, 0x710000, CODE+256, 0xffffffffff, CODE+1)
        p.state.count = 6
        first = p.snapshot()
        self.assertEqual(first['cpuSamples'], dict(highest=3, other=1, unknown=2))
        self.assertEqual((first['samples'], first['unmapped'], first['hotspots']),
                         (6, 3, [dict(image=0, offset=8, samples=2), dict(image=1, offset=0, samples=1)]))
        self.assertEqual(p.snapshot()['samples'], 0)
        self.assertEqual(p.state.count, 0)
        p.storage[:2] = [CODE, CODE+252]
        p.processors[:2] = [260, 3]
        p.state.count = 2
        second = p.snapshot()
        self.assertEqual(second['cpuSamples'], dict(highest=1, other=1, unknown=0))
        self.assertEqual((second['samples'], second['dropped']), (2, 0))
        p.storage[:] = [CODE]*8
        p.processors[:] = [260]*8
        p.state.count, p.state.dropped = 8, 9
        self.assertEqual(p.snapshot()['dropped'], 9)
        self.assertEqual(p.snapshot()['dropped'], 0)
        total = p.snapshot(final=True)
        self.assertEqual(total['cpuSamples'], dict(highest=4, other=10, unknown=2))
        self.assertEqual((total['samples'], total['dropped'], total['unmapped']), (16, 9, 3))
        self.assertEqual(total['checkpointCapacity'], 8)
        self.assertEqual(total, p.snapshot(final=True))

    def test_native_profile_survives_timer_resumes_and_saturation(self):
        from slice_clock import BlockProfile, SliceClock
        for inline in (False, True):
            vm = SchedulerGuest()
            entry = CODE + 512
            vm.code(512, 0xF1000400, 0x54FFFFE1, 0xD65F03C0)
            profile = BlockProfile(SimpleNamespace(base=CODE, segments=[
                SimpleNamespace(address=CODE, size=4096, prot=5)]), capacity=1, classes={})
            profile.processors[0] = 0xffffffff
            clock = SliceClock(vm.uc, inline=inline, profile=profile)
            self.assertIs(vm.uc._congeal_clock.profile, profile)
            vm.uc.reg_write(X0, 9000)
            # Force a sample on each slice without a flaky wall time dependency.
            profile.state.interval = 1
            for n in range(2):
                profile.state.next = 0
                clock.run(vm.uc, entry, RETURN, 0)
                self.assertEqual(clock.blocks, (n+1)*4096)
            self.assertEqual(vm.uc.reg_read(X0), 810)
            clock.run(vm.uc, entry, RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertLess(profile.processors[0], 1 << 24)
            self.assertEqual(profile.snapshot(final=True), dict(intervalMilliseconds=10, samples=1, dropped=1,
                             checkpointCapacity=1,
                             cpuSamples=dict(highest=0, other=0, unknown=1),
                             unmapped=0, hotspots=[dict(image=0, offset=512, samples=1)]))
            # Even after overflow and a final snapshot the installed native
            # timer should be able to fill the same slot with a fresh sample.
            vm.uc.reg_write(X0, 9000)
            profile.state.next = 0
            clock.run(vm.uc, entry, RETURN, 0)
            current = profile.snapshot()
            self.assertEqual((current['samples'], current['dropped']), (1, 0))
            total = profile.snapshot(final=True)
            self.assertEqual((total['samples'], total['dropped']), (2, 1))

    def test_single_thread_progress_does_not_reset_deadline(self):
        vm = SchedulerGuest()
        ticks = []
        def tick():
            ticks.append(time.monotonic())
            return .015
        vm.scheduler.progress = tick
        with self.assertRaisesRegex((ValueError, RuntimeError), 'timeout'):
            vm.scheduler.run(CODE + 192, RETURN, 100_000)
        self.assertGreaterEqual(len(ticks), 2)
        self.assertLess(ticks[-1] - ticks[0], .25)

    def test_dyld_add_image_visits_all_headers_and_restores_caller(self):
        vm = SchedulerGuest()
        vm.image = SimpleNamespace(images=[SimpleNamespace(base=0x100000000),
                                           SimpleNamespace(base=0x140000000, load_slide=0x2000)],
                                   segments=[SimpleNamespace(address=CODE, filesz=4096, prot=5)])
        vm.code(2048, 0xa8810660, 0xd65f03c0)  # stp x0,x1,[x19],#16 / ret
        vm.uc.reg_write_batch([(X0, CODE+2048), (X19, LEFT), (LR, RETURN)])
        vm.scheduler.run(vm.stubs['__dyld_register_func_for_add_image'], RETURN, 1_000_000)
        self.assertEqual(struct.unpack('<4Q', vm.uc.mem_read(LEFT, 32)), (0x100000000, 0, 0x140000000, 0x2000))
        self.assertEqual(vm.uc.reg_read(LR), RETURN)
        self.assertFalse(vm.scheduler.current.image_callbacks)

    def test_extended_stack_requires_explicit_request_and_is_separate(self):
        scheduler = SchedulerGuest().scheduler
        self.assertIsNone(scheduler.start(CODE, 0, size=16 << 20))
        worker = scheduler.start(CODE, 0, size=16 << 20, large_stack=True)
        self.assertEqual(worker.size, 16 << 20)
        self.assertGreater(worker.stack, 0x20000000000)
        self.assertLess(worker.stack + worker.size, 0x30000000000)
        self.assertIsNone(scheduler.start(CODE, 0, size=129 << 20, large_stack=True))

    def test_worker_slots_retain_stack_and_identity_limits(self):
        vm = SchedulerGuest()
        sched = vm.scheduler
        self.assertIsNone(sched.start(CODE, 0, size=0))
        self.assertIsNone(sched.start(CODE, 0, size=(8 << 20) + 16384))
        saved = sched.main.size
        sched.main.size = (512 << 20) - 16384
        self.assertIsNone(sched.start(CODE, 0, size=32768))
        self.assertEqual(sched.start(CODE, 0, size=16384).ident, 2)
        sched.main.size = saved
        for ident in range(3, 129):
            worker = sched.start(CODE + 64, ident, size=16384)
            self.assertEqual(worker.ident, ident)
            self.assertLess(worker.stack + worker.size, 0x400000000)
        self.assertIsNone(sched.start(CODE, 0, size=16384))
        self.assertEqual(len(sched.threads), 128)

    def test_reuse_stack_slots_without_reusing_thread_ports(self):
        vm = SchedulerGuest()
        sched = vm.scheduler
        for ident in range(2, 129):
            t = sched.start(CODE + 64, ident, size=16384)
            self.assertEqual(t.ident, ident)
        # A completed but joinable task still occupies its slot.
        old = sched.ready.popleft()
        old.exited = True
        self.assertIsNone(sched.start(CODE, 0, 16384))
        self.assertEqual(sched.call('pthread_join', old.ident, 0, 0, 0), 0)
        vm.uc.mem_write(old.stack, b'stale')
        old.pthread = 0x777777
        sched.pthread_ids[old.pthread] = old.ident
        vm.metal_abi = SimpleNamespace(buffers={1: dict(address=old.stack+16, size=16)})
        self.assertIsNone(sched.start(CODE, 0, 16384))
        vm.metal_abi.buffers.clear()
        new = sched.start(CODE, 0, 16384)
        self.assertEqual((new.ident, new.stack), (129, old.stack))
        self.assertEqual(vm.uc.mem_read(new.stack, 5), bytes(5))
        self.assertNotIn(old.pthread, sched.pthread_ids)
        self.assertEqual(sched.call('pthread_join', old.ident, 0, 0, 0), 3)
        self.assertEqual(sched.call('pthread_mach_thread_np', old.ident, 0, 0, 0), 0)
        # Retain a reusable service even if detached and marked exited.
        service = sched.ready.popleft()
        service.exited = service.detached = True
        service.service_queue = object()
        self.assertIsNone(sched.start(CODE, 0, 16384))
        for ident in range(130, 370):
            retired = sched.ready.popleft()
            retired.exited = retired.detached = True
            worker = sched.start(CODE, 0, 16384)
            self.assertEqual((worker.ident, worker.stack), (ident, retired.stack))
            self.assertEqual(len(sched.threads), 128)
        self.assertEqual((sched.created, sched.recycled), (369, 241))

    def test_yield_hint_slices_resume_at_next_pc(self):
        from slice_clock import SliceClock
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        vm = SchedulerGuest()
        clock = SliceClock(vm.uc)
        if not clock.hints:
            self.skipTest('requires the timed ARM64 YIELD extension')
        # YIELD / ADD x0,x0,#1 / SUBS x1,x1,#1 / B.NE -12 / RET
        vm.code(512, 0xd503203f, 0x91000400, 0xf1000421, 0x54ffffa1, 0xd65f03c0)
        for enabled in (False, True, False):
            before = clock.yields
            vm.uc.reg_write_batch([(X0, 0), (X0+1, 100), (LR, RETURN)])
            pc = CODE+512
            for _ in range(5):
                clock.run(vm.uc, pc, RETURN, 500000, hints=enabled)
                pc = vm.uc.reg_read(PC)
                if pc == RETURN:
                    break
                self.assertEqual(pc, CODE+516)
            self.assertEqual(pc, RETURN)
            self.assertEqual(vm.uc.reg_read(X0), 100)
            self.assertEqual(clock.yields-before, 3 if enabled else 0)

    def test_thread_attributes_and_disposition_are_copied(self):
        vm = SchedulerGuest()
        sched = vm.scheduler
        self.assertEqual(sched.call('pthread_main_np', 0, 0, 0, 0), 1)
        self.assertEqual(sched.call('pthread_attr_init', LEFT, 0, 0, 0), 0)
        self.assertEqual(sched.call('pthread_attr_set_qos_class_np', LEFT, 0x19, 0xffffffff, 0), 0)
        self.assertEqual(sched.call('pthread_attr_set_qos_class_np', LEFT, 0x19, 1, 0), 22)
        vm.uc.mem_write(RIGHT, struct.pack('<ii', 28, 0))
        self.assertEqual(sched.call('pthread_attr_setschedpolicy', LEFT, 3, 0, 0), 22)
        self.assertEqual(sched.call('pthread_attr_setschedpolicy', LEFT, 4, 0, 0), 0)
        self.assertEqual(sched.call('pthread_attr_setschedparam', LEFT, RIGHT, 0, 0), 0)
        self.assertEqual(sched.call('pthread_attr_setdetachstate', LEFT, 2, 0, 0), 0)
        self.assertEqual(sched.call('pthread_create', RIGHT, LEFT, CODE + 64, 11), 0)
        self.assertEqual(sched.call('pthread_attr_destroy', LEFT, 0, 0, 0), 0)
        self.assertEqual(sched.threads[2].qos, (0x19, -1))
        self.assertEqual(sched.threads[2].schedule, (4, 28))
        self.assertTrue(sched.threads[2].detached)
        self.assertEqual(sched.call('pthread_join', 2, 0, 0, 0), 22)

    def test_pthread_destructors_run_before_join_on_the_exiting_stack(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            vm.worker(64, 6)
            # A destructor is called with the slot value (address of LEFT).
            vm.code(256, 0x528000e1, 0xb9000001, 0xd65f03c0)
            sched = vm.scheduler
            worker = sched.threads[2]
            sched.tls_keys = {256: CODE+256, 257: 0}
            worker.specific = {256: LEFT, 257: RIGHT}
            vm.uc.reg_write_batch([(X0, 2), (X0+1, RIGHT), (LR, RETURN)])
            sched.run(vm.stubs['_pthread_join'], RETURN, 1_000_000)
            self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(RIGHT, 8))[0], 13)
            self.assertEqual(struct.unpack('<I', vm.uc.mem_read(LEFT, 4))[0], 7)
            self.assertFalse(worker.specific)
            self.assertTrue(worker.exited and worker.joined)

    def test_repopulated_keys_get_four_passes_and_deleted_keys_get_none(self):
        sched = SchedulerGuest().scheduler
        worker = sched.main
        sched.tls_keys = {256: CODE+64, 257: CODE+128}
        worker.specific = {256: LEFT, 257: RIGHT}
        for _ in range(4):
            self.assertEqual(sched._cleanup_thread(worker), (CODE+64, LEFT))
            self.assertNotIn(256, worker.specific)
            if 257 in sched.tls_keys:
                self.assertEqual(sched.call('pthread_key_delete', 257, 0, 0, 0), 0)
            self.assertEqual(sched.call('pthread_setspecific', 256, LEFT, 0, 0), 0)
        self.assertIsNone(sched._cleanup_thread(worker))

    def test_published_keys_cleared_before_destructor(self):
        vm = SchedulerGuest()
        sched = vm.scheduler
        sched.publish_tsd = True
        worker = sched.main
        worker.tsd = LEFT-8*256
        vm.abi.get = lambda addr: struct.unpack('<Q', vm.uc.mem_read(addr, 8))[0]
        sched.tls_keys = {256: CODE+64}
        vm.abi.put(LEFT, 'Q', RIGHT)
        self.assertEqual(sched._cleanup_thread(worker), (CODE+64, RIGHT))
        self.assertEqual(vm.abi.get(LEFT), 0)
        self.assertIsNone(sched._cleanup_thread(worker))

    def test_thread_local_destructors_run_in_reverse_and_preserve_return(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            vm.worker(64, 6)
            # The two callbacks write successive constants to the same cell.
            vm.code(256, 0x528000e1, 0xb9000001, 0xd65f03c0)
            vm.code(280, 0x528000a1, 0xb9000001, 0xd65f03c0)
            worker = vm.scheduler.threads[2]
            worker.tlv_destructors.extend([(CODE+256, LEFT), (CODE+280, LEFT)])
            vm.uc.reg_write_batch([(X0, 2), (X0+1, RIGHT), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_pthread_join'], RETURN, 1_000_000)
            self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(RIGHT,8))[0], 13)
            self.assertEqual(struct.unpack('<I', vm.uc.mem_read(LEFT,4))[0], 7)
            self.assertEqual(worker.tlv_destructors, [])

    def test_join_and_thread_result(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            vm.worker(64, 6)
            vm.uc.reg_write_batch([(X0, 2), (X0+1, RIGHT), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_pthread_join'], RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(RIGHT,8))[0], 13)
            self.assertEqual(vm.scheduler.call('pthread_join', 2, 0, 0, 0), 3)
            self.assertEqual(vm.scheduler.call('pthread_join', 1, 0, 0, 0), 11)

    def test_only_final_waiter_can_unlock_without_scheduler(self):
        from lock_owners import LockOwners
        vm = SchedulerGuest(native=True, resources=True)
        q = vm.scheduler
        vm.heap_size = 4096
        vm.native_gate.begin_slice()
        owners = q.mutex
        i = LockOwners.index(LEFT)
        one = q.main
        two = q.threads[2] = Thread(2, 0, 0, 0, wait=('cond', 99, LEFT))
        three = q.threads[3] = Thread(3, 0, 0, 0, wait=('lock', LEFT))
        owners[LEFT] = one.ident
        q._wake_condition(two, 60)
        self.assertEqual(two.wait, ('lock', LEFT))
        q.unlock(LEFT)
        self.assertEqual(two.resume_value, 60)
        self.assertEqual(owners.slots[i:i+2], [0, 0])
        self.assertEqual(owners.slow[LEFT], two.ident)
        self.assertEqual(three.wait, ('lock', LEFT))
        q.current = two
        q.unlock(LEFT)
        self.assertEqual(list(q.ready), [two, three])
        self.assertEqual(owners.slots[i:i+2], [LEFT, three.ident])
        # A slow access promotes that live owner before another wait.
        self.assertEqual(owners[LEFT], three.ident)
        self.assertEqual(owners.slots[i:i+2], [0, 0])

    def test_timed_wait_relocks_mutex(self):
        for timed, native in ((False, False), (True, False), (True, True)):
            for name in ('pthread_cond_timedwait', 'pthread_cond_timedwait_relative_np'):
                vm = SchedulerGuest(timed, native=native, resources=native)
                vm.uc.mem_write(LEFT, struct.pack('<qq', 0, 1_000_000))
                vm.scheduler.mutex[88] = 1
                if native:
                    vm.heap_size = 4096
                    for operation in ('unlock', 'lock'):
                        vm.uc.reg_write_batch([(X0, 88), (LR, RETURN)])
                        vm.scheduler.run(vm.stubs['_pthread_mutex_'+operation], RETURN, 1_000_000)
                    self.assertEqual(vm.native_gate.state.lock_calls, int(vm.native_gate.inline))
                vm.uc.reg_write_batch([(X0, 77), (X0+1, 88), (X0+2, LEFT), (LR, RETURN)])
                vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
                self.assertEqual(vm.scheduler.mutex[88], 1)
                self.assertEqual(vm.uc.reg_read(X0), 60)

    def test_allocation_imports(self):
        for timed, native in ((False, False), (True, False), (True, True)):
            vm = SchedulerGuest(timed, native=native)
            vm.allocation_limit = 8192
            vm.sizes = {}
            vm.alloc = lambda n: LEFT
            def invoke(name, value):
                vm.uc.reg_write_batch([(X0, value), (X0 + 1, 42), (LR, RETURN)])
                vm.scheduler.run(vm.stubs['_' + name], RETURN, 1_000_000)
                self.assertEqual(vm.uc.reg_read(X0 + 1), 42)
                return vm.uc.reg_read(X0)
            for alloc, release in [('malloc', 'free'), ('_Znwm', '_ZdlPv'), ('_Znam', '_ZdaPv')]:
                ptr = invoke(alloc, 17)
                self.assertEqual(ptr, LEFT)
                self.assertEqual(vm.sizes[ptr], 17)
                self.assertEqual(invoke(release, ptr), 0)
                self.assertFalse(vm.extension.live)
                self.assertEqual(vm.events[alloc], 1)
            if native:
                self.assertEqual(vm.native_gate.unary_calls, 6)
            with self.assertRaisesRegex(ValueError, 'invalid guest free'):
                invoke('free', LEFT)
            self.assertEqual(vm.recent[-1][1], 'free')
            with self.assertRaisesRegex(ValueError, 'allocation size'):
                invoke('malloc', 8193)

    def test_native_gate_respects_fork_and_pending_arc(self):
        vm = SchedulerGuest(native=True)
        vm.extension.fork_state = object()
        vm.uc.reg_write(X0, 0)
        with self.assertRaisesRegex(NotImplementedError, 'exec immediately'):
            vm.scheduler.run(vm.stubs['_free'], RETURN, 1_000_000)
        vm.extension.fork_state = None
        vm.extension.arc_returns = True
        vm.scheduler.current.pending_return = 1
        vm.scheduler.run(vm.stubs['_free'], RETURN, 1_000_000)
        self.assertEqual(vm.scheduler.current.pending_return, 0)
        self.assertEqual(vm.native_gate.unary_calls, 0)
        vm.scheduler.run(vm.stubs['_free'], RETURN, 1_000_000)
        self.assertEqual(vm.native_gate.unary_calls, 1)
        self.assertEqual(vm.events['free'], 2)

    @unittest.skipUnless(SWIFT_RUNTIME.is_file(), 'optional Swift runtime unavailable')
    def test_native_swift_hashes_are_scalar_and_counted(self):
        from native_gate import HASH, SERVICE
        from swift_abi import SwiftABI
        from runner import host_counters
        vm = SchedulerGuest(native=True)
        vm._argument_batch()
        vm.image = SimpleNamespace(symbols={})
        vm.abi = SwiftABI(vm)
        gate = vm.native_gate
        vm.extension.thread_start_ns = time.thread_time_ns()
        mask = (1 << 64) - 1
        def invoke(name, words):
            regs = [*words, *range(len(words), 8)]
            vm.uc.reg_write_batch([*((X0+i, x) for i, x in enumerate(regs)), (LR, RETURN)])
            vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
            self.assertEqual(list(vm.uc.reg_read_batch(tuple(range(X0+1, X0+8)))), regs[1:])
            return vm.uc.reg_read(X0)
        slots = dict(gate.slots)
        self.assertIsNone(vm.abi.lib)
        total = 0
        for name, arity in HASH_ARITY.items():
            self.assertEqual(slots[name].kind, SERVICE)
            for seed in (0, 1, 0x8000000000000000, mask):
                for size in range(9):
                    for bits in (0, (1 << (size*8))-1):
                        args = (seed, bits, size)[:arity]
                        result = invoke(name, args)
                        self.assertEqual(slots[name].kind, HASH)
                        self.assertEqual(result, vm.abi.scalar_hash(name, *args))
                        total += 1
            self.assertEqual(vm.events[name], 72)
            self.assertEqual(gate.swift_calls, total)
            if arity == 3:
                for invalid in (9, mask):
                    with self.assertRaisesRegex(ValueError, 'too many hash bytes'):
                        invoke(name, (1, 0, invalid))
                self.assertEqual(gate.swift_calls, total)
                self.assertEqual(vm.events[name], 74)
        self.assertNotIn('$ss6HasherV5_hash4seed5bytesS2i_SWtFZ', slots)
        slots[name].calls = 13
        for _ in range(2):
            self.assertEqual(host_counters(vm)['nativeSwiftCalls'], total+13)
        gate.collect()
        self.assertEqual(host_counters(vm)['nativeSwiftCalls'], total+13)
        self.assertEqual((gate.math_calls, gate.unary_calls), (0, 0))

    def test_swift_reference_access_data_and_strings(self):
        from foundation import Foundation
        from swift_abi import SwiftABI
        for native in (False, True):
            vm = SchedulerGuest(native=native)
            vm._argument_batch()
            vm.image = SimpleNamespace(symbols={})
            vm.abi = SwiftABI(vm)
            vm.abi.writer_table = LEFT + 512
            vm.swift = {LEFT: 1}
            vm.foundation = object.__new__(Foundation)
            vm.foundation.vm, vm.foundation.abi = vm, vm.abi
            vm.foundation.world = SimpleNamespace(functions=set())
            vm.foundation.mutable_data = {}
            vm.foundation.functions = {DATA_INDEX}

            def invoke(name, *args):
                regs = [*args, *range(len(args), 8)]
                vm.uc.reg_write_batch([*((X0+i, x) for i, x in enumerate(regs)), (LR, RETURN)])
                vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
                self.assertEqual(list(vm.uc.reg_read_batch(tuple(range(X0+1, X0+8)))), regs[1:])
                return vm.uc.reg_read(X0)

            self.assertEqual(invoke('swift_bridgeObjectRetain', LEFT), LEFT)
            self.assertEqual(vm.swift[LEFT], 2)
            self.assertEqual(invoke('swift_bridgeObjectRelease', LEFT), 0)
            self.assertEqual(vm.swift[LEFT], 1)
            tagged = (1 << 63) | 9
            self.assertEqual(invoke('swift_bridgeObjectRetain', tagged), tagged)
            self.assertEqual(invoke('swift_bridgeObjectRelease', tagged), 0)
            self.assertEqual(invoke('swift_beginAccess', LEFT, RIGHT, 33), 0)
            self.assertEqual(vm.abi.access, {RIGHT: (LEFT, 33)})
            self.assertEqual(invoke('swift_endAccess', RIGHT), 0)
            self.assertFalse(vm.abi.access)
            self.assertEqual(invoke(DATA_INDEX, 1, 0x4102, 2 << 48), 65)
            nfc = vm.abi.string('é')
            nfd = vm.abi.string('e\u0301')
            self.assertEqual(invoke(STRING_COMPARE, *nfc, *nfd, 0), 1)
            self.assertEqual(invoke(STRING_COMPARE, *nfc, *nfd, 2), 0)
            with self.assertRaisesRegex(ValueError, 'Data index out of bounds'):
                invoke(DATA_INDEX, 2, 0x4102, 2 << 48)
            self.assertEqual(vm.recent[-1][1], DATA_INDEX)
            self.assertEqual(vm.events[DATA_INDEX], 2)
            if native:
                self.assertEqual(vm.native_gate.swift_calls, 10)
                self.assertEqual(vm.native_gate.objc_calls, 0)
                self.assertFalse(vm.native_gate.state.enabled)

    def test_objc_argument_registers_branch_return_and_exception(self):
        for native in (False, True):
            vm = SchedulerGuest(native=native)
            vm._argument_batch()
            values = [0xfeed000000000000+i for i in range(8)]
            def call(name):
                vm.uc.reg_write_batch([*((X0+i, x) for i, x in enumerate(values)), (LR, RETURN)])
                vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
                self.assertEqual(list(vm.uc.reg_read_batch(tuple(range(X0+1, X0+8)))), values[1:])
                return vm.uc.reg_read(X0)
            def dispatch(super_call, *args):
                self.assertEqual(list(args), values)
                if super_call:
                    return vm.branch(CODE+64, 222)
                return -9
            vm.dispatch = dispatch
            self.assertEqual(call('objc_msgSend'), (1<<64)-9)
            self.assertEqual(call('objc_msgSendSuper2'), 229)
            def fail(*_):
                raise ValueError('unsupported test selector')
            vm.dispatch = fail
            with self.assertRaisesRegex(ValueError, 'unsupported test selector'):
                call('objc_msgSend')
            self.assertEqual(vm.events['objc_msgSend'], 2)
            self.assertEqual(vm.events['objc_msgSendSuper2'], 1)
            if native:
                self.assertEqual(vm.native_gate.objc_calls, 3)
                self.assertFalse(vm.native_gate.state.enabled)
                self.assertEqual(vm.uc.reg_read(X0), values[0])

    def test_import_routes_only_filter_irrelevant_predicates(self):
        from unicorn.unicorn_py3.unicorn import uclib
        import native_gate as ng
        for resources in (False, True):
            vm = SchedulerGuest(native=True, resources=resources)
            gate = vm.native_gate
            active = gate.inline and hasattr(uclib, 'congeal_import_routes_v1')
            self.assertEqual(gate.routes is not None, active)
            if not active:
                continue
            for address, symbol in vm.imports.items():
                i = (address - gate.state.gate) // 8
                kind, mask = gate.state.entries[i].kind, gate.routes[i]
                with self.subTest(symbol=symbol, resources=resources):
                    if kind & (ng.MATH | ng.SINCOS | ng.LDEXP):
                        self.assertEqual(mask, 4 * int(gate.inline_fp))
                    if kind in (ng.TLV, ng.STORE, ng.RESIZE, ng.ZEROED, ng.UNFAIR, ng.TSD, ng.FREAD, ng.SHORT_FORMAT):
                        self.assertEqual(mask, 2 * int(gate.inline_data))
                    if symbol == '_objc_msgSend':
                        self.assertEqual(mask, 3 if gate.inline_data else 1)
                    if symbol == '_objc_release':
                        self.assertEqual(mask, 1)
                    if not kind:
                        self.assertEqual(mask, 0)

    def test_translated_trap_observers_and_replacement(self):
        import unicorn as u
        from unicorn.unicorn_py3.unicorn import uclib
        from runtime import PC
        vm = SchedulerGuest(native=True)
        vm._argument_batch()
        gate, uc = vm.native_gate, vm.uc
        self.assertEqual(gate.inline, hasattr(uclib, 'congeal_imports_v1'))
        pc = vm.stubs['_objc_release']
        def nil():
            uc.reg_write_batch([(X0, 0), (LR, RETURN)])
            vm.scheduler.run(pc, RETURN, 1_000_000)
            self.assertEqual((uc.reg_read(PC), uc.reg_read(X0)), (RETURN, 0))
        nil()
        self.assertEqual(gate.state.inline_calls, int(gate.inline))
        # A second interrupt observer must still receive the SVC, even
        # after the caller and the stub are warm in the translation cache.
        observed = []
        tap = uc.hook_add(u.UC_HOOK_INTR, lambda vm, no, _: observed.append((no, vm.reg_read(PC))))
        nil()
        self.assertEqual(observed, [(2, pc+4)])
        self.assertEqual(gate.state.inline_calls, int(gate.inline))
        uc.hook_del(tap)
        nil()
        # Rewriting the stub must invalidate translated code. Deliver the
        # changed SVC as an ordinary interrupt and do not inline it.
        before = gate.state.inline_calls
        uc.mem_write(pc, struct.pack('<I', 0xd4001001))
        uc.ctl_remove_cache(pc, pc+8)
        nil()
        self.assertEqual(gate.state.inline_calls, before)
        self.assertEqual(gate.nil_arc_calls, 4)

    def test_cached_import_respects_new_stop_and_rewritten_return(self):
        from runtime import PC
        vm = SchedulerGuest(native=True, resources=True)
        vm.heap_size = 4096
        gate, uc = vm.native_gate, vm.uc
        pc = vm.stubs['_objc_retain']
        def enter(stop):
            uc.reg_write_batch([(X0, 0), (LR, RETURN)])
            vm.scheduler.run(pc, stop, 1_000_000)
            return uc.reg_read(PC)
        # Warm the complete gate, then change only the stop address.
        self.assertEqual(enter(RETURN), RETURN)
        self.assertEqual(enter(pc+4), pc+4)
        self.assertEqual(vm.events['objc_retain'], 2)
        self.assertEqual(gate.state.inline_calls, 2 * int(gate.inline))
        vm.scheduler.run(pc+4, RETURN, 1_000_000)
        self.assertEqual(vm.events['objc_retain'], 2)
        # Modify only the second word. RET x19 must replace the old RET x30.
        self.assertEqual(enter(RETURN), RETURN)
        uc.reg_write(X19, CODE+64)
        uc.mem_write(pc+4, struct.pack('<I', 0xd65f0260))
        uc.ctl_remove_cache(pc+4, pc+8)
        self.assertEqual(enter(RETURN), RETURN)
        self.assertEqual(uc.reg_read(X0), 7)
        self.assertEqual(vm.events['objc_retain'], 4)

    def test_translated_trap_keeps_ret_boundary(self):
        from runtime import PC
        vm = SchedulerGuest(native=True)
        gate, uc = vm.native_gate, vm.uc
        pc = vm.stubs['_objc_retain']
        uc.reg_write_batch([(X0, 0), (LR, RETURN)])
        gate.refresh()
        uc.emu_start(pc, pc+4)
        gate.collect()
        self.assertEqual((vm.events['objc_retain'], uc.reg_read(PC)), (1, pc+4))
        self.assertEqual(gate.state.inline_calls, int(gate.inline))
        # No second call when resuming at RET.
        uc.ctl_remove_cache(pc+4, pc+8)
        vm.scheduler.run(pc+4, RETURN, 1_000_000)
        self.assertEqual((vm.events['objc_retain'], uc.reg_read(PC)), (1, RETURN))

    def test_nil_arc_uses_only_x0_and_preserves_slow_paths(self):
        for native in (False, True):
            vm = SchedulerGuest(native=native)
            vm._argument_batch()
            vm.extension.arc_returns = True
            vm.abi.functions = set()
            refs = []
            def ref(p, delta):
                refs.append((p, delta))
                return p
            vm.ref = ref
            def invoke(name, p=0):
                values = [0x8000000100000000+i for i in range(1, 8)]
                vm.uc.reg_write_batch([(X0, p), (LR, RETURN),
                                       *((X0+i, value) for i, value in enumerate(values, 1))])
                vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
                self.assertEqual(list(vm.uc.reg_read_batch(tuple(range(X0+1, X0+8)))), values)
                self.assertEqual(vm.uc.reg_read(X0), p if name == 'objc_retain' else 0)
            invoke('objc_release')
            invoke('objc_retain')
            self.assertEqual(refs, [] if native else [(0, -1), (0, 1)])
            refs.clear()
            # Check the high half of x0 before considering a reference nil.
            invoke('objc_retain', 1 << 32)
            invoke('objc_release', LEFT)
            vm.scheduler.current.pending_return = LEFT
            invoke('objc_retain')
            self.assertEqual(vm.scheduler.current.pending_return, 0)
            vm.callbacks.deallocators.append(1)
            vm.callbacks.drain_deallocators = vm.callbacks.deallocators.clear
            invoke('objc_release')
            self.assertFalse(vm.callbacks.deallocators)
            self.assertEqual(refs, [(1 << 32, 1), (LEFT, -1), (0, 1), (0, -1)])
            self.assertEqual((vm.events['objc_retain'], vm.events['objc_release']), (3, 3))
            if native:
                self.assertEqual((vm.native_gate.objc_calls, vm.native_gate.nil_arc_calls), (4, 2))
            vm.extension.fork_state = object()
            with self.assertRaisesRegex(NotImplementedError, 'must exec'):
                invoke('objc_release')
            self.assertEqual(vm.events['objc_release'], 3)

    def test_objc_pending_return_and_deallocator(self):
        for native in (False, True):
            vm = SchedulerGuest(native=native)
            vm.extension.arc_returns = True
            vm.abi.functions = set()
            releases = []
            def ref(p, delta):
                self.assertEqual(p, LEFT)
                releases.append(delta)
                if delta < 0:
                    vm.callbacks.deallocators.append(1)
                return p
            vm.ref = ref
            def drain():
                self.assertEqual(vm.uc.reg_read(X0), 0)
                vm.callbacks.deallocators.clear()
                vm.branch(CODE+64, 35)
            vm.callbacks.drain_deallocators = drain
            def call(name):
                vm.uc.reg_write_batch([(X0, LEFT), (LR, RETURN)])
                vm.scheduler.run(vm.stubs['_'+name], RETURN, 1_000_000)
                return vm.uc.reg_read(X0)
            self.assertEqual(call('objc_autoreleaseReturnValue'), LEFT)
            self.assertEqual(vm.scheduler.current.pending_return, LEFT)
            self.assertEqual(call('objc_retainAutoreleasedReturnValue'), LEFT)
            self.assertEqual(vm.scheduler.current.pending_return, 0)
            self.assertEqual(releases, [])
            self.assertEqual(call('objc_retain'), LEFT)
            self.assertEqual(call('objc_release'), 42)
            self.assertEqual(releases, [1, -1])
            if native:
                self.assertEqual(vm.native_gate.objc_calls, 3)

    def test_stack_check(self):
        for timed in (False, True):
            for fast in (False, True):
                vm = SchedulerGuest(timed, fast)
                check = vm.stubs['___chkstk_darwin']
                t = vm.scheduler.main
                end = t.stack + t.size
                for flags in range(16):
                    sp = end if flags & 1 else t.stack + 256
                    size = sp - t.stack if flags & 2 else 0
                    values = {X0 + i: 0x1A00000000 + i for i in range(16)}
                    values.update({X0 + 9: size, SP: sp, LR: RETURN, NZCV: flags << 28})
                    vm.uc.reg_write_batch(list(values.items()))
                    vm.scheduler.run(check, RETURN, 1_000_000)
                    for reg, value in values.items():
                        self.assertEqual(vm.uc.reg_read(reg), value, (timed, fast, flags, reg))
                self.assertEqual(vm.events['__chkstk_darwin'], 0 if fast else 16)
                for sp, size in (
                    (t.stack - 1, 0),
                    (end + 1, 0),
                    (t.stack, 1),
                    (end, t.size + 1),
                    (end, (1 << 64) - 1),
                    ((1 << 64) - 1, (1 << 64) - 1),
                    (0, 1),
                ):
                    vm.uc.reg_write_batch([(SP, sp), (X0 + 9, size), (NZCV, 0x90000000)])
                    before = vm.events['__chkstk_darwin']
                    with self.assertRaisesRegex(ValueError, 'guest stack overflow'):
                        vm.scheduler.run(check, RETURN, 1_000_000)
                    self.assertEqual(vm.events['__chkstk_darwin'], before + 1)
                    self.assertEqual(vm.uc.reg_read(NZCV), 0x90000000)
                    self.assertEqual(vm.uc.reg_read(X0 + 9), size)
                    self.assertEqual(vm.uc.reg_read(SP), sp)

    def test_switch_stack_bounds(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            vm.worker(320, 0)
            # Main: save LR, check stack, yield, check again, return.
            vm.code(288, 0xAA1E03F8, 0xD63F02C0, 0xD2800000, 0xD63F02E0, 0xD63F02C0, 0xD65F0300)
            # Worker: save LR, check its own stack and return.
            vm.code(320, 0xAA1E03F8, 0xD63F02C0, 0xD65F0300)
            t = vm.scheduler.main
            vm.uc.reg_write_batch(
                [
                    (X19 + 3, vm.stubs['___chkstk_darwin']),
                    (X19 + 4, vm.stubs['_usleep']),
                    (X0 + 9, 256),
                    (SP, t.stack + 256),
                    (LR, RETURN),
                ]
            )
            vm.scheduler.run(CODE + 288, RETURN, 2_000_000)
            self.assertEqual(vm.scheduler.switches, 2)
            self.assertTrue(vm.scheduler.threads[2].exited)
            self.assertEqual(vm.events['__chkstk_darwin'], 0)
            self.assertEqual(vm.events['usleep'], 1)
            self.assertEqual(vm.uc.reg_read(SP), t.stack + 256)

    def test_wrong_thread_stack(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            main = vm.scheduler.main
            vm.worker(352, main.stack + 256)
            # Worker attempts to reuse a valid main-thread SP, then calls the helper.
            vm.code(352, 0x9100001F, 0xD63F02C0)  # mov sp,x0 ; blr x22
            vm.uc.reg_write_batch(
                [(X19 + 3, vm.stubs['___chkstk_darwin']), (X0 + 9, 256), (SP, main.stack + 256), (X0, 0)]
            )
            with self.assertRaisesRegex(ValueError, 'guest stack overflow'):
                vm.scheduler.run(vm.stubs['_usleep'], RETURN, 2_000_000)
            self.assertEqual(vm.scheduler.current.ident, 2)
            self.assertEqual(vm.events['__chkstk_darwin'], 1)
            self.assertEqual(vm.uc.reg_read(X0), main.stack + 256)

    def test_timed_import_resume(self):
        for native, action in product((False, True), ('normal', 'tail', 'restore', 'pause')):
            with self.subTest(native=native, action=action):
                vm = SchedulerGuest(native=native)
                vm.n = 64
                vm.delay = True
                setattr(vm, action, True)
                for _ in range(3):
                    vm.worker(160, vm.n)
                vm.uc.reg_write(X0, vm.n * 3)
                vm.uc.reg_write(X19 + 2, RETURN)
                vm.uc.reg_write(LR, CODE + 240)
                vm.scheduler.run(CODE + 160, RETURN, 8_000_000)
                self.assertGreaterEqual(vm.scheduler.switches, 4)
                for thread in range(1, 5):
                    n = vm.n * (3 if thread == 1 else 1)
                    self.assertEqual(vm.results[thread], list(range(n, 0, -1)))
                n = vm.n * 3
                extra = {'restore': 9, 'tail': 7}.get(action, 0)
                self.assertEqual(vm.uc.reg_read(X19 + 6), n * (n + 1) // 2 + n * (100 + extra))

    def test_preview_poll_between_slices_preserves_native_calls(self):
        vm = SchedulerGuest(native=True)
        calls = []
        def poll():
            self.assertFalse(vm.native_gate.state.enabled)
            calls.append(vm.events['cos'])
            if len(calls) == 3:
                vm.uc.mem_write(LEFT, struct.pack('<Q', 1))
                vm.window.hwnd = 0
        vm.window = SimpleNamespace(input_enabled=True, hwnd=1, poll=poll)
        # blr x22 ; ldr x0,[x19] ; cbz x0,loop ; ret x24. The only
        # imports execute inside the C bridge, with no Python callbacks.
        vm.code(608, 0xD63F02C0, 0xF9400260, 0xB4FFFFC0, 0xD65F0300)
        vm.uc.reg_write(X19+3, vm.stubs['_cos'])
        vm.scheduler.run(CODE+608, RETURN, 2_000_000)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], 0)
        self.assertGreater(calls[-1], 0)
        self.assertEqual(vm.uc.reg_read(X0), 1)
        self.assertEqual(vm.events['cos'], vm.native_gate.math_calls)
        self.assertFalse(vm.native_gate.state.enabled)

    def test_foreground_quantum_requires_a_live_window_and_ready_main(self):
        vm = SchedulerGuest()
        scheduler = vm.scheduler
        one, two = scheduler.main, Thread(2, 0, 0, 0)
        scheduler.current = two
        scheduler.ready.append(one)
        vm.window = SimpleNamespace(input_enabled=True, hwnd=1)
        self.assertEqual(scheduler._quantum(), .025)
        scheduler.prefer_main = True
        self.assertEqual(scheduler._quantum(), .001)
        scheduler.ready.extend(Thread(i, 0, 0, 0) for i in range(3, 26))
        self.assertEqual(scheduler._quantum(), .000125)
        scheduler.ready.popleft()
        one.wait = ('lock', LEFT)
        self.assertEqual(scheduler._quantum(), .001)
        for kind in ('sleep', 'join', 'semaphore', 'cond', 'rw'):
            one.wait = (kind, LEFT)
            self.assertEqual(scheduler._quantum(), .025)
        one.wait = ()
        for obj, field, val in ((vm.window, 'hwnd', 0), (vm.window, 'input_enabled', False),
                                (one, 'suspensions', 1), (one, 'exited', True), (vm, 'timed_slices', False)):
            with patch.object(obj, field, val):
                self.assertEqual(scheduler._quantum(), .025)
        scheduler.current = one
        self.assertEqual(scheduler._quantum(), .025)
        self.assertEqual(scheduler.short_slices, 3)

    def test_preferred_mutex_handoff_cannot_starve_a_ready_worker(self):
        vm = SchedulerGuest()
        vm.window = SimpleNamespace(input_enabled=True, hwnd=1)
        scheduler = vm.scheduler
        scheduler.prefer_main = True
        one = scheduler.main
        owner = scheduler.threads[2] = Thread(2, 0, 0, 0)
        worker = scheduler.threads[3] = Thread(3, 0, 0, 0)
        scheduler.ready.append(worker)
        for _ in range(4):
            scheduler.current = one
            scheduler.ready.append(owner)
            one.wait = ('lock', LEFT)
            scheduler.mutex[LEFT] = owner.ident
            self.assertIs(scheduler._next_thread(), owner)
            scheduler.current = owner
            scheduler.unlock(LEFT)
            self.assertFalse(one.wait)
            self.assertEqual(scheduler.mutex[LEFT], one.ident)
            self.assertTrue(scheduler.reslice)
            self.assertIs(scheduler._next_thread(), one)
            scheduler.main_handoff = False
            self.assertEqual(list(scheduler.ready), [worker])
        scheduler.current = one
        scheduler.ready.append(owner)
        one.wait = ('lock', LEFT)
        scheduler.mutex[LEFT] = owner.ident
        self.assertIs(scheduler._next_thread(), worker)
        self.assertEqual(scheduler.handoffs, 8)
        self.assertEqual(scheduler.priority_turns, 0)
        self.assertEqual(scheduler.mutex[LEFT], owner.ident)

    def test_foreground_scheduling_respects_suspension_and_unrelated_waits(self):
        vm = SchedulerGuest()
        vm.window = SimpleNamespace(input_enabled=True, hwnd=1)
        scheduler = vm.scheduler
        scheduler.prefer_main = True
        owner = scheduler.threads[2] = Thread(2, 0, 0, 0)
        worker = scheduler.threads[3] = Thread(3, 0, 0, 0)
        scheduler.mutex[LEFT] = 2
        for wait, suspend in ((('lock', LEFT), 1), (('lock', RIGHT), 0), (('join', 2), 0)):
            scheduler.ready.clear()
            scheduler.ready.extend((worker, owner))
            owner.suspensions = suspend
            scheduler.main.wait = wait
            self.assertIs(scheduler._next_thread(), worker)
        self.assertEqual(scheduler.handoffs, 0)

    def test_window_worker_makes_progress_with_busy_main(self):
        for native in (False, True):
            vm = SchedulerGuest(native=native, resources=True)
            vm.heap_size = 4096
            vm.window = SimpleNamespace(input_enabled=True, hwnd=1, poll=lambda: None)
            vm.scheduler.prefer_main = True
            vm.worker(208, 0)
            vm.scheduler.run(CODE+192, RETURN, 2_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 1)
            self.assertTrue(vm.scheduler.threads[2].exited)
            self.assertGreater(vm.scheduler.short_slices, 0)
            self.assertEqual(vm.scheduler.switches, 2)

    def test_preview_poll_during_sleep_and_compute(self):
        for native in (False, True):
            vm = SchedulerGuest(native=native)
            polls = []
            def poll():
                polls.append(vm.scheduler.current.wait[:1])
                if polls[-1] == ():
                    vm.uc.mem_write(LEFT, struct.pack('<Q', 1))
            vm.window = SimpleNamespace(input_enabled=True, hwnd=1, poll=poll)
            vm.scheduler.next_poll = time.monotonic()+.025
            vm.uc.reg_write(X0, 150_000)
            vm.scheduler.run(vm.stubs['_usleep'], RETURN, 2_000_000)
            self.assertEqual(vm.events['usleep'], 1)
            self.assertIn(('sleep',), polls)
            self.assertGreaterEqual(vm.scheduler.sleep_seconds, .1)
            vm.uc.mem_write(LEFT, bytes(8))
            polls.clear()
            vm.scheduler.next_poll = time.monotonic()+.025
            vm.scheduler.run(CODE+192, RETURN, 2_000_000)
            self.assertTrue(polls)
            self.assertEqual(vm.uc.reg_read(X0), 1)
            self.assertEqual(vm.scheduler.switches, 0)

    def test_preview_poll_does_not_extend_deadline(self):
        vm = SchedulerGuest(native=True)
        ticks = []
        vm.window = SimpleNamespace(input_enabled=True, hwnd=1, poll=lambda: ticks.append(1))
        with self.assertRaisesRegex((ValueError, RuntimeError), 'timeout'):
            vm.scheduler.run(CODE+192, RETURN, 150_000)
        self.assertGreater(len(ticks), 1)
        self.assertFalse(vm.native_gate.state.enabled)

    def test_native_import_deadline(self):
        vm = SchedulerGuest(native=True)
        # Repeated cos(d0) followed by free(NULL). The two calls cannot be
        # separated by more than a single in-flight import at the deadline.
        vm.code(576, 0xD63F02C0, 0xD2800000, 0xD63F02A0, 0x17FFFFFD)
        vm.uc.reg_write_batch([(X19 + 3, vm.stubs['_cos']), (X19 + 2, vm.stubs['_free'])])
        with self.assertRaisesRegex((ValueError, RuntimeError), 'timeout'):
            vm.scheduler.run(CODE + 576, RETURN, 100_000)
        self.assertGreater(vm.native_gate.math_calls, 0)
        self.assertEqual(vm.native_gate.math_calls, vm.events['cos'])
        self.assertEqual(vm.native_gate.unary_calls, vm.events['free'])
        self.assertIn(vm.events['cos'] - vm.events['free'], (0, 1))
        self.assertFalse(vm.native_gate.state.enabled)

    def test_file_lock_retries_the_original_read_after_unlock(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            system = vm.extension
            system.stdin = LEFT+128
            system.feed_stdin(b'AB')
            sched = vm.scheduler
            # The worker calls fgetc, then publishes the result to the main thread.
            vm.uc.reg_write_batch([(X19+1, vm.stubs['_fgetc']), (X19+2, vm.stubs['_funlockfile']),
                                   (X19+3, vm.stubs['_usleep']), (X19+4, system.stdin)])
            vm.code(320, 0xAA1E03F8, 0xD63F0280, 0xF9000260, 0xD65F0300)
            # Yield with the file held. The worker should sleep rather than
            # consume the first byte. Read it, unlock, and wait for the second.
            vm.code(352, 0xD2800020, 0xD63F02C0, 0xAA1703E0, 0xD63F0280, 0xAA0003F9,
                    0xAA1703E0, 0xD63F02A0, 0xF9400260, 0xB4FFFFE0, 0xD65F0300)
            system.file_lock('flockfile', system.stdin)
            vm.worker(320, system.stdin)
            sched.run(CODE+352, RETURN, 2_000_000)
            self.assertEqual(vm.uc.reg_read(X19+6), ord('A'))
            self.assertEqual(vm.uc.reg_read(X0), ord('B'))
            self.assertEqual(vm.events['fgetc'], 3)
            self.assertFalse(system.file_locks)

    def test_busy_loop(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            vm.worker(208, 0)
            vm.scheduler.run(CODE + 192, RETURN, 2_000_000)
            self.assertEqual(vm.scheduler.switches, 2)
            self.assertTrue(vm.scheduler.threads[2].exited)
            self.assertEqual(vm.uc.reg_read(X0), 1)

    def test_resume_dependent_loads(self):
        # A timeout in the middle of a translated block can expose a stale
        # PC with a new register value. A replay of ldr w8,[x8] would then
        # dereference the scalar instead of the pointer.
        from slice_clock import SliceClock
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        vm = SchedulerGuest()
        clock = SliceClock(vm.uc)
        self.assertEqual(clock.blocks, 0)
        pc = entry = CODE + 512
        vm.uc.mem_write(LEFT, struct.pack('<Q', RIGHT))
        vm.uc.mem_write(RIGHT, struct.pack('<I', 0x155B))
        vm.uc.reg_write_batch([(X0 + 6, 0), (X0 + 7, 0), (X0 + 8, 0x155B)])
        # ldr x8,[x19] / cbz x8,. / ldr w8,[x8] / add x6,x6,1 / add x7,x7,1 / b entry
        vm.code(512, 0xF9400268, 0xB4000008, 0xB9400108, 0x910004C6, 0x910004E7, 0x17FFFFFB)
        for _ in range(256):
            previous = clock.blocks
            clock.run(vm.uc, pc, RETURN, 100)
            self.assertGreaterEqual(clock.blocks - previous, 4096)
            pc = vm.uc.reg_read(PC)
            self.assertIn(pc, (entry, entry + 8))
            self.assertEqual(vm.uc.reg_read(X0 + 8), RIGHT if pc == entry + 8 else 0x155B)
            self.assertEqual(vm.uc.reg_read(X0 + 6), vm.uc.reg_read(X0 + 7))
            ctx = vm.uc.context_save()
            vm.uc.context_restore(ctx)
        self.assertGreater(vm.uc.reg_read(X0 + 6), 1000)

    def test_short_block_counts_survive_rearming(self):
        from slice_clock import SliceClock
        vm = SchedulerGuest()
        clock = SliceClock(vm.uc)
        vm.code(512, 0xD65F03C0)  # ret
        for n in range(1, 17):
            vm.uc.reg_write(LR, RETURN)
            clock.run(vm.uc, CODE + 512, RETURN, 1_000_000)
            self.assertEqual(clock.blocks, n)

    def test_clock_stops_before_exact_block_and_resumes(self):
        from slice_clock import SliceClock
        from unicorn.unicorn_py3.unicorn import uclib
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        for requested in (False, True):
            vm = SchedulerGuest()
            entry = CODE + 512
            vm.code(512, 0xF1000400, 0x54FFFFE1, 0xD65F03C0)  # subs, b.ne entry, ret
            clock = SliceClock(vm.uc, inline=requested)
            self.assertEqual(clock.inline, requested and hasattr(uclib, 'congeal_slice_v1'))
            vm.uc.reg_write(X0, 5000)
            clock.run(vm.uc, entry, RETURN, 0)
            self.assertEqual((clock.blocks, vm.uc.reg_read(X0), vm.uc.reg_read(PC)), (4096, 905, entry))
            clock.run(vm.uc, entry, RETURN, 1_000_000)
            self.assertEqual((clock.blocks, vm.uc.reg_read(X0), vm.uc.reg_read(PC)), (5002, 0, RETURN))

    def test_clock_boundaries_on_taken_and_fallthrough_paths(self):
        from slice_clock import SliceClock
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_NZCV as NZCV
        # Each iteration runs one of two arms followed by a shared back edge.
        # Vary the stop boundary while retaining the translated blocks.
        traces = []
        for inline in (False, True):
            vm = SchedulerGuest()
            entry = CODE+512
            vm.code(512,
                    0x36000060,  # tbz w0, #0, even
                    0x91000c21,  # add x1, x1, #3
                    0x14000002,  # b back
                    0x91001421,  # even: add x1, x1, #5
                    0xf1000400,  # back: subs x0, x0, #1
                    0x54ffff61,  # b.ne entry
                    0xd65f03c0)
            clock = SliceClock(vm.uc, inline=inline)
            path = []
            for n in (1364, 1365, 1366, 4095, 4096, 4097, 8191):
                pc = entry
                vm.uc.reg_write_batch([(X0, n), (X0+1, 0), (LR, RETURN), (NZCV, 0)])
                before = clock.blocks
                for _ in range(10):
                    clock.run(vm.uc, pc, RETURN, 0)
                    pc, left, value, flags = vm.uc.reg_read_batch([PC, X0, X0+1, NZCV])
                    path.append((clock.blocks-before, pc, left, value, flags))
                    if pc == RETURN:
                        break
                self.assertEqual((pc, left, value), (RETURN, 0, 8*(n//2)+3*(n % 2)))
            traces.append(path)
        self.assertGreater(len(traces[0]), 10)
        self.assertEqual(*traces)

    def test_long_loaded_block_resumes_at_first_instruction(self):
        from slice_clock import SliceClock
        from unicorn.arm64_const import UC_ARM64_REG_PC as PC
        # Keep the poll target out of short-branch range. A pending
        # timeout must not execute the head load, any of the adds or
        # the last store until the exact same PC is resumed.
        for inline in (False, True):
            vm = SchedulerGuest()
            entry = CODE + 512
            body = [0xf9400022] + [0x91000442]*40 + [0xf9000022, 0xf1000400]
            vm.code(512, *body, 0x54000001 | ((-len(body) & 0x7ffff) << 5), 0xd65f03c0)
            vm.uc.reg_write_batch([(X0, 4097), (X0+1, LEFT), (LR, RETURN)])
            vm.uc.mem_write(LEFT, bytes(8))
            clock = SliceClock(vm.uc, inline=inline)
            clock.run(vm.uc, entry, RETURN, 0)
            self.assertEqual(vm.uc.reg_read_batch([PC, X0]), (entry, 2))
            self.assertEqual(int.from_bytes(vm.uc.mem_read(LEFT, 8), 'little'), 40*4095)
            clock.run(vm.uc, entry, RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read_batch([PC, X0]), (RETURN, 0))
            self.assertEqual(int.from_bytes(vm.uc.mem_read(LEFT, 8), 'little'), 40*4097)

    def test_clock_preserves_other_block_hooks(self):
        from slice_clock import SliceClock
        import unicorn as u
        for first in (False, True):
            vm = SchedulerGuest()
            visits = []
            entry = CODE + 512
            vm.code(512, 0xF1000400, 0x54FFFFE1, 0xD65F03C0)
            if first:
                clock = SliceClock(vm.uc)
            vm.uc.hook_add(u.UC_HOOK_BLOCK, lambda uc, pc, size, data: visits.append((pc, size)))
            if not first:
                clock = SliceClock(vm.uc)
                self.assertFalse(clock.inline)
            vm.uc.reg_write(X0, 4097)
            clock.run(vm.uc, entry, RETURN, 1_000_000)
            self.assertEqual(clock.blocks, 4098)
            self.assertEqual(visits, [(entry, 8)]*4097 + [(entry + 8, 4)])

    def test_deadline(self):
        vm = SchedulerGuest()
        vm.worker(208, 0)
        vm.scheduler.ready.clear()
        vm.scheduler.threads[2].wait = ('cond', 5, 8)
        with self.assertRaisesRegex(ValueError, 'timeout'):
            vm.scheduler.run(CODE + 192, RETURN, 100_000)

    def test_bsearch_visits_and_preserves_guest_state(self):
        import unicorn
        from unicorn.arm64_const import UC_ARM64_REG_FP as FP
        for timed, native in ((False, False), (True, False), (True, True)):
            vm = SchedulerGuest(timed, native=native)
            thread = vm.scheduler.current
            thread.stack, thread.size = LEFT, 4096
            # Load byte keys, return a signed int and poison the unused upper bits.
            cb = CODE + 384
            vm.code(384, 0x39400008, 0x39400029, 0x4B090100, 0xF2E00020, 0xD65F03C0)
            saved = [(X19 + i, 0xABBA0022 + i) for i in range(10)]
            saved += [(FP, 0x77007700), (LR, RETURN)]
            visits = []
            vm.uc.hook_add(unicorn.UC_HOOK_CODE,
                           lambda uc, *_: visits.append(tuple(uc.reg_read_batch((X0, X0+1)))),
                           begin=cb, end=cb)
            values = [2, 4, 4, 4, 5, 8, 13, 21, 77, 95, 245]
            vm.uc.mem_write(RIGHT, b''.join(bytes([x, 55, 75]) for x in values))
            for count, key in product((0, 1, 8, len(values)), (0, 2, 4, 13, 14, 245, 255)):
                expected = []
                lo, hi, addr = 0, count, 0
                while lo < hi:
                    mid = (lo + hi) // 2
                    expected.append((LEFT, RIGHT + mid * 3))
                    if values[mid] == key:
                        addr = expected[-1][1]
                        break
                    if values[mid] < key:
                        lo = mid + 1
                    else:
                        hi = mid
                vm.uc.mem_write(LEFT, bytes([key]))
                # Exercise both the ARM loop and the checked fallback on a short stack.
                for sp in (LEFT + 4096, LEFT + 64, LEFT + 4095):
                    visits.clear()
                    before = vm.events['lab_compare_done']
                    regs = [*saved, (SP, sp)]
                    args = (LEFT, RIGHT, count, 3, cb)
                    vm.uc.reg_write_batch(regs + [(X0+i, x) for i, x in enumerate(args)])
                    vm.scheduler.run(vm.stubs['_bsearch'], RETURN, 1_000_000)
                    self.assertEqual(vm.uc.reg_read(X0), addr)
                    self.assertEqual(visits, expected)
                    self.assertEqual(vm.events['lab_compare_done'] - before,
                                     int(bool(expected)) if sp == LEFT + 4096 else len(expected))
                    self.assertEqual([(r, vm.uc.reg_read(r)) for r, _ in regs], regs)
                    self.assertEqual(thread.comparisons, [])

    def test_qsort_can_nest_bsearch_in_guest_comparator(self):
        vm = SchedulerGuest(native=True)
        thread = vm.scheduler.current
        thread.stack, thread.size = LEFT, 4096
        # Save qsort arguments and call bsearch(key, sorted, 4, 1, byte_cmp).
        # Trap if the inner call misses, otherwise compare the original pair.
        vm.code(384, 0x39400008, 0x39400029, 0x4B090100, 0xD65F03C0)
        vm.code(416, 0xA9BE07E0, 0xA9017BFD, 0xD2800082, 0xD2800023,
                0xAA1303E4, 0xAA1403E1, 0xD63F02A0, 0xB5000040, 0xD4200000,
                0xA9417BFD, 0xA8C207E0, 0xD61F0260)
        vm.uc.mem_write(RIGHT, b'dcbaacad' + b'abcd')
        vm.uc.reg_write_batch([(SP, LEFT + 4096), (X19, CODE + 384), (X19+1, RIGHT+8),
                               (X19+2, vm.stubs['_bsearch']), (X0, RIGHT), (X0+1, 8),
                               (X0+2, 1), (X0+3, CODE + 416)])
        vm.scheduler.run(vm.stubs['_qsort'], RETURN, 1_000_000)
        self.assertEqual(vm.uc.mem_read(RIGHT, 8), b'aaabccdd')
        self.assertGreater(vm.events['bsearch'], 8)
        self.assertEqual(vm.events['lab_compare_done'], 2 * vm.events['bsearch'])
        self.assertEqual(thread.comparisons, [])
        self.assertEqual(vm.uc.reg_read(SP), LEFT + 4096)
        self.assertEqual(vm.uc.reg_read(LR), RETURN)

    def test_bsearch_limits_apply_before_guest_loop(self):
        from posix_abi import _compare
        vm = SchedulerGuest(native=True)
        s, thread = vm.extension, vm.scheduler.current
        thread.stack, thread.size = LEFT, 4096
        vm.uc.reg_write(SP, LEFT + 4096)
        for count, stride in ((1, 0), ((128 << 20) + 1, 1), (2, 1 << 63)):
            with self.assertRaisesRegex(ValueError, 'comparison range'):
                _compare(s, 'bsearch', LEFT, RIGHT, count, stride, CODE)
        for cb in (0, CODE+3):
            with self.assertRaisesRegex(ValueError, 'invalid guest branch'):
                _compare(s, 'bsearch', LEFT, RIGHT, 64, 1, cb)
        self.assertEqual(thread.comparisons, [])
        thread.comparisons.extend([(None, CODE, RETURN)] * 32)
        with self.assertRaisesRegex(ValueError, 'comparison range'):
            _compare(s, 'bsearch', LEFT, RIGHT, 2, 1, CODE)
        self.assertEqual(len(thread.comparisons), 32)

    def test_imports_and_syscall(self):
        for timed, native in ((False, False), (True, False), (True, True)):
            vm = SchedulerGuest(timed, native=native)
            for n in (6, 257):
                vm.uc.reg_write_batch([(X0, LEFT), (X0 + 1, RIGHT), (X0 + 2, n)])
                vm.scheduler.run(vm.stubs['_strncmp'], RETURN, 1_000_000)
                self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(vm.events['strncmp'], 1)
            vm.uc.reg_write(X16, 0xDEAD)
            vm.scheduler.run(CODE + 224, RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 78)  # Darwin ENOSYS


if __name__ == '__main__':
    unittest.main()
