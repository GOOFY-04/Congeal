"""Allow other guest threads to run during a synchronous Metal build.

Only immutable backend requests cross to a host worker. Publication,
NSError creation, ARC and the guest return all stay on the owning pthread.
"""
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import dataclass
from threading import Lock
import time

from image import require


def _build(meter, fn, args, last_error):
    # The backend error slot is thread-local. Copy it before leaving this
    # worker or submitting its next request. No guest memory on this path.
    cpu = time.thread_time_ns()
    start = meter.enter()
    try:
        handle = fn(*args)
        reason = None if handle else last_error()
        return handle, reason
    finally:
        meter.leave(start, cpu)


class BuildTime:
    """Bounded wall-clock union for concurrent builds, including failures."""
    def __init__(self):
        self.lock = Lock()
        self.active = self.since = self.overlap = self.total = self.cpu = 0

    def enter(self):
        with self.lock:
            now = time.perf_counter_ns()
            self.active += 1
            if self.active == 2:
                self.since = now
            return now

    def leave(self, start, cpu):
        with self.lock:
            now = time.perf_counter_ns()
            self.cpu += time.thread_time_ns() - cpu
            self.total += now - start
            if self.active == 2:
                self.overlap += now - self.since
            self.active -= 1


@dataclass
class Build:
    future: object
    refs: tuple
    finish: object
    visits: int


class MetalJobs:
    def __init__(self, threads):
        self.threads = threads
        self.jobs = {}
        self.started = self.completed = self.peak = self.with_peers = 0
        self.wait_ns = 0
        self.meter = BuildTime()

    def report(self):
        with self.meter.lock:
            return dict(submitted=self.started, completed=self.completed, peak=self.peak,
                        resumedAfterPeerWork=self.with_peers, backendNanoseconds=self.meter.total,
                        concurrentNanoseconds=self.meter.overlap, workerCPUNanoseconds=self.meter.cpu,
                        blockedNanoseconds=self.wait_ns)

    def submit(self, receiver, selectors, fn, args, refs, finish):
        s = self.threads
        vm, t, parallel = s.vm, s.current, s.parallel
        # Only a direct guest SVC can give up the current context. A nested
        # host send needs its result immediately, including block-based APIs.
        if (not parallel or not parallel.shared or not s.clock or not s.ready or t is s.main
                or t.jit_write or t.finishing or t.pending_return or t.metal_stack or t.wait
                or t.copy_stack or t.releasing or t.suspensions
                or vm.pending_graphics or vm.callbacks.deallocators or s.yielded
                or len(self.jobs) >= parallel.workers or not getattr(vm, 'native_gate', None)
                or vm.native_gate.message_index is None):
            return False
        registers = vm.native_gate.state.args
        if registers[0] != receiver or vm.objc._selector_names.get(registers[1]) not in selectors:
            return False
        require(t.ident not in self.jobs, 'nested Metal build')
        held = []
        try:
            for ptr in refs:
                if ptr:
                    held.append(vm.ref(ptr, 1))
            future = parallel.pool.submit(_build, self.meter, fn, args, vm.metal.last_error)
        except BaseException:
            for ptr in reversed(held):
                vm.ref(ptr, -1)
            raise
        self.jobs[t.ident] = Build(future, tuple(held), finish, s.block_visits)
        self.started += 1
        self.peak = max(self.peak, len(self.jobs))
        s.pause('metal_build')
        return True

    def ready(self, thread):
        return self.jobs[thread.ident].future.done()

    def waiting(self):
        return any(self.threads.threads[i].wait == ('metal_build',) for i in self.jobs)

    def wait(self, timeout):
        start = time.perf_counter_ns()
        wait([job.future for i, job in self.jobs.items() if self.threads.threads[i].wait == ('metal_build',)],
             timeout=max(0., timeout), return_when=FIRST_COMPLETED)
        self.wait_ns += time.perf_counter_ns() - start

    def resume(self, thread):
        s = self.threads
        job = self.jobs.pop(thread.ident)
        require(thread is s.current and job.future.done(), 'Metal build resumed on wrong thread')
        try:
            handle, reason = job.future.result()
            self.with_peers += s.block_visits > job.visits
            result = job.finish(handle, reason)
            self.completed += 1
            return result
        finally:
            for ptr in reversed(job.refs):
                s.vm.ref(ptr, -1)

    def close(self):
        # The process can stop at a frame limit with an unobserved result.
        # Do not publish it, run a callback or write an abandoned error slot.
        jobs, self.jobs = self.jobs, {}
        vm = self.threads.vm
        for job in jobs.values():
            try:
                handle = job.future.result()[0]
            except Exception:
                continue
            if handle:
                vm.metal.destroy(handle)
        # The VM's final sweep owns all objects including the pinned inputs.
