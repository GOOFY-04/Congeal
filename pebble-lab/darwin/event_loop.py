"""Bounded NSApplication and MTKView event dispatch for the local ARM64 lab."""
import time
from runtime import require


class Display:
    def __init__(self, vm):
        self.vm = vm
        vm.event_timeout = 900_000_000
        self.frames = self.drained = 0
        self.phase = 'delegate'
        self.view = self.delegate = 0
        self.ready = False
        self.pointer = None

    def send(self, receiver, name, *args):
        vm = self.vm
        require(vm.objc.resolve(receiver, name), 'missing delegate method '+name)
        return vm.call(vm.abi.symbols['_objc_msgSend'],receiver,vm.objc.sel(name),*args)

    def start(self):
        vm = self.vm
        self.ready = True
        self.phase = 'window'
        require(vm.window and vm.window.hwnd, 'missing NSWindow')
        w = vm.handle(vm.window.guest, 'NSWindow')
        self.view = w['contentView']
        view = vm.objects[self.view][1]
        self.delegate = view['delegate']
        require(self.delegate and not view['paused'], 'inactive MTKView')
        self.phase = 'main queue'
        end = time.monotonic()+9.
        while vm.callbacks.pending and self.drained < 16 and time.monotonic()<end:
            if vm.callbacks.drain_one():
                self.drained += 1
            else:
                time.sleep(0.01)
        require(not vm.callbacks.pending,'pending launch callbacks')
        require(w['alphaValue']>0., 'window did not become visible')
        self.phase = 'drawable size'
        vm.kit._return_doubles(*view['drawableSize'])
        self.send(self.delegate,'mtkView:drawableSizeWillChange:',self.view)
        self.draw()

    def draw(self):
        vm = self.vm
        self.phase = 'drawInMTKView:'
        count = vm.encoder.presented
        pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
        self.send(self.delegate,'drawInMTKView:',self.view)
        vm.service('objc_autoreleasePoolPop',pool,*([0]*7))
        require(vm.encoder.presented==count+1,'no drawable presented')
        self.frames += 1
        self.phase = 'presented'

    def report(self):
        return dict(delegateReturned=self.ready, phase=self.phase, frames=self.frames,
                    dispatchedBlocks=self.drained)

    def input(self, op, x, y):
        vm = self.vm
        require(op in ('mouseMoved:', 'mouseDragged:', 'mouseDown:', 'mouseUp:', 'keyDown:', 'keyUp:',
                       'rightMouseDown:', 'rightMouseUp:', 'otherMouseDown:', 'otherMouseUp:',
                       'scrollWheel:', 'flagsChanged:'),
                'unhandled event '+op)
        pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
        h = vm.objects[self.view][1]['drawableSize'][1]
        if op.startswith('key'):
            state = dict(keyCode=x)
            if y:state.update(y)
        elif op=='flagsChanged:':
            state = dict(modifierFlags=x)
        elif op=='scrollWheel:':
            state = dict(scrollingDeltaY=y)
        else:
            px,py=self.pointer or (x,y)
            state=dict(locationInWindow=(x,h-y),deltaX=x-px,deltaY=y-py,
                       buttonNumber=2 if op.startswith('other') else int(op.startswith('right')))
            self.pointer=x,y
        event = vm.obj('NSEvent',state,True)
        self.phase = op
        self.send(self.view,op,event)
        vm.service('objc_autoreleasePoolPop',pool,*([0]*7))

    def menu(self):
        vm = self.vm
        get = vm.abi.get
        def field(p,name):
            field = vm.objc.ivar(vm.objc.class_of(p),name)
            require(field is not None,'no ivar '+name)
            return p+field.offset
        ui = get(field(self.delegate,'ui'))
        stack = get(field(ui,'stack'))
        count = get(stack+16)
        require(0<count<=64,'no active screen')
        screen = get(stack+32+8*(count-1))
        buttons = get(field(screen,'buttons'))
        cls = vm.objc.class_of(screen)
        require(get(buttons+16)<=2048,'button count')
        rows = []
        for i in range(get(buttons+16)):
            p = get(buttons+32+8*i)
            s = field(p,'label')
            rows.append(dict(label=vm.abi.swift_string(get(s),get(s+8)),
                             rect=[get(field(p,n),'d') for n in ('x','y','w','h')]))
        return dict(screen=vm.objc.name(cls),depth=count,buttons=rows,
                    scale=get(field(ui,'scale'),'d'))

    def click(self,label):
        menu = self.menu()
        x,y,w,h = next(b['rect'] for b in menu['buttons'] if b['label']==label)
        self.click_at((x+w/2)*menu['scale'],(y+h/2)*menu['scale'])

    def click_at(self,x,y):
        for op in ('mouseMoved:', 'mouseDown:', 'mouseUp:'):
            self.input(op,x,y)

    def seed(self, digits):
        """Focus the actual WorldCreateScreen text field and type decimal keys."""
        menu=self.menu()
        require(menu['screen'].endswith('WorldCreateScreen') and digits.isascii() and digits.isdigit(),
                'expected decimal seed on the new world screen')
        vm=self.vm
        def field(p,name,fmt='Q'):
            return vm.abi.get(p+vm.objc.ivar(vm.objc.class_of(p),name).offset,fmt)
        stack=field(field(self.delegate,'ui'),'stack')
        form=vm.abi.get(stack+32+8*(menu['depth']-1))
        seed=field(form,'seedField')
        x,y,w,h=[field(seed,k,'d') for k in ('x','y','w','h')]
        self.click_at((x+w/2)*menu['scale'],(y+h/2)*menu['scale'])
        require(field(seed,'focused','B'),'seed field not focused')
        for ch in digits:
            key=(29,18,19,20,21,23,22,26,28,25)[int(ch)]
            self.input('keyDown:',key,dict(characters=ch))
            self.input('keyUp:',key,0)
        off=vm.objc.ivar(vm.objc.class_of(seed),'text').offset
        require(vm.abi.swift_string(vm.abi.get(seed+off),vm.abi.get(seed+off+8))==digits,
                'seed text input failed')

    def escape(self):
        self.input('keyDown:',53,0)
        self.input('keyUp:',53,0)

    def terminate(self):
        vm = self.vm
        app = vm.kit.application
        state = vm.handle(app,'NSApplication')
        if not state['running']: return
        self.drained+=vm.callbacks.drain_serial()
        self.phase = 'applicationWillTerminate:'
        note = vm.kit._new('NSNotification',dict(name='NSApplicationWillTerminateNotification',
                                               object=app,userInfo=0))
        try:
            self.send(state['delegate'],self.phase,note)
        finally:
            vm.ref(note,-1)
        state['running'] = False
        self.phase = 'closed'

    def run(self, seconds=0, continuous=False, terminate=True):
        """Pump Win32 events on the owner thread and dispatch them outside WndProc."""
        vm = self.vm
        win = vm.window
        require(seconds>=0,'negative session duration')
        deadline = time.monotonic()+seconds if seconds else None
        app = vm.handle(vm.kit.application,'NSApplication')
        win.input_enabled = True
        next_draw = time.monotonic()+0.1
        while win.hwnd and not app.get('terminationRequested'):
            now = time.monotonic()
            if deadline and now>=deadline:break
            delay = 0.1 if not continuous else max(.001,next_draw-now)
            win.run(min(delay,deadline-now) if deadline else delay)
            if not win.hwnd: break
            dirty = False
            down = set()
            while win.events:
                op,x,y=win.events[0]
                if op=='keyUp:' and x in down:break  # preserve quick taps across a draw
                win.events.popleft()
                if op=='keyDown:':down.add(x)
                self.input(op,x,y)
                dirty = True
                if not win.hwnd or app.get('terminationRequested'):break
            if not win.hwnd or app.get('terminationRequested'):break
            # Allow a few quick jobs and their main-thread completions per
            # frame. Yield to input between jobs, even during mesh generation.
            budget=time.monotonic()+.25
            for _ in range(16):
                if not vm.callbacks.drain_one(main_only=bool(down)):break
                self.drained += 1
                dirty = True
                win.poll()
                if not win.hwnd or win.events or time.monotonic()>=budget:break
            if not win.hwnd:break
            if dirty or continuous and time.monotonic() >= next_draw:
                self.draw()
                if not win.hwnd:break
                state = vm.encoder.last
                win.present(vm.encoder.frame,state['width'],state['height'])
                next_draw=time.monotonic()+0.1
        if terminate:self.terminate()
