"""Bounded NSApplication and MTKView event dispatch for the local ARM64 lab."""
import time
from runtime import require


class Display:
    def __init__(self, vm):
        self.vm = vm
        self.frames = self.drained = 0
        self.phase = 'delegate'
        self.view = self.delegate = 0
        self.ready = False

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
