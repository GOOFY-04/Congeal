"""Guest Metal queue capacity and ownership across synchronous host submissions."""
from collections import deque
from dataclasses import dataclass, field

from image import require

QUEUE = 'MTLCommandQueue'
DESCRIPTOR = 'MTLCommandBufferDescriptor'
NEW = 'newCommandQueueWithMaxCommandBufferCount:'
CONFIGURED = 'commandBufferWithDescriptor:'
BORROWED = 'commandBufferWithUnretainedReferences'
DEFAULT_COUNT = 64


@dataclass
class Queue:
    limit: int
    handle: int = 0
    active: int = 0
    waiting: deque = field(default_factory=deque)
    enqueued: deque = field(default_factory=deque)
    wait_misses: int = 0
    wait_cooldown: int = 0
    refresh_misses: int = 0
    refresh_cooldown: int = 0


class CommandQueues:
    def __init__(self, encoder):
        self.encoder = encoder
        self.vm = encoder.vm
        self.queues = {}
        self.commands = {}
        self.deferred = set()
        self.created = self.native_count = self.waits = self.unretained = 0

    def create(self, device, limit):
        require(0 < limit <= 0xffffffff, 'invalid Metal command buffer count')
        ptr = self.vm.obj(QUEUE, device)
        self.vm.objc.owned_arrays[ptr] = (self.vm.ref(device, 1),)
        self.queues[ptr] = Queue(limit)
        self.created += 1
        return ptr

    def native(self, ptr, device, stack):
        # The internal single-frame renderer can create a command directly.
        # Only guest queues have an Objective-C lifetime and reusable handle.
        vm = self.vm
        state = self.queues.get(ptr)
        if state is not None and state.handle:
            return state.handle
        handle = vm.metal.checked(vm.metal_abi.lib.rm_object(device, 1, state.limit if state else DEFAULT_COUNT))
        self.native_count += 1
        if state is None:
            stack.callback(vm.metal.destroy, handle)
        else:
            state.handle = handle
        return handle

    def buffer(self, ptr, op, args):
        vm = self.vm
        retained = op != BORROWED
        if op == CONFIGURED:
            desc = vm.handle(args[0], DESCRIPTOR)
            require(desc and not desc['errorOptions'], 'extended command error reporting unavailable')
            retained = bool(desc['retainedReferences'])
        state = self.queues.get(ptr)
        if state and state.active == state.limit:
            threads = getattr(vm.extension, 'threads', None)
            require(threads is not None, 'Metal command queue has no free buffer')
            self.waits += 1
            state.waiting.append((threads.current, retained))
            vm.ref(ptr, 1)
            threads.pause('command_buffer', ptr)
            return 0
        return vm.autorelease(self._allocate(ptr, retained))

    def _allocate(self, ptr, retained):
        cmd = self.encoder._command(self.vm.handle(ptr, QUEUE), ptr, retained)
        if ptr in self.queues:
            self.commands[cmd] = ptr
            self.queues[ptr].active += 1
        if not retained:
            self.unretained += 1
        return cmd

    def enqueue(self, cmd, value):
        queue = self.queues.get(value['commandQueue'])
        require(queue is not None and not value['status'] and not value.get('enqueued'),
                'invalid Metal enqueue')
        queue.enqueued.append(cmd)
        value['enqueued'] = True
        return 0

    def commit(self, cmd, value):
        queue = self.queues.get(value['commandQueue'])
        if not queue or not queue.enqueued:
            return self.encoder._submit(cmd, value)
        require(not value['status'] and not value['encoder'], 'invalid Metal commit')
        require(not value.get('commandDebugDepth'), 'unclosed command debug group')
        if queue.enqueued[0] != cmd:
            # A commit without an explicit enqueue takes the next position.
            # Keep the command alive even if its autorelease pool is drained.
            if not value.get('enqueued'):
                self.enqueue(cmd, value)
            value['status'] = 2
            self.deferred.add(self.vm.ref(cmd, 1))
            return 0

        queue.enqueued.popleft()
        value.pop('enqueued', None)
        if not queue.enqueued or queue.enqueued[0] not in self.deferred:
            return self.encoder._submit(cmd, value)

        # Issue only the contiguous committed prefix, in reservation order.
        # Finish it synchronously before jumping into any guest callbacks.
        group, held = [(cmd, value)], []
        callbacks = []
        try:
            while queue.enqueued and queue.enqueued[0] in self.deferred:
                ptr = queue.enqueued.popleft()
                self.deferred.remove(ptr)
                held.append(ptr)
                group.append((ptr, self.vm.handle(ptr, 'MTLCommandBuffer')))
            for ptr, state in group:
                state.pop('enqueued', None)
                state['status'] = 0
                state['queueCallbacks'] = callbacks
                try:
                    self.encoder._submit(ptr, state)
                finally:
                    state.pop('queueCallbacks', None)
            if callbacks:
                return self.vm.callbacks.group_handlers(callbacks)
            return 0
        finally:
            for ptr in held:
                self.vm.ref(ptr, -1)

    def finish(self, cmd):
        ptr = self.commands.pop(cmd, 0)
        if not ptr:
            return
        state = self.queues[ptr]
        if cmd in state.enqueued:
            state.enqueued.remove(cmd)
        state.active -= 1
        if cmd in self.deferred:
            self.deferred.remove(cmd)
            self.vm.ref(cmd, -1)
        if state.waiting and not getattr(self.vm, 'closing', False):
            waiter, retained = state.waiting.popleft()
            require(waiter.wait == ('command_buffer', ptr), 'stale Metal queue waiter')
            # Reserve the slot before making the waiter runnable. Another
            # thread must not obtain it in the interval before the switch.
            waiter.resume_object = self._allocate(ptr, retained)
            waiter.wait = ()
            self.vm.extension.threads.ready.append(waiter)
            self.vm.ref(ptr, -1)

    def release(self, ptr):
        state = self.queues.pop(ptr, None)
        if state and state.handle:
            self.vm.metal.destroy(state.handle)

    def close(self):
        for ptr in list(self.queues):
            self.release(ptr)
