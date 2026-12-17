"""Deliver Metal compilation results on bounded, translated guest workers.

Build with the existing synchronous backend while the request's objects
are live. Only block invocation and disposal run on the worker. Neither a
guest function pointer nor a guest object is passed to a host thread.
"""
from collections import deque

from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR


METHODS = {
    ('MTLDevice', 'newLibraryWithSource:options:completionHandler:'):
        'newLibraryWithSource:options:error:',
    ('MTLLibrary', 'newFunctionWithName:constantValues:completionHandler:'):
        'newFunctionWithName:constantValues:error:',
    ('MTLLibrary', 'newFunctionWithDescriptor:completionHandler:'):
        'newFunctionWithDescriptor:error:',
    ('MTLDevice', 'newComputePipelineStateWithFunction:completionHandler:'):
        'newComputePipelineStateWithFunction:error:',
    ('MTLDevice', 'newComputePipelineStateWithFunction:options:completionHandler:'):
        'newComputePipelineStateWithFunction:options:reflection:error:',
    ('MTLDevice', 'newComputePipelineStateWithDescriptor:options:completionHandler:'):
        'newComputePipelineStateWithDescriptor:options:reflection:error:',
    ('MTLDevice', 'newRenderPipelineStateWithDescriptor:completionHandler:'):
        'newRenderPipelineStateWithDescriptor:error:',
}


class CompletionQueue:
    functions = {'lab_compile_start', 'lab_compile_dispose', 'lab_compile_finish'}
    MAX_PENDING = 256
    MAX_WORKERS = 4

    def __init__(self, system, stubs):
        self.vm = system.vm
        self.threads = system.threads
        self.start = stubs['_lab_compile_start']
        self.dispose = stubs['_lab_compile_dispose']
        self.finish = stubs['_lab_compile_finish']
        self.idle = []
        self.work = deque()
        self.running = {}
        self.pending = self.completed = self.workers = 0

    def submit(self, receiver, kind, op, args):
        sync = METHODS.get((kind, op))
        if not sync:
            return NotImplemented
        argc = op.count(':') - 1
        handler = args[argc]
        require(handler, 'missing Metal completion handler')
        require(self.pending < self.MAX_PENDING, 'too many pending Metal completions')
        vm = self.vm
        if sync == 'newLibraryWithSource:options:error:':
            require(vm.runtime_compilation, 'runtime MSL compilation unavailable')
        reflection = 'reflection:' in sync
        # Keep the result's +1 reference and take explicit ownership of
        # autoreleased NSError and reflection objects until the block returns.
        pool = vm.service('objc_autoreleasePoolPush', 0, 0, 0, 0)
        try:
            error = vm.bytes(bytes(16))
            inputs = args[:argc] + ((error + 8, error) if reflection else (error,))
            if sync == 'newLibraryWithSource:options:error:':
                result = vm.message(receiver, sync, *inputs)
            else:
                result = vm.pipeline.send(receiver, sync, inputs)
            require(type(result) is int, 'unsupported Metal compilation request')
            info = (vm.ref(vm.abi.get(error + 8), 1),) if reflection else ()
            outputs = (result, *info, vm.ref(vm.abi.get(error), 1))
        finally:
            vm.service('objc_autoreleasePoolPop', pool, 0, 0, 0)
        self.pending += 1
        block, status = vm.callbacks.copy_block(handler)

        def enqueue():
            self.work.append((block, outputs))
            # The first worker can appear in a slice with no active quantum.
            # Yield here so even a caller spinning in pure guest code makes
            # forward progress. A callback can enqueue a second request.
            if self._kick():
                self.threads.pause()
            return 0

        if status is None:
            lr, _ = vm.callbacks.continuations[-1]
            vm.callbacks.continuations[-1] = (lr, enqueue)
            return None
        return enqueue()

    def _kick(self):
        if self.idle:
            thread = self.idle.pop()
            thread.pc, thread.context, thread.exited = self.start, None, False
            thread.pending_return = 0
            self.threads.ready.append(thread)
        elif self.workers < self.MAX_WORKERS:
            thread = self.threads.start(self.start, 0, service_queue=self)
            if thread is None:
                require(self.workers, 'no guest slot for a Metal completion')
                return False
            self.workers += 1
        else:
            return False
        self.running[thread.ident] = (self.work.popleft(), 'start', 0, 0)
        return True

    def call(self, name):
        vm, thread = self.vm, self.threads.current
        require(thread.service_queue is self and thread.ident in self.running,
                'Metal completion outside a worker')
        job, stage, lr, pool = self.running[thread.ident]
        require(name == 'lab_compile_' + stage, 'unexpected Metal completion phase')
        block, outputs = job
        if stage == 'start':
            lr = vm.uc.reg_read(LR)
            pool = vm.service('objc_autoreleasePoolPush', 0, 0, 0, 0)
            self.running[thread.ident] = (job, 'dispose', lr, pool)
            vm.uc.reg_write(LR, self.dispose)
            return vm.branch(vm.abi.get(block + 16), block, *outputs)
        if stage == 'dispose':
            self.running[thread.ident] = (job, 'finish', lr, pool)
            vm.uc.reg_write(LR, self.finish)
            return vm.callbacks._release(block)
        vm.service('objc_autoreleasePoolPop', pool, 0, 0, 0)
        for obj in outputs:
            vm.ref(obj, -1)
        vm.uc.reg_write(LR, lr)
        del self.running[thread.ident]
        self.pending -= 1
        self.completed += 1
        return 0

    def reap(self, thread):
        require(thread.ident not in self.running and not thread.pools and not thread.copy_stack
                and not thread.metal_stack and not thread.releasing, 'unfinished Metal callback')
        self.idle.append(thread)
        if self.work:
            self._kick()
