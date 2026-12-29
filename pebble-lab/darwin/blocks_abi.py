"""Apple Blocks ABI for the captured Swift closures in this arm64 app.

The invoke/copy/dispose pointers are guest machine code. Never treat them as
native function pointers. Main-queue deadlines use the same clock as DispatchTime.
"""
import heapq
import time
from collections import Counter, deque
from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_X20 as SELF
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_SP as SP

AFTER = ('$sSo17OS_dispatch_queueC8DispatchE10asyncAfter8deadline3qos5flags7executey'
         'AC0D4TimeV_AC0D3QoSVAC0D13WorkItemFlagsVyyXBtF')
ASYNC = ('$sSo17OS_dispatch_queueC8DispatchE5async5group3qos5flags7executey'
         'So0a1_b1_F0CSg_AC0D3QoSVAC0D13WorkItemFlagsVyyXBtF')


class Blocks:
    functions = ('_Block_copy','_Block_release','_Block_object_assign','_Block_object_dispose',
                 'lab_copy_done','lab_metal_next','lab_deallocator_next','dispatch_sync',AFTER,ASYNC)

    def __init__(self, vm):
        self.vm = vm
        self.stack_class = vm.alloc(32)
        self.heap_class = vm.alloc(32)
        self.global_class = vm.alloc(32)
        self.metal_stack=[]
        self.deallocators = []
        self.releasing = []
        self.byrefs={}
        self.copies = {}
        self.continuations = []
        self.pending = []
        self.ready = {}
        self.workers = deque()
        self.mesh_burst = 0
        self.finished = Counter()

    def bind(self, stubs):
        stubs['__NSConcreteStackBlock'] = self.stack_class
        stubs['__NSConcreteGlobalBlock']=self.global_class
        self.next_handler=stubs['_lab_metal_next']
        self.next_deallocator=stubs['_lab_deallocator_next']
        self.resume = stubs['_lab_copy_done']

    def copy_block(self,a):
        vm,get,put=self.vm,self.vm.abi.get,self.vm.abi.put
        if not a or get(a)==self.global_class:return a,0
        if a in self.copies:return self._retain(a),0
        require(get(a)==self.stack_class,'unsupported block class')
        flags,desc=get(a+8,'I'),get(a+24)
        n=get(desc+8)
        require(32<=n<=65536 and not (flags&0x11000000),'unsupported block layout')
        dst=vm.bytes(bytes(vm.uc.mem_read(a,n)))
        put(dst,'QI',self.heap_class,(flags&0xfe000000)|0x1000002)
        self.copies[dst]=1
        if flags&0x2000000:
            self.continuations.append((vm.uc.reg_read(LR),dst))
            vm.uc.reg_write(LR,self.resume)
            return dst,vm.branch(get(desc+16),dst,a)
        return dst,0

    def copy_then(self, block, enqueue):
        """Do not submit a block until all its guest copy helpers have returned."""
        copied, status = self.copy_block(block)
        if status is None:
            lr, _ = self.continuations[-1]
            self.continuations[-1] = (lr, lambda: enqueue(copied))
            return None
        return enqueue(copied)

    def drain_deallocators(self):
        # Invocations run as guest ARM64. Preserve the return value and PC
        # of the import which dropped the last resource reference.
        vm = self.vm
        pending, self.deallocators = self.deallocators, []
        # A dropped command buffer disposes its handler captures without
        # calling the handler. Only buffer deallocators have an address.
        work = deque((item, invoke) for item in pending
                     for invoke in ((True, False) if item[1] is not None else (False,)))
        self.releasing.append((vm.uc.context_save(), work))
        return self._deallocate()

    def discard_handlers(self, blocks):
        self.deallocators.extend((block, None, 0) for block in blocks)

    def _deallocate(self):
        context, work = self.releasing[-1]
        vm = self.vm
        while work:
            (block, addr, size), invoke = work.popleft()
            vm.uc.reg_write(LR, self.next_deallocator)
            if invoke:
                return vm.branch(vm.abi.get(block + 16), block, addr, size)
            if self._release(block) is None:
                return None
        self.releasing.pop()
        vm.uc.context_restore(context)
        return None

    def notification(self, notice, methods, handlers):
        """Snapshot observers so callbacks can unregister during delivery."""
        vm = self.vm
        work = deque()
        for receiver, selector in methods:
            imp = vm.objc.resolve(receiver, selector)
            require(imp, 'unresolved notification selector')
            work.append(('notify', (imp, receiver, selector)))
        for _, block in handlers:
            copied, status = self.copy_block(block)
            require(status == 0, 'expected retained notification block')
            work.extend((('invoke', copied), ('release', copied)))
        self.metal_stack.append((vm.uc.reg_read(LR), vm.ref(notice, 1), work))
        return self._advance()

    def group_handlers(self, groups):
        """Run each group's blocks with its original command and return PC."""
        vm = self.vm
        lr = vm.uc.reg_read(LR)
        for cmd, blocks in reversed(groups):
            work = deque((fn, ptr) for ptr in blocks for fn in ('invoke', 'release'))
            self.metal_stack.append((lr, vm.ref(cmd, 1), work))
            lr = self.next_handler
        return self._advance()

    def handlers(self,cmd,blocks,*,resume=None):
        # Invoke scheduled or completed handlers in registration order on
        # the translated thread. A deferred completion can interrupt a guest
        # import before it starts. Restore its entire CPU state afterwards.
        if not blocks:
            return 0
        work = deque((fn, ptr) for ptr in blocks for fn in ('invoke', 'release'))
        if resume is not None:
            # A slice can end inside a leaf function. Its Darwin red zone
            # remains live even when it is interrupted between imports.
            vm = self.vm
            sp = vm.uc.reg_read(SP)
            thread = vm.extension.threads.current
            require(thread.stack + 128 <= sp <= thread.stack + thread.size, 'invalid graphics callback stack')
            vm.uc.reg_write(SP, sp - 128)
            saved, thread.pending_return = thread.pending_return, 0
            work.append(('resume', (*resume, saved)))
        self.metal_stack.append((self.vm.uc.reg_read(LR), self.vm.ref(cmd, 1), work))
        return self._advance()

    def _advance(self):
        vm=self.vm
        lr,cmd,work=self.metal_stack[-1]
        while work:
            action,block=work.popleft()
            if action == 'resume':
                self.metal_stack.pop()
                vm.ref(cmd, -1)
                context, pc, pending = block
                vm.uc.context_restore(context)
                vm.uc.reg_write(PC, pc)
                vm.extension.threads.current.pending_return = pending
                return None
            vm.uc.reg_write(LR,self.next_handler)
            if action=='notify':return vm.branch(*block,cmd)
            if action=='invoke':return vm.branch(vm.abi.get(block+16),block,cmd)
            if self._release(block) is None:return None
        self.metal_stack.pop()
        vm.ref(cmd,-1)
        vm.uc.reg_write(LR,lr)
        return 0

    def _refbits(self,p):
        flags=self.vm.abi.get(p+8,'I')&0xff000000
        self.vm.abi.put(p+8,'I',flags|(2*self.copies[p]))

    def _retain(self, p):
        require(p in self.copies, 'expected a copied block')
        self.copies[p] += 1
        self._refbits(p)
        return p

    def _release(self, p):
        if not p: return 0
        vm, get = self.vm, self.vm.abi.get
        if get(p) in (self.stack_class,self.global_class):return 0
        require(p in self.copies, 'unknown heap block')
        self.copies[p] -= 1
        if self.copies[p]:
            self._refbits(p)
            return 0
        del self.copies[p]
        if not get(p+8,'I')&0x2000000:return 0
        return vm.branch(get(get(p+24)+24), p)

    def call(self, name, a, b, c, d):
        vm = self.vm
        get, put = vm.abi.get, vm.abi.put
        if name=='lab_metal_next':return self._advance()
        if name=='lab_deallocator_next':return self._deallocate()
        if name=='_Block_object_assign':
            if c&255==8:
                # __block fields contain a forwarding pointer. The first
                # escaping copy moves the cell, including its captured value.
                cell=get(b+8)
                if cell not in self.byrefs:
                    flags,n=get(cell+16,'I'),get(cell+20,'I')
                    require(cell==b and 24<=n<=65536,'invalid byref cell')
                    dst=vm.bytes(bytes(vm.uc.mem_read(cell,n)))
                    put(cell+8,'Q',dst)
                    put(dst+8,'QI',dst,(flags&0xfe000000)|0x1000004)
                    self.byrefs[dst]=2
                    put(a,'Q',dst)
                    if flags&0x2000000:
                        require(n>=40,'truncated byref helpers')
                        return vm.branch(get(cell+24),dst,cell)
                else:
                    self.byrefs[cell]+=1
                    put(a,'Q',cell)
                return 0
            if c&255==7:
                # Capturing another block requires its own escaping copy.
                # A nested ARM64 helper can redirect execution recursively.
                block, status = self.copy_block(b)
                put(a, 'Q', block)
                return status
            if c&255 in (131,135):
                put(a,'Q',b)
                return 0
            require(c&255==3,'unsupported block field '+str(c))
            put(a,'Q',vm.ref(b,1))
            return 0
        if name=='_Block_object_dispose':
            if b&255==8:
                cell=get(a+8)
                if cell not in self.byrefs:
                    require(cell==a and not get(a+16,'I')&0x1000000,'unknown byref cell')
                    return 0
                self.byrefs[cell]-=1
                if not self.byrefs[cell]:
                    del self.byrefs[cell]
                    if get(cell+16,'I')&0x2000000:return vm.branch(get(cell+32),cell)
                return 0
            if b&255==7:return self._release(a)
            if b&255 in (131,135):return 0
            require(b&255==3,'unsupported block field '+str(b))
            vm.ref(a,-1)
            return 0
        if name == '_Block_copy':
            dst,result=self.copy_block(a)
            return None if result is None else dst
        if name == 'lab_copy_done':
            lr, dst = self.continuations.pop()
            vm.uc.reg_write(LR,lr)
            # A queued handler becomes runnable only after the guest copy
            # helper has retained all of its captures, even across a yield.
            if callable(dst):
                return dst()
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

    def enqueue_main(self, copied):
        queue = self.vm.foundation.main_queue
        fifo = self.ready.setdefault(queue, deque())
        require(queue and len(fifo) < 256, 'invalid main queue or dispatch backlog')
        fifo.append(copied)
        self.vm.ref(queue, 1)
        return 0

    def backlog(self):
        return {self.vm.handle(q, 'OS_dispatch_queue')['label']:len(fifo)
                for q,fifo in self.ready.items() if fifo}

    def drain_worker(self):
        """Run one Swift queue item, rotating ready queues in submission order."""
        if not self.workers:
            return False
        queue = self.workers.popleft()
        fifo = self.ready[queue]
        block = fifo.popleft()
        # Requeue before executing. A callback can append to the current
        # queue or submit to another queue while its body is running.
        if fifo:
            self.workers.append(queue)
        self._execute(queue, block)
        return True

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
                queue = self.workers[0]
                self.mesh_burst = (self.mesh_burst+1 if
                    vm.handle(queue,'OS_dispatch_queue')['label']=='pebble.mesh' else 0)
                return self.drain_worker()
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
