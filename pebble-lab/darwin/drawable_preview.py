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
        self.stats = record['swapchain'] = dict(frames=0, readbacks=0, generations=0, keyEvents=0)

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
        require(vm is self.vm and desc['pixelFormat'] in (80, 81), 'expected a BGRA8 drawable')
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
        self.stats['readbacks'] += int(read)
        if not self.keyboard:
            win.events.clear()
        return info, read

    def next_key(self):
        if self.window is None or not self.keyboard:
            return None
        while self.window.events:
            op, code, data = self.window.events.popleft()
            if op not in ('keyDown:', 'keyUp:'):
                continue
            values = data or {}
            text = values.get('characters', {
                36: '\r', 48: '\t', 49: ' ', 51: '\x7f', 53: '\x1b',
                123: '\uf702', 124: '\uf703', 125: '\uf701', 126: '\uf700',
            }.get(code, ''))
            return op == 'keyDown:', code, text, values.get('modifierFlags', 0)
        return None
