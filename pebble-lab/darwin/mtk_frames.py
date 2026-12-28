"""Bounded MTKView delegate dispatch for the general launcher."""
import time
import clocks
from image import require

# AppKit NSEventType values. Window events carry drawable pixels measured
# from the top left. The guest expects window points from the bottom left.
EVENT_TYPE = {
    'mouseDown:': 1, 'mouseUp:': 2, 'rightMouseDown:': 3, 'rightMouseUp:': 4,
    'mouseMoved:': 5, 'mouseDragged:': 6, 'rightMouseDragged:': 7, 'otherMouseDragged:': 27,
    'keyDown:': 10, 'keyUp:': 11,
    'flagsChanged:': 12, 'scrollWheel:': 22, 'otherMouseDown:': 25, 'otherMouseUp:': 26,
}


class FrameLoop:
    def __init__(self, vm):
        self.vm = vm
        self.frames = self.resizes = self.callbacks = 0
        self.worker_callbacks = 0
        self.window = self.view = self.delegate = 0
        self.size = None
        self.preview = None
        self.pointer = None
        self.flags = self.delivered = self.ignored = self.displayed = 0

    def _deadline(self):
        require(self.vm.deadline is None or time.monotonic() < self.vm.deadline, 'guest execution timeout')

    def _flush_main(self, launch=False, budget=128):
        vm = self.vm
        queue = vm.callbacks
        stop = time.monotonic()+10
        # A launch animation may schedule a delayed block before the window
        # is ready. Never wait for a timer outside this bounded launch phase.
        dispatched = 0
        while dispatched < budget:
            self._deadline()
            if queue.drain_one(main_only=True):
                require(vm.exit_status is None, 'guest exited in a main queue callback')
                self.callbacks += 1
                dispatched += 1
                continue
            if not launch or not queue.pending:
                return
            now = time.monotonic()
            require(now < stop, 'pending launch callbacks')
            delay = (queue.pending[0][0] - time.monotonic_ns()) * 1e-9
            time.sleep(max(0, min(delay, stop - now, .025)))
        raise ValueError('main queue did not settle')

    def _advance(self, worker_limit):
        """Pump Swift queues between guest draws with a single shared main budget."""
        vm = self.vm
        before = self.callbacks
        self._flush_main()
        for _ in range(worker_limit):
            self._deadline()
            if self.preview and self._closed():
                break
            if not vm.callbacks.drain_worker():
                break
            self.worker_callbacks += 1
            require(vm.exit_status is None, 'guest exited in a worker queue callback')
            self._flush_main(budget=128-(self.callbacks-before))

    def _select(self):
        vm = self.vm
        candidates = []
        for p, (kind, state, _) in vm.objects.items():
            if not isinstance(state, dict) or not state.get('visible') or not state.get('contentView'):
                continue
            if not vm.objc.inherits(kind, 'NSWindow'):
                continue
            view = state['contentView']
            obj = vm.objects.get(view)
            if obj and vm.objc.inherits(obj[0], 'MTKView'):
                candidates.append((p, view))
        require(len(candidates) == 1, 'expected one visible NSWindow with an MTKView content view')
        self.window, self.view = candidates[0]

    def _send(self, selector, *args, receiver=None):
        vm = self.vm
        target = receiver or self.delegate
        require(vm.objc.resolve(target, selector), 'missing view method ' + selector)
        vm.call(vm.abi.symbols['_objc_msgSend'], target, vm.objc.sel(selector), *args)
        require(vm.exit_status is None, 'guest exited in a view callback')
        self._deadline()

    def _input(self, op, x, y):
        vm = self.vm
        window = vm.objects[self.window][1]
        require(op in EVENT_TYPE, 'unknown preview event')
        target = self.view
        state = dict(window=self.window, type=EVENT_TYPE[op])
        if op.startswith('key') or op == 'flagsChanged:':
            target = window.get('firstResponder') or self.view
            if op == 'flagsChanged:':
                self.flags = x
            else:
                state['keyCode'] = x
                if y:
                    state.update(y)
        elif op == 'scrollWheel:':
            state.update(scrollingDeltaY=y, deltaY=y)
        else:
            # Use the frame actually shown to the user, even if the app
            # already selected different drawable dimensions for the next draw.
            width, height = self.size
            _, _, w, h = window['frame']
            point = (x*w/width, (height-y)*h/height)
            px, py = self.pointer or point
            state.update(deltaX=point[0]-px, deltaY=py-point[1],
                         buttonNumber=2 if op.startswith('other') else int(op.startswith('right')))
            self.pointer = window['mouse'] = point
        state.setdefault('modifierFlags', self.flags)
        state['locationInWindow'] = self.pointer or (0., 0.)
        if target not in vm.objects or not vm.objc.resolve(target, op):
            self.ignored += 1
            return
        pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
        state['timestamp'] = clocks.uptime_ns() / 1e9
        event = vm.obj('NSEvent', state, True)
        self._send(op, event, receiver=target)
        vm.service('objc_autoreleasePoolPop', pool, *([0]*7))
        self.delivered += 1

    def _closed(self):
        if self.preview.closed:
            return 'host'
        vm = self.vm
        app = vm.handle(vm.kit.application, 'NSApplication')
        window = vm.objects.get(self.window)
        if app.get('terminationRequested') or not window or not window[1].get('visible'):
            return 'guest'

    def _pump(self, started):
        # Dispatch only between draws, outside the Win32 callback. Service
        # a bounded snapshot so new input cannot starve rendering.
        vm = self.vm
        rate = vm.objects[self.view][1].get('preferredFramesPerSecond', 60)
        next_draw = started + 1 / max(1, min(rate or 60, 240))
        while True:
            self._deadline()
            self.preview.poll()
            if self._closed():
                return
            remaining = next_draw-time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(.005, remaining))
        events = self.preview.events
        for _ in range(min(64, len(events))):
            if not events or self._closed():
                break
            self._input(*events.popleft())

    def draw(self):
        vm = self.vm
        window = vm.objects.get(self.window)
        require(window and window[1].get('visible') and window[1].get('contentView') == self.view
                and self.view in vm.objects, 'window or view changed during capture')
        view = vm.objects[self.view][1]
        require(isinstance(view, dict) and view.get('delegate') and not view.get('paused')
                and view.get('device'), 'expected an active Metal view with a delegate')
        size = tuple(view['drawableSize'])
        require(len(size) == 2 and all(0 < v <= 16384 and int(v) == v for v in size),
                'unsupported drawable dimensions')
        app = vm.handle(vm.kit.application, 'NSApplication')
        require(app['running'] and not app.get('terminationRequested'), 'application stopped during capture')
        pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
        if self.size != size or self.delegate != view['delegate']:
            self.size, self.delegate = size, view['delegate']
            if vm.objc.resolve(self.delegate, 'mtkView:drawableSizeWillChange:'):
                vm.kit._return_doubles(*size)
                self._send('mtkView:drawableSizeWillChange:', self.view)
                self.resizes += 1
        require(view.get('delegate') == self.delegate and not view.get('paused')
                and window[1].get('contentView') == self.view, 'view changed during resize callback')
        count = vm.encoder.presented
        self._send('drawInMTKView:', self.view)
        vm.service('objc_autoreleasePoolPop', pool, *([0]*7))
        require(vm.encoder.presented == count+1 and vm.encoder.last_view == self.view
                and vm.encoder.frame, 'expected one presentation on the selected MTKView')
        self.frames += 1

    def run(self, count, interactive=False, work_items=1):
        from runtime import SP, STACK
        vm = self.vm
        threads = vm.extension.threads
        require(threads.current is threads.main and vm.kit.application, 'expected AppKit on the main thread')
        # NSApplication.run still owns the caller stack. Put delegate calls
        # below that suspended frame to keep its arguments and locals intact.
        top = vm.uc.reg_read(SP)
        require(STACK + 16384 <= top <= STACK + 0x200000 and top % 16 == 0, 'invalid AppKit stack')
        vm.callback_stack = top-256
        closed = None
        try:
            self._flush_main(launch=True)
            self._select()
            for n in range(count):
                if n:
                    self._advance(work_items)
                    if self.preview:
                        closed = self._closed()
                        if closed:
                            break
                started = time.monotonic()
                self.draw()
                if interactive:
                    if not self.preview:
                        from window import Window
                        require(vm.window is None, 'preview already attached')
                        self.preview = vm.window = Window(vm, visible=True)
                        self.preview.attach(self.window)
                    closed = self._closed()
                    if closed:
                        break
                    frame = vm.encoder.last
                    self.preview.present(vm.encoder.frame, frame['width'], frame['height'])
                    self.displayed += 1
                    if n+1 < count:
                        self._pump(started)
                    closed = self._closed()
                    if closed:
                        break
        finally:
            del vm.callback_stack
        frame = vm.encoder.last
        result = dict(frames=self.frames, sizeCallbacks=self.resizes, mainCallbacks=self.callbacks,
                      width=frame['width'], height=frame['height'], pixelFormat=frame['pixelFormat'])
        if self.worker_callbacks:
            result.update(workerCallbacks=self.worker_callbacks)
        if interactive:
            result.update(window=True, previewFrames=self.displayed,
                          deliveredEvents=self.delivered, ignoredEvents=self.ignored)
            if closed:
                result['closedBy'] = closed
        return result
