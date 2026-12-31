"""A synchronous Metal commit with a bounded, guarded ARM64 worker group.

The submitter parks at the original SVC. Only the caller can enter rm_wait,
observe a backend error, publish the command or start its completion blocks.
No guest thread can issue a host service before the worker group joins.
"""
import ctypes as ct
import time

from image import require
from unicorn.arm64_const import UC_ARM64_REG_X0 as X0


def eligible(enc, cmd, state, cb):
    vm = enc.vm
    threads = getattr(getattr(vm, 'extension', None), 'threads', None)
    if not threads or not getattr(threads, 'metal_jobs', None) or not threads.ready:
        return False
    cpu = threads.current
    gate = getattr(vm, 'native_gate', None)
    pool = threads.parallel.shared.pool
    if (not pool or not pool.guarded or not threads.clock or threads.yielded or threads.block_profile
            or cpu.wait or cpu.finishing or cpu.jit_write or cpu.pending_return or cpu.suspensions
            or cpu.copy_stack or cpu.metal_stack or cpu.releasing or vm.callbacks.deallocators
            or not gate or gate.message_index is None or gate.state.args[0] != cmd
            or vm.objc._selector_names.get(gate.state.args[1]) != 'commit'
            or not isinstance(vm.metal_abi.lib.rm_wait, ct._CFuncPtr)
            or vm.metal_abi.lib.rm_wait.restype is not ct.c_bool
            or tuple(vm.metal_abi.lib.rm_wait.argtypes or ()) != (ct.c_void_p, ct.c_bool)
            or enc._presenting is not None or enc.readback_executor is not None
            or enc.readback_hash is not None or enc.compute_replay is not None
            or enc.transfer_log is not None or state['commandQueue'] not in enc.queues.queues
            or 'queueCallbacks' in state or state.get('indirect')
            or state.get('downloads') or state.get('textureDownloads')):
        return False
    if threads.slice_stop is None:
        return False
    group = threads.parallel.wait_group(threads, threads.slice_stop, enc.worker_waits)
    if not group:
        enc.worker_waits.skipped += 1
    elif vm.metal_abi.lib.rm_status(cb) in (4, 5):
        # Terminal status is only a scheduling hint. The original caller
        # still performs rm_wait once, including its error check and TLS.
        enc.worker_waits.skipped_done += 1
        return False
    return group


class WaitStats:
    def __init__(self):
        self.attempts = self.rounds = self.slices = self.blocks = self.guards = self.traps = 0
        self.skipped = self.skipped_short = self.skipped_cold = self.skipped_done = 0
        self.wait_ns = self.active_ns = self.large_ns = self.cpu_ns = self.transfer_ns = 0

    def report(self):
        return dict(attempts=self.attempts, skippedEmpty=self.skipped,
                    skippedColdPeers=self.skipped_cold, skippedTerminal=self.skipped_done, skippedShortPeers=self.skipped_short,
                    rounds=self.rounds,
                    slices=self.slices, blocks=self.blocks,
                    touchedExternal=self.guards, trappedServices=self.traps, waitNanoseconds=self.wait_ns,
                    overlapNanoseconds=self.active_ns, largeOverlapNanoseconds=self.large_ns,
                    workerCPUNanoseconds=self.cpu_ns, handoffNanoseconds=self.transfer_ns)


class Wait:
    def __init__(self, enc, cmd, state, cb, batch, started, committed, saved, grouped, events, group):
        from shared_pool import CommandWait
        self.enc = enc
        self.cmd, self.state, self.cb = cmd, state, cb
        self.batch, self.started, self.committed = batch, started, committed
        self.saved, self.grouped, self.events = saved, grouped, events
        vm = enc.vm
        s = vm.extension.threads
        self.thread, self.group = s.current, group
        self.stats = enc.worker_waits
        self.intervals = []
        self.guard = CommandWait(ct.cast(vm.metal_abi.lib.rm_wait, ct.c_void_p), cb,
                                 ct.cast(s.parallel.shared.pool.guarded, ct.c_void_p))
        require(s.submission is None, 'nested command wait')
        s.submission = self
        self.stats.attempts += 1
        s.reschedule()

    def checked(self, hz):
        g = self.guard
        self.enc.vm.metal.checked(g.success)
        self.wait_ns = (g.end - g.begin) * 10**9 // hz
        self.stats.wait_ns += self.wait_ns

    def sample(self, index, lane, hz):
        # Stop crediting a lane at its first external access. All subsequent
        # work on that lane necessarily follows the completion event.
        g = self.guard
        first = g.first_access[index]
        lo = max(g.begin, lane.begin)
        hi = min(g.end, lane.end, first or g.end)
        self.intervals.append((lo * 10**9 // hz, hi * 10**9 // hz))
        self.stats.guards += int(bool(first and first < g.end))

    def record(self, rows):
        stats = self.stats
        stats.rounds += 1
        stats.slices += len(rows)
        all_spans, large = [], []
        for (lo, hi), row in zip(self.intervals, rows, strict=True):
            stats.cpu_ns += row.cpu_ns
            stats.traps += row.imports.trapped
            stats.blocks += row.blocks
            if hi > lo and row.blocks and not row.yields:
                all_spans.append((lo, hi))
                if row.blocks >= 4096:
                    large.append((lo, hi))
        stats.active_ns += union(all_spans)
        stats.large_ns += union(large)

    def abandon(self):
        vm = self.enc.vm
        try:
            if not self.guard.called:
                vm.metal.checked(vm.metal_abi.lib.rm_wait(self.cb, False))
        finally:
            vm.metal.destroy(self.cb)

    def finish(self, s, stop):
        enc, samples = self.enc, []
        vm = enc.vm
        try:
            require(s.current is self.thread and not s.yielded, 'command wait changed owner')
            s.parallel.wait_peers(s, stop, self)
            if not self.guard.called:
                # Only possible before any guest code ran.
                self.guard.called = 1
                start = time.perf_counter_ns()
                vm.metal.checked(vm.metal_abi.lib.rm_wait(self.cb, False))
                self.wait_ns = time.perf_counter_ns() - start
            self.stats.transfer_ns += max(0, time.perf_counter_ns() - self.committed - self.wait_ns)
            enc._batch_times(self.cb, samples)
        finally:
            self.abandon()
        enc._retire_batch(self.batch, self.started, self.wait_ns, self.saved, self.grouped)
        result = enc._complete(self.cmd, self.state, samples, self.events, self.batch, 0)
        if result is not None:
            vm.uc.reg_write(X0, result)
        if vm.callbacks.deallocators:
            vm.callbacks.drain_deallocators()


def union(spans):
    end = total = 0
    for lo, hi in sorted(spans):
        total += max(0, hi - max(lo, end))
        end = max(end, hi)
    return total
