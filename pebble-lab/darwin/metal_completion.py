"""Deliver Metal compilation results on bounded, translated guest workers.

Build with the existing synchronous backend while the request's objects
are live. Only block invocation and disposal run on the worker. Neither a
guest function pointer nor a guest object is passed to a host thread.
"""
from guest_workers import GuestWorkers, Job
from image import require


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
    ('MTLDevice', 'newRenderPipelineStateWithDescriptor:options:completionHandler:'):
        'newRenderPipelineStateWithDescriptor:options:reflection:error:',
}


class CompletionQueue(GuestWorkers):
    functions = GuestWorkers.names('compile')

    def __init__(self, system, stubs):
        super().__init__(system, stubs, 'compile')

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
        def enqueue(block):
            if self.enqueue(Job(block, outputs)):
                self.threads.pause()
            return 0
        return vm.callbacks.copy_then(handler, enqueue)
