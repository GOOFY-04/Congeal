"""Bounded offscreen MTKView delegate dispatch for the general launcher."""
import time
from image import require


class FrameLoop:
    def __init__(self, vm):
        self.vm = vm
        self.frames = self.resizes = self.callbacks = 0
        self.window = self.view = self.delegate = 0
        self.size = None

    def _deadline(self):
        require(self.vm.deadline is None or time.monotonic() < self.vm.deadline, 'guest execution timeout')

    def _flush_main(self, launch=False):
        vm = self.vm
        queue = vm.callbacks
        stop = time.monotonic()+10
        # A launch animation may schedule a delayed block before the window
        # is ready. Never wait for a timer outside this bounded launch phase.
        dispatched = 0
        while dispatched < 128:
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

    def _send(self, selector, *args):
        vm = self.vm
        require(vm.objc.resolve(self.delegate, selector), 'missing view delegate method ' + selector)
        vm.call(vm.abi.symbols['_objc_msgSend'], self.delegate, vm.objc.sel(selector), *args)
        require(vm.exit_status is None, 'guest exited in a view callback')
        self._deadline()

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

    def run(self, count):
        from runtime import SP, STACK
        vm = self.vm
        threads = vm.extension.threads
        require(threads.current is threads.main and vm.kit.application, 'expected AppKit on the main thread')
        # NSApplication.run still owns the caller stack. Put delegate calls
        # below that suspended frame to keep its arguments and locals intact.
        top = vm.uc.reg_read(SP)
        require(STACK + 16384 <= top <= STACK + 0x200000 and top % 16 == 0, 'invalid AppKit stack')
        vm.callback_stack = top-256
        try:
            self._flush_main(launch=True)
            self._select()
            for n in range(count):
                if n:
                    self._flush_main()
                self.draw()
        finally:
            del vm.callback_stack
        frame = vm.encoder.last
        return dict(frames=self.frames, sizeCallbacks=self.resizes, mainCallbacks=self.callbacks,
                    width=frame['width'], height=frame['height'], pixelFormat=frame['pixelFormat'])
