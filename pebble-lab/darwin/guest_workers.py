"""Cooperative services with independent stacks for translated guest callbacks."""
from collections import deque
from dataclasses import dataclass

from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR


@dataclass
class Job:
    argument: int
    outputs: tuple = ()
    function: int = 0
    borrowed: bool = False
    queue: int = 0
    group: int = 0
    waiter: int = 0
    barrier: bool = False


class GuestWorkers:
    MAX_PENDING = 256
    MAX_WORKERS = 4

    @staticmethod
    def names(service):
        return {'lab_' + service + '_' + action for action in ('start', 'dispose', 'finish')}

    def __init__(self, system, stubs, service):
        self.vm = system.vm
        self.threads = system.threads
        self.prefix = 'lab_' + service + '_'
        self.start = stubs['_' + self.prefix + 'start']
        self.dispose = stubs['_' + self.prefix + 'dispose']
        self.finish = stubs['_' + self.prefix + 'finish']
        self.idle = []
        self.work = deque()
        self.running = {}
        self.pending = self.completed = self.workers = 0

    def enqueue(self, job):
        self.work.append(job)
        # A first worker can appear in a slice with no active quantum.
        # Let the caller yield so a spin loop cannot starve the new worker.
        return self._kick()

    def _kick(self):
        if self.idle:
            thread = self.idle.pop()
            thread.pc, thread.context, thread.exited = self.start, None, False
            thread.pending_return = 0
            self.threads.ready.append(thread)
        elif self.workers < self.MAX_WORKERS:
            thread = self.threads.start(self.start, 0, service_queue=self)
            if thread is None:
                require(self.workers, 'no guest slot for a callback')
                return False
            self.workers += 1
        else:
            return False
        self.running[thread.ident] = (self.work.popleft(), 'start', 0, 0)
        return True

    def finished(self, job):
        for obj in job.outputs:
            self.vm.ref(obj, -1)

    def another_iteration(self, job):
        return False

    def call(self, name):
        vm, thread = self.vm, self.threads.current
        require(thread.service_queue is self and thread.ident in self.running, 'callback outside a worker')
        job, stage, lr, pool = self.running[thread.ident]
        require(name == self.prefix + stage, 'unexpected callback phase')
        if stage == 'start':
            lr = vm.uc.reg_read(LR)
            pool = vm.service('objc_autoreleasePoolPush', 0, 0, 0, 0)
            self.running[thread.ident] = (job, 'dispose', lr, pool)
            vm.uc.reg_write(LR, self.dispose)
            target = job.function or vm.abi.get(job.argument + 16)
            return vm.branch(target, job.argument, *job.outputs)
        if stage == 'dispose':
            if self.another_iteration(job):
                vm.uc.reg_write(LR, self.dispose)
                target = job.function or vm.abi.get(job.argument + 16)
                return vm.branch(target, job.argument, *job.outputs)
            self.running[thread.ident] = (job, 'finish', lr, pool)
            vm.uc.reg_write(LR, self.finish)
            if job.function or job.borrowed:
                return 0
            return vm.callbacks._release(job.argument)
        vm.service('objc_autoreleasePoolPop', pool, 0, 0, 0)
        vm.uc.reg_write(LR, lr)
        del self.running[thread.ident]
        self.pending -= 1
        self.completed += 1
        self.finished(job)
        return 0

    def reap(self, thread):
        require(thread.ident not in self.running and not thread.pools and not thread.copy_stack
                and not thread.metal_stack and not thread.releasing and not thread.once_stack,
                'unfinished guest callback')
        self.idle.append(thread)
        if self.work:
            self._kick()
