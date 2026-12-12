"""Apple Blocks ABI for the captured Swift closures in this arm64 app.

The invoke/copy/dispose pointers are guest machine code. Never treat them as
native function pointers. Main-queue deadlines use the same clock as DispatchTime.
"""
import heapq
import time
from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_X20 as SELF

AFTER = ('$sSo17OS_dispatch_queueC8DispatchE10asyncAfter8deadline3qos5flags7executey'
         'AC0D4TimeV_AC0D3QoSVAC0D13WorkItemFlagsVyyXBtF')


class Blocks:
    functions = ('_Block_copy', '_Block_release', 'lab_copy_done', AFTER)

    def __init__(self, vm):
        self.vm = vm
        self.stack_class = vm.alloc(32)
        self.heap_class = vm.alloc(32)
        self.copies = {}
        self.continuations = []
        self.pending = []

    def bind(self, stubs):
        stubs['__NSConcreteStackBlock'] = self.stack_class
        self.resume = stubs['_lab_copy_done']

    def _retain(self, p):
        require(p in self.copies, 'expected a copied block')
        self.copies[p] += 1
        self.vm.abi.put(p+8, 'I', 0x43000000 | (2*self.copies[p]))
        return p

    def _release(self, p):
        if not p: return 0
        vm, get = self.vm, self.vm.abi.get
        if get(p) == self.stack_class: return 0
        require(p in self.copies, 'unknown heap block')
        self.copies[p] -= 1
        if self.copies[p]:
            vm.abi.put(p+8, 'I', 0x43000000 | (2*self.copies[p]))
            return 0
        del self.copies[p]
        return vm.branch(get(get(p+24)+24), p)

    def call(self, name, a, b, c, d):
        vm = self.vm
        get, put = vm.abi.get, vm.abi.put
        if name == '_Block_copy':
            if not a: return 0
            if a in self.copies: return self._retain(a)
            require(get(a) == self.stack_class, 'unsupported block class')
            flags, desc = get(a+8,'I'), get(a+24)
            if flags != 0x42000000 or get(desc+8) != 48:
                raise NotImplementedError('unsupported Swift block capture layout')
            # Handle the arm64 signature + copy/dispose layout with one
            # captured function and one strong Swift context reference.
            dst = vm.bytes(bytes(vm.uc.mem_read(a,48)))
            put(dst,'QI',self.heap_class,flags | 0x1000002)
            self.copies[dst] = 1
            self.continuations.append((vm.uc.reg_read(LR),dst))
            vm.uc.reg_write(LR,self.resume)
            return vm.branch(get(desc+16),dst,a)
        if name == 'lab_copy_done':
            lr, dst = self.continuations.pop()
            vm.uc.reg_write(LR,lr)
            return dst
        if name == '_Block_release':
            return self._release(a)
        if name == AFTER:
            queue = vm.uc.reg_read(SELF)
            if not queue or queue != vm.foundation.main_queue or get(c):
                raise NotImplementedError('asyncAfter requires main queue + default flags')
            require(len(self.pending) < 128, 'too many delayed blocks')
            due = get(a)
            heapq.heappush(self.pending,(due,self._retain(d)))
            vm.trace.append('DispatchQueue.main.asyncAfter queued invoke='+hex(get(d+16)))
            return 0
        raise NotImplementedError(name)

    def drain_one(self):
        """Only between top-level guest calls, never inside emu_start."""
        if not self.pending or self.pending[0][0] > time.monotonic_ns(): return False
        _, block = heapq.heappop(self.pending)
        try:
            self.vm.call(self.vm.abi.get(block+16),block)
        finally:
            self.vm.call(self.vm.abi.symbols['__Block_release'],block)
        return True
