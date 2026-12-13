"""Apple Blocks ABI for the captured Swift closures in this arm64 app.

The invoke/copy/dispose pointers are guest machine code. Never treat them as
native function pointers. Main-queue deadlines use the same clock as DispatchTime.
"""
import heapq
import time
from collections import Counter, deque
from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_X20 as SELF

AFTER = ('$sSo17OS_dispatch_queueC8DispatchE10asyncAfter8deadline3qos5flags7executey'
         'AC0D4TimeV_AC0D3QoSVAC0D13WorkItemFlagsVyyXBtF')
ASYNC = ('$sSo17OS_dispatch_queueC8DispatchE5async5group3qos5flags7executey'
         'So0a1_b1_F0CSg_AC0D3QoSVAC0D13WorkItemFlagsVyyXBtF')


class Blocks:
    functions = ('_Block_copy', '_Block_release', 'lab_copy_done', 'dispatch_sync', AFTER, ASYNC)

    def __init__(self, vm):
        self.vm = vm
        self.stack_class = vm.alloc(32)
        self.heap_class = vm.alloc(32)
        self.copies = {}
        self.continuations = []
        self.pending = []
        self.ready = {}
        self.workers = deque()
        self.mesh_burst = 0
        self.finished = Counter()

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
        if name == 'dispatch_sync':
            # The caller keeps its block alive through synchronous return.
            # Do not allow a sync submission to overtake an earlier write.
            if a not in vm.foundation.queues or vm.handle(a,'OS_dispatch_queue')['concurrent']:
                raise NotImplementedError('dispatch_sync requires a known serial queue')
            require(not self.ready.get(a),'pending writes before synchronous dispatch')
            require(b in self.copies,'expected a copied synchronous block')
            return vm.branch(get(b+16),b)
        if name == ASYNC:
            queue = vm.uc.reg_read(SELF)
            if a or get(b) or get(c) or not queue or not (
                    queue == vm.foundation.main_queue or queue in vm.foundation.queues):
                raise NotImplementedError('async requires a known queue and default group, qos and flags')
            label = vm.handle(queue, 'OS_dispatch_queue')['label']
            fifo = self.ready.setdefault(queue, deque())
            require(len(fifo) < 256, 'dispatch backlog '+label)
            if not fifo and queue != vm.foundation.main_queue:
                self.workers.append(queue)
            fifo.append(self._retain(d))
            vm.ref(queue, 1)
            return 0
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

    def backlog(self):
        return {self.vm.handle(q, 'OS_dispatch_queue')['label']:len(fifo)
                for q,fifo in self.ready.items() if fifo}

    def drain_one(self, main_only=False):
        """Cooperative FIFO queues on one ARM64 CPU, outside emu_start."""
        vm = self.vm
        main = vm.foundation.main_queue
        queue = 0
        if self.pending and self.pending[0][0] <= time.monotonic_ns():
            _, block = heapq.heappop(self.pending)
        else:
            if self.ready.get(main):
                queue = main
            elif self.workers and not main_only:
                # Let already generated terrain reach the renderer promptly
                # while still making progress on generation and serial saves.
                if self.mesh_burst < 8:
                    for q in self.workers:
                        if vm.handle(q,'OS_dispatch_queue')['label']=='pebble.mesh':
                            self.workers.remove(q)
                            self.workers.appendleft(q)
                            break
                queue = self.workers.popleft()
                self.mesh_burst = (self.mesh_burst+1 if
                    vm.handle(queue,'OS_dispatch_queue')['label']=='pebble.mesh' else 0)
                if len(self.ready[queue]) > 1:self.workers.append(queue)
            else:return False
            block = self.ready[queue].popleft()
        self._execute(queue,block)
        return True

    def drain_serial(self):
        """Finish earlier serial writes before the guest's final sync save."""
        count=0
        for queue in list(self.workers):
            if self.vm.handle(queue,'OS_dispatch_queue')['concurrent']:continue
            while self.ready[queue]:
                require(count<256,'serial writes did not settle')
                block=self.ready[queue].popleft()
                if not self.ready[queue]:self.workers.remove(queue)
                self._execute(queue,block)
                count+=1
        return count

    def _execute(self,queue,block):
        vm=self.vm
        main=vm.foundation.main_queue
        label = vm.handle(queue or main,'OS_dispatch_queue')['label']
        # On a guest fault preserve PC/LR and capture for the stop report.
        # Calling the disposer in a finally block would erase that context.
        vm.call(vm.abi.get(block+16),block)
        vm.call(vm.abi.symbols['__Block_release'],block)
        if queue:vm.ref(queue,-1)
        self.finished[label] += 1
