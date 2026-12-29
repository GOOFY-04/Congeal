"""Single-window Vulkan presentation for applications driving CAMetalLayer."""
from guest_errors import PreviewClosed
from image import require


class DrawablePreview:
    def __init__(self, vm, record, captures, *, read_all=False, keyboard=True):
        self.vm = vm
        self.selected = set(captures)
        self.read_all = read_all
        self.keyboard = keyboard
        self.window = None
        self.buttons = self.flags = 0
        self.keys = set()
        self.stats = record['swapchain'] = dict(frames=0, readbacks=0, generations=0, keyEvents=0,
                                                pointerEvents=0, modifierEvents=0, unhandledEvents=0)

    def _attach(self):
        from window import Window

        vm = self.vm
        candidates = [p for p, (kind, state, _) in vm.objects.items()
                      if isinstance(state, dict) and state.get('visible') and 'frame' in state
                      and vm.objc.inherits(kind, 'NSWindow')]
        require(len(candidates) == 1 and vm.window is None, 'expected one visible AppKit window')
        self.window = vm.window = Window(vm, visible=True, vulkan=True)
        self.window.attach(candidates[0])
        self.window.interrupt_on_close = True

    def present_gpu(self, vm, desc, texture):
        require(vm is self.vm and desc['pixelFormat'] in (80, 81, 90, 94, 115), 'unsupported preview drawable')
        if self.window is None:
            self._attach()
        win = self.window
        win.poll()
        if win.closed:
            raise PreviewClosed()
        info = win.present_gpu(vm.handle(desc['device'], 'MTLDevice'), texture)
        n = self.stats['frames'] + 1
        require(n == info['frame'], 'unexpected Vulkan presentation sequence')
        read = self.read_all or n in self.selected
        self.stats.update(frames=n, generations=info['generation'], mode=info['mode'],
                          width=info['width'], height=info['height'])
        win.drawable_size = desc.get('width', info['width']), desc.get('height', info['height'])
        self.stats['drawableWidth'], self.stats['drawableHeight'] = win.drawable_size
        self.stats['readbacks'] += int(read)
        if desc['pixelFormat'] == 115:
            self.stats['linearToSRGB'] = self.stats.get('linearToSRGB', 0)+1
        if not self.keyboard:
            win.events.clear()
        return info, read

    def take_event(self, window, mask=-1, dequeue=True):
        """Translate one Win32 event outside the native callback. Preserve masked events."""
        from mtk_frames import EVENT_TYPE
        if self.window is None or not self.keyboard or not window:
            return None
        if window != getattr(self.window, 'guest', window):
            return None
        queue = self.window.events
        for index, (op, x, y) in enumerate(queue):
            kind = EVENT_TYPE[op]
            if not mask & (1 << kind):
                continue
            data = dict(window=window, type=kind, modifierFlags=self.flags)
            if kind in (10, 11):
                values = y or {}
                text = values.get('characters', {
                    36: '\r', 48: '\t', 49: ' ', 51: '\x7f', 53: '\x1b',
                    123: '\uf702', 124: '\uf703', 125: '\uf701', 126: '\uf700',
                }.get(x, ''))
                data.update(keyCode=x, characters=text, charactersIgnoringModifiers=text,
                            modifierFlags=values.get('modifierFlags', 0))
                if dequeue:
                    (self.keys.add if kind == 10 else self.keys.discard)(x)
                    self.stats['keyEvents'] += 1
            elif kind == 12:
                data.update(modifierFlags=x)
                if dequeue:
                    self.flags = x
                    self.stats['modifierEvents'] += 1
            else:
                self._pointer(window, op, x, y, data, dequeue)
                if dequeue:
                    self.stats['pointerEvents'] += 1
            if dequeue:
                del queue[index]
            return data

    def _pointer(self, window, op, x, y, data, dequeue):
        vm = self.vm
        state = vm.objects[window][1]
        if op == 'scrollWheel:':
            data.update(scrollingDeltaY=y, deltaY=y, locationInWindow=state.get('mouse', (0., 0.)))
            return
        ox, oy, w, h = state['frame']
        width, height = self.window.drawable_size
        point = (x*w/width, (height-y)*h/height)
        px, py = state.get('mouse', point)
        button = 2 if op.startswith('other') else int(op.startswith('right'))
        data.update(deltaX=point[0]-px, deltaY=py-point[1], buttonNumber=button,
                    pressure=1. if op.endswith(('Down:', 'Dragged:')) else 0., locationInWindow=point)
        if dequeue:
            if op.endswith('Down:'):
                self.buttons |= 1 << button
            elif op.endswith('Up:'):
                self.buttons &= ~(1 << button)
            state['mouse'] = point
            # Quartz measures from the top of the primary display. Never
            # move the Windows pointer or sample input from other windows.
            screen = vm.kit.message(window, 'screen')
            top = vm.handle(screen, 'NSScreen')['frame'][3]
            vm.cg.cursor = (ox+point[0], top-oy-point[1])
            vm.cg.cursor_moved = True
