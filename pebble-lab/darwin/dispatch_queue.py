"""Bounded C Dispatch queues and groups for the general ARM64 launcher."""
from collections import deque
from dataclasses import dataclass
from unicorn.arm64_const import UC_ARM64_REG_LR as LR

import clocks
from guest_workers import GuestWorkers, Job
from image import require


QUEUE = 'OS_dispatch_queue'
GROUP = 'OS_dispatch_group'
SUBMISSIONS = {'dispatch_async', 'dispatch_sync', 'dispatch_group_async', 'dispatch_group_notify',
               'dispatch_barrier_async', 'dispatch_barrier_sync'}


@dataclass
class ApplyBatch:
    count: int
    next_index: int
    active: int
    caller: int


@dataclass
class ApplyJob(Job):
    batch: ApplyBatch = None


@dataclass
class EventJob(Job):
    """One retained shared event and a scalar signal value as block arguments."""


@dataclass
class InlineApply:
    function: int
    argument: int
    count: int
    link: int
    index: int = 0


class DispatchQueues(GuestWorkers):
    callbacks = GuestWorkers.names('dispatch')
    functions = (callbacks | SUBMISSIONS | {name + '_f' for name in SUBMISSIONS}
                 | {'dispatch_queue_create', 'dispatch_group_create', 'dispatch_group_enter',
                    'dispatch_group_leave', 'dispatch_group_wait', 'dispatch_apply', 'dispatch_apply_f',
                    'lab_dispatch_apply_next'})

    def __init__(self, system, stubs):
        super().__init__(system, stubs, 'dispatch')
        self.concurrent_attr = 0
        self.iterations = 0
        self.inline = {}
        if '__dispatch_queue_attr_concurrent' in self.vm.image.binds.values():
            self.concurrent_attr = self.vm.alloc(8)
            stubs['__dispatch_queue_attr_concurrent'] = self.concurrent_attr

    def _enter(self, ptr):
        group = self.vm.handle(ptr, GROUP)
        require(group['count'] < 0xffffffff, 'dispatch group overflow')
        if not group['count']:
            self.vm.ref(ptr, 1)
        group['count'] += 1

    def _leave(self, ptr):
        group = self.vm.handle(ptr, GROUP)
        require(group['count'], 'unbalanced dispatch_group_leave')
        group['count'] -= 1
        if group['count']:
            return False
        # Wake only waiters for the completed generation. A later enter
        # must not consume a notification or a previous wait result.
        key = (GROUP, ptr, group['generation'])
        while self.threads.signal_semaphore(key):
            pass
        group['generation'] += 1
        pending, group['notify'] = group['notify'], []
        started = False
        for job in pending:
            started |= self._submit(job)
        self.vm.ref(ptr, -1)
        return started

    def _submit(self, job):
        state = self.vm.handle(job.queue, QUEUE)
        if state.get('global_queue'):
            return self.enqueue(job)
        state['waiting'].append(job)
        return self._drain(state)

    def _drain(self, state):
        # Include runnable work that has not acquired a worker yet. A
        # barrier cannot overtake an earlier job waiting for a stack.
        started = False
        waiting = state['waiting']
        while waiting and not state['barrier']:
            if state['active'] and (not state['concurrent'] or waiting[0].barrier):
                break
            job = waiting.popleft()
            state['active'] += 1
            state['barrier'] = job.barrier
            started |= self.enqueue(job)
        return started

    def finished(self, job):
        if isinstance(job, EventJob):
            self.vm.ref(job.outputs[0], -1)
        if isinstance(job, ApplyJob):
            job.batch.active -= 1
            if not job.batch.active:
                require(self.threads.wake(('dispatch_apply', job.batch.caller)), 'lost apply waiter')
        if job.group:
            self._leave(job.group)
        if job.waiter:
            require(self.threads.wake(('dispatch_sync', job.waiter)), 'lost synchronous dispatch waiter')
        state = self.vm.handle(job.queue, QUEUE)
        if not state.get('global_queue'):
            require(state['active'] and state['barrier'] == job.barrier, 'invalid Dispatch completion')
            state['active'] -= 1
            state['barrier'] = False
            self._drain(state)
        self.vm.ref(job.queue, -1)

    def reserve_event(self, queue):
        require(self.vm.handle(queue, QUEUE).get('dispatch'), 'expected a C dispatch queue')
        require(self.pending < self.MAX_PENDING, 'too many outstanding Dispatch jobs')
        self.pending += 1
        self.vm.ref(queue, 1)

    def discard_event(self, queue, block):
        self.pending -= 1
        self.vm.ref(queue, -1)
        if not getattr(self.vm, 'closing', False):
            self.vm.callbacks.discard_handlers([block])

    def submit_event(self, queue, block, event, value):
        return self._submit(EventJob(block, (self.vm.ref(event, 1), value), queue=queue))

    def another_iteration(self, job):
        if not isinstance(job, ApplyJob):
            return False
        batch = job.batch
        self.iterations += 1
        if batch.next_index == batch.count:
            return False
        job.outputs = (batch.next_index,)
        batch.next_index += 1
        return True

    def _apply(self, count, queue, arg, function, is_function):
        if not count:
            return 0
        require(function if is_function else arg, 'missing apply function or block')
        vm = self.vm
        if not queue:
            queue = vm.extension.dispatch_data.call('dispatch_get_global_queue', 0, 0, 0, 0)
        state = vm.handle(queue, QUEUE)
        require(state.get('dispatch'), 'expected a C dispatch queue')
        caller = self.threads.current.ident
        target = function if is_function else 0
        # A nested apply on an automatic or global queue must not starve
        # behind four outer workers waiting for its completion.
        if caller in self.running and state.get('global_queue'):
            fn = target or vm.abi.get(arg+16)
            self.inline.setdefault(caller, []).append(InlineApply(fn, arg, count, vm.uc.reg_read(LR)))
            vm.uc.reg_write(LR, vm.extension.symbols['_lab_dispatch_apply_next'])
            return vm.branch(fn, arg, 0)
        if caller in self.running and self.running[caller][0].queue == queue:
            require(state['concurrent'] and not state.get('barrier'), 'recursive apply to an exclusive queue')
        # Reserve one guest job per participant. Hand the remaining indices
        # to workers as they return, keeping storage independent of count.
        width = min(count, self.MAX_WORKERS if state['concurrent'] else 1, self.MAX_PENDING-self.pending)
        require(width > 0, 'too many outstanding Dispatch jobs')
        batch = ApplyBatch(count, width, width, caller)
        self.pending += width
        for n in range(width):
            vm.ref(queue, 1)
            self._submit(ApplyJob(arg, (n,), function=target, borrowed=True, queue=queue, batch=batch))
        self.threads.pause('dispatch_apply', caller)
        return 0

    def _apply_next(self):
        vm, caller = self.vm, self.threads.current.ident
        require(self.inline.get(caller), 'missing nested apply continuation')
        frame = self.inline[caller][-1]
        self.iterations += 1
        frame.index += 1
        if frame.index < frame.count:
            vm.uc.reg_write(LR, vm.extension.symbols['_lab_dispatch_apply_next'])
            return vm.branch(frame.function, frame.argument, frame.index)
        self.inline[caller].pop()
        if not self.inline[caller]:
            del self.inline[caller]
        vm.uc.reg_write(LR, frame.link)
        return 0

    def _schedule(self, op, args):
        function = op.endswith('_f')
        kind = op.removesuffix('_f')
        group = 0
        if kind.startswith('dispatch_group_'):
            group, *args = args
            require(group, 'missing dispatch group')
        queue, argument = args[:2]
        target = args[2] if function else 0
        require((target if function else argument), 'missing dispatch function or block')
        state = self.vm.handle(queue, QUEUE)
        if op == 'dispatch_async' and queue == getattr(getattr(self.vm, 'foundation', None), 'main_queue', None):
            return self.vm.callbacks.copy_then(argument, self.vm.callbacks.enqueue_main)
        if not state.get('dispatch') and op == 'dispatch_sync':
            # Preserve the original Swift serial-queue path.
            return self.vm.callbacks.call(op, queue, argument, 0, 0)
        require(state.get('dispatch'), 'expected a C dispatch queue')
        require(self.pending < self.MAX_PENDING, 'too many outstanding Dispatch jobs')
        sync = kind in ('dispatch_sync', 'dispatch_barrier_sync')
        barrier = kind.startswith('dispatch_barrier_') and not state.get('global_queue')
        caller = self.threads.current.ident
        if sync and caller in self.running and self.running[caller][0].queue == queue:
            require(state['concurrent'], 'synchronous dispatch to active serial queue')
            require(not (barrier or state.get('barrier')), 'recursive Dispatch barrier')
        gen = None
        if kind == 'dispatch_group_async':
            self._enter(group)
        elif kind == 'dispatch_group_notify':
            obj = self.vm.handle(group, GROUP)
            if obj['count']:
                gen = obj['generation']
                self.vm.ref(group, 1)
        self.pending += 1
        self.vm.ref(queue, 1)

        def enqueue(copied):
            job = Job(copied, function=target, borrowed=sync, queue=queue, barrier=barrier,
                      group=group if kind == 'dispatch_group_async' else 0,
                      waiter=caller if sync else 0)
            if gen is not None:
                obj = self.vm.handle(group, GROUP)
                waiting = obj['generation'] == gen
                if waiting:
                    obj['notify'].append(job)
                self.vm.ref(group, -1)
                if waiting:
                    return 0
            started = self._submit(job)
            if sync:
                self.threads.pause('dispatch_sync', caller)
            elif started:
                self.threads.pause()
            return 0

        if function or sync:
            return enqueue(argument)
        return self.vm.callbacks.copy_then(argument, enqueue)

    def dispatch(self, name, *args):
        if name in self.callbacks:
            return self.call(name)
        if name in ('dispatch_apply', 'dispatch_apply_f'):
            return self._apply(*args[:4], name == 'dispatch_apply_f')
        if name == 'lab_dispatch_apply_next':
            return self._apply_next()
        a, b = args[:2]
        if name == 'dispatch_queue_create':
            require(not b or b == self.concurrent_attr, 'unsupported queue attributes')
            # Queue labels are guest data. Do not expose them in traces.
            return self.vm.obj(QUEUE, dict(label='guest', concurrent=bool(b), dispatch=True,
                                           waiting=deque(), active=0, barrier=False))
        if name == 'dispatch_group_create':
            return self.vm.obj(GROUP, dict(count=0, generation=0, notify=[]))
        if name == 'dispatch_group_enter':
            self._enter(a)
            return 0
        if name == 'dispatch_group_leave':
            if self._leave(a):
                self.threads.pause()
            return 0
        if name == 'dispatch_group_wait':
            group = self.vm.handle(a, GROUP)
            if not group['count']:
                return 0
            key = (GROUP, a, group['generation'])
            return self.threads.wait_semaphore(key, clocks.semaphore_expiry(b))
        return self._schedule(name, args)
