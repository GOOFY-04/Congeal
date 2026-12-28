"""One scheduled graphics submission on the translated guest thread.

The driver owns execution. Only the offscreen readback worker may wait on
the independent blit. Guest code and reference accounting never run on a
host callback thread.
"""
import time

from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0
from image import require
from metal_abi import state_records

# Permit only local work and recording. Unknown imports/selectors join first,
# as they could wait on a handler, expose a mapped result, or schedule a guest.
LOCAL_IMPORTS = frozenset((
    'objc_retain', 'objc_release', 'objc_retainAutoreleasedReturnValue', 'objc_autoreleaseReturnValue',
    'objc_autoreleasePoolPush', 'objc_autoreleasePoolPop', 'objc_autorelease',
    '_Block_object_dispose', '_Block_object_assign', 'lab_copy_done',
    'gettimeofday', 'CACurrentMediaTime', '__sincosf_stret', 'memcpy', 'memmove', 'memset', 'bzero',
))

LOCAL_SELECTORS = frozenset((
    'retain', 'release', 'autorelease', 'waitUntilScheduled',
    'computeCommandEncoder', 'blitCommandEncoder', 'endEncoding',
    'setComputePipelineState:', 'setBuffer:offset:atIndex:', 'setTexture:atIndex:',
    'setSamplerState:atIndex:', 'setBytes:length:atIndex:', 'setBufferOffset:atIndex:',
    'dispatchThreads:threadsPerThreadgroup:', 'dispatchThreadgroups:threadsPerThreadgroup:',
    'dispatchThreadgroupsWithIndirectBuffer:indirectBufferOffset:threadsPerThreadgroup:',
    'memoryBarrierWithResources:count:', 'memoryBarrierWithScope:',
    'copyFromBuffer:sourceOffset:toBuffer:destinationOffset:size:', 'addCompletedHandler:',
    # These are local state accessors in the offscreen AppKit shim.
    'update:', 'nextEventMatchingMask:untilDate:inMode:dequeue:', 'mainScreen', 'frame',
    'contentView', 'bounds', 'mouseLocationOutsideOfEventStream', 'isKeyWindow', 'arrowCursor', 'set',
))


def eligible(enc, cmd, state):
    vm = enc.vm
    if (enc.readback_executor is None or not vm.timed_slices or vm.callbacks.metal_stack
            or not state.get('retainedReferences') or cmd in enc.borrowed
            or not state['targets'] or not state['draws']
            or not (state['present'] or state.get('scheduled'))
            or state.get('events') or state.get('indirect') or state.get('downloads')
            or state.get('textureDownloads') or enc.transfer_log is not None
            or enc.compute_replay is not None or enc.readback_hash is not None):
        return False
    queue = enc.queues.queues.get(state['commandQueue'])
    threads = vm.extension.threads
    if (queue is None or queue.active >= queue.limit or queue.waiting
            or threads.current is not threads.main):
        return False
    # Managed aliases, no-copy buffers and fences have additional visibility
    # rules. Keep them on the synchronous path. The guest is still responsible
    # for not mutating in-flight shared memory through previously mapped pointers.
    gpu = vm.metal_abi
    if any(p in gpu.buffer_textures or p in gpu.buffers and
           ('staging' in gpu.buffers[p] or 'borrowed' in gpu.buffers[p])
           for p in enc.active[cmd]):
        return False
    return not any(r.op in (39, 40, 41, 42, 48, 49) for r in state_records(state['records']))


class Submission:
    def __init__(self, encoder, cmd, state, cb, started, committed, saved=0, grouped=None):
        self.encoder = encoder
        self.vm = vm = encoder.vm
        self.cmd = vm.ref(cmd, 1)
        self.state, self.cb = state, cb
        self.started, self.committed = started, committed
        self.saved, self.grouped = saved, grouped
        self.scheduled = time.perf_counter_ns()

    def abandon(self):
        vm = self.vm
        vm.pending_graphics = None
        try:
            vm.metal.checked(vm.metal_abi.lib.rm_wait(self.cb, False))
        finally:
            vm.metal.destroy(self.cb)
            vm.ref(self.cmd, -1)

    def boundary(self, name, args):
        if name == 'dispatch_semaphore_wait':
            # The guest library itself consumes a token when available. Do
            # not change the count here. A blocking wait needs the previous
            # completion first, as it can be the producer of the next token.
            p = self.vm.uc.reg_read(X0) if args is None else args[0]
            return not self.vm.handle(p, 'OS_dispatch_semaphore')['count']
        if name != 'objc_msgSend':
            return name not in LOCAL_IMPORTS
        vm = self.vm
        if args is None:
            args = vm.uc.reg_read_batch((X0, X0 + 1))
        p, sel = args[0], args[1]
        if not p:
            return False
        op = vm.objc.selector_name(sel)
        if p == self.cmd and op not in ('retain', 'release', 'waitUntilScheduled'):
            return True
        if op in ('commandBuffer', 'commandBufferWithDescriptor:', 'commandBufferWithUnretainedReferences'):
            queue = self.encoder.queues.queues.get(p)
            return queue is None or queue.active >= queue.limit
        if op in ('contents', 'didModifyRange:'):
            return p in self.encoder.active[self.cmd]
        return op not in LOCAL_SELECTORS

    def interrupt(self, name, pc=None, *, args=None):
        """Run before an import, once. Never replay an executed operation."""
        vm = self.vm
        if vm.callbacks.metal_stack or not self.boundary(name, args):
            return False
        enc, state = self.encoder, self.state
        samples = []
        vm.pending_graphics = None
        try:
            try:
                joined = time.perf_counter_ns()
                completed = enc._wait_batch(self.cb, samples)
            finally:
                vm.metal.destroy(self.cb)
            wait = self.scheduled - self.committed + completed - joined
            enc._retire_batch(state['records'], self.started, wait, self.saved, self.grouped)
            enc.deferred_wait_ns += completed - joined
            enc.deferred_ns += joined - self.scheduled
            enc.deferred_commands += 1
            resume = None
            if state.get('completed'):
                if pc is None:
                    pc = vm.uc.reg_read(PC) - 4
                    require(vm.imports.get(pc) == '_' + name, 'invalid suspended graphics import')
                resume = vm.uc.context_save(), pc
            enc._complete(self.cmd, state, samples, {}, state['records'], 0, resume=resume)
            return resume is not None
        finally:
            vm.ref(self.cmd, -1)
