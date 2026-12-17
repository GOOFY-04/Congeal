"""Bounded C Dispatch queues and groups for the general ARM64 launcher."""
from collections import deque

import clocks
from guest_workers import GuestWorkers, Job
from image import require


QUEUE = 'OS_dispatch_queue'
GROUP = 'OS_dispatch_group'
SUBMISSIONS = {'dispatch_async', 'dispatch_sync', 'dispatch_group_async', 'dispatch_group_notify'}


class DispatchQueues(GuestWorkers):
    callbacks = GuestWorkers.names('dispatch')
    functions = (callbacks | SUBMISSIONS | {name + '_f' for name in SUBMISSIONS}
                 | {'dispatch_queue_create', 'dispatch_group_create', 'dispatch_group_enter',
                    'dispatch_group_leave', 'dispatch_group_wait'})

    def __init__(self, system, stubs):
        super().__init__(system, stubs, 'dispatch')
        self.concurrent_attr = 0
        if '__dispatch_queue_attr_concurrent' in self.vm.image.binds.values():
            self.concurrent_attr = self.vm.alloc(8)
            stubs['__dispatch_queue_attr_concurrent'] = self.concurrent_attr
        self.serial = {}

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
        if not self.vm.handle(job.queue, QUEUE)['concurrent']:
            if job.queue in self.serial:
                self.serial[job.queue].append(job)
                return False
            self.serial[job.queue] = deque()
        return self.enqueue(job)

    def finished(self, job):
        if job.group:
            self._leave(job.group)
        if job.waiter:
            require(self.threads.wake(('dispatch_sync', job.waiter)), 'lost synchronous dispatch waiter')
        if job.queue in self.serial:
            waiting = self.serial[job.queue]
            if waiting:
                self.work.append(waiting.popleft())
            else:
                del self.serial[job.queue]
        self.vm.ref(job.queue, -1)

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
        if not state.get('dispatch') and op == 'dispatch_sync':
            # Preserve the original Swift serial-queue path.
            return self.vm.callbacks.call(op, queue, argument, 0, 0)
        require(state.get('dispatch'), 'expected a C dispatch queue')
        require(self.pending < self.MAX_PENDING, 'too many outstanding Dispatch jobs')
        sync = kind == 'dispatch_sync'
        caller = self.threads.current.ident
        if sync and not state['concurrent'] and caller in self.running:
            require(self.running[caller][0].queue != queue, 'synchronous dispatch to active serial queue')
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
            job = Job(copied, function=target, borrowed=sync, queue=queue,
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
        a, b = args[:2]
        if name == 'dispatch_queue_create':
            require(not b or b == self.concurrent_attr, 'unsupported queue attributes')
            # Queue labels are guest data. Do not expose them in traces.
            return self.vm.obj(QUEUE, dict(label='guest', concurrent=bool(b), dispatch=True))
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
