"""Opt-in parallel slices for CPU-bound Darwin pthreads.

Only the scheduler owns the canonical machine. While it is parked, workers
read a common snapshot through a serialized page reader. Each worker runs a
private ARM64 engine, never a guest service. Commit in FIFO order. Discard
any later slice whose read set intersects previously committed changes.
"""
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from itertools import islice
import threading
import time

import unicorn as u
from unicorn.arm64_const import (
    UC_ARM64_REG_X0 as X0, UC_ARM64_REG_LR as LR, UC_ARM64_REG_PC as PC,
    UC_ARM64_REG_SP as SP, UC_ARM64_REG_TPIDRRO_EL0 as TPIDRRO,
)

from image import require
from slice_clock import SliceClock


class Snapshot:
    """Immutable layout, no copy or commit through external Metal mappings."""

    def __init__(self, vm):
        self.uc = vm.uc
        self.layout = sorted(self.uc.mem_regions())
        self.bases = [start for start, _, _ in self.layout]
        self.page = self.uc.ctl_get_page_size()
        self.model = self.uc.ctl_get_cpu_model()
        self.lock = threading.Lock()
        self.shared = {}
        metal = getattr(vm, 'metal_abi', None)
        reserved = [] if metal is None else [(b['address'], b['size']) for b in metal.buffers.values()
                                              if b.get('address')]
        # The stack checker publishes bounds for just the selected thread.
        if getattr(vm, 'stack_bounds_address', None):
            reserved.append((vm.stack_bounds_address, 16))
        self.ends = []
        self.starts = []
        for start, size in sorted(reserved):
            self.starts.append(start)
            self.ends.append(max(self.ends[-1] if self.ends else 0, start + size))

    def fetch(self, address, access):
        index = bisect_right(self.bases, address) - 1
        if index < 0:
            return
        lo, hi, prot = self.layout[index]
        if address > hi or (prot & 6) == 6 or not (access & prot):
            return
        size = max(self.page, 4096)
        base = address & -size
        if base < lo or base + size - 1 > hi:
            size = self.page
            base = address & -size
        if base < lo or base + size - 1 > hi:
            return
        i = bisect_right(self.starts, base + size - 1)
        if i and self.ends[i - 1] > base:
            return
        with self.lock:
            data = self.shared.get(base)
            if data is None:
                data = bytes(self.uc.mem_read(base, size))
                self.shared[base] = data
        return base, data, prot


@dataclass
class Result:
    context: object
    pc: int
    reads: set
    changes: dict
    start: int
    end: int
    cpu_ns: int
    blocks: int


class Slice:
    access = {u.UC_MEM_FETCH_UNMAPPED: 4, u.UC_MEM_READ_UNMAPPED: 1, u.UC_MEM_WRITE_UNMAPPED: 2}

    def __init__(self, snapshot, gate, page_limit):
        self.snapshot = snapshot
        self.gate = gate
        self.page_limit = page_limit
        self.reads = set()
        self.writable = {}
        self.failed = False

    def fault(self, uc, kind, address, size, value, user):
        if len(self.reads) >= self.page_limit:
            self.failed = True
            return False
        page = self.snapshot.fetch(address, self.access[kind])
        if page is None or page[0] in self.reads:
            self.failed = True
            return False
        base, data, protection = page
        uc.mem_map(base, len(data), protection)
        uc.mem_write(base, data)
        self.reads.add(base)
        if protection & 2:
            self.writable[base] = data
        return True

    def interrupt(self, uc, kind, data):
        # Replay traps (including raw syscalls) on the canonical engine.
        self.failed = True
        uc.emu_stop()

    @staticmethod
    def boundary(uc, pc, size, data):
        # Stop before the first instruction of an import or helper.
        uc.emu_stop()

    def execute(self, ctx, pc, stop, micros):
        uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        uc.ctl_set_cpu_model(self.snapshot.model)
        require(uc.ctl_get_page_size() == self.snapshot.page, 'inconsistent guest page size')
        uc.context_restore(ctx)
        clock = SliceClock(uc)
        hooks = (uc.hook_add(u.UC_HOOK_MEM_UNMAPPED, self.fault),
                 uc.hook_add(u.UC_HOOK_INTR, self.interrupt),
                 uc.hook_add(u.UC_HOOK_CODE, self.boundary, begin=self.gate, end=self.gate + 65535))
        start = time.perf_counter_ns()
        cpu = time.thread_time_ns()
        try:
            clock.run(uc, pc, stop, micros)
        except u.UcError:
            return
        finally:
            cpu = time.thread_time_ns() - cpu
            end = time.perf_counter_ns()
            # Python callback wrappers hold a reference to their engine.
            # Drop these cycles now to free each private code cache promptly.
            for hook in hooks:
                uc.hook_del(hook)
        if self.failed:
            return
        changed = {}
        for base, old in self.writable.items():
            data = bytes(uc.mem_read(base, len(old)))
            if data != old:
                changed[base] = data
        return Result(uc.context_save(), uc.reg_read(PC), self.reads, changed,
                      start, end, cpu, clock.blocks)


class Parallel:
    def __init__(self, workers, *, page_limit=256):
        from runtime import GATE
        require(2 <= workers <= 8, 'parallel worker limit')
        self.gate = GATE
        self.workers = workers
        self.page_limit = page_limit
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix='congeal')
        self.rounds = self.conflicts = self.retries = self.committed = self.blocks = 0
        self.runnable = self.main_rounds = self.busy_peers = self.main_returns = 0
        self.max_overlap = self.overlap_ns = self.cpu_ns = self.wall_ns = self.pages = 0
        self.cooldown = 0

    def close(self):
        self.pool.shutdown(wait=True)

    def report(self):
        return dict(workers=self.workers, rounds=self.rounds, committedSlices=self.committed,
                    runnablePairs=self.runnable, mainRounds=self.main_rounds,
                    skippedPeer=self.busy_peers, mainReturns=self.main_returns,
                    conflictingSlices=self.conflicts, replayedSlices=self.retries,
                    committedBlockVisits=self.blocks, committedPages=self.pages,
                    maxConcurrentEngines=self.max_overlap,
                    overlapSeconds=round(self.overlap_ns / 1e9, 6),
                    committedCPUSeconds=round(self.cpu_ns / 1e9, 6),
                    wallSeconds=round(self.wall_ns / 1e9, 6))

    def _record(self, results):
        # Count overlap only for committed work. CPU time is reported separately
        # since an in-flight engine may be descheduled by the OS.
        events = []
        for result in results:
            self.cpu_ns += result.cpu_ns
            events.extend([(result.start, 1), (result.end, -1)])
        last = active = 0
        for timestamp, delta in sorted(events):
            if active >= 2:
                self.overlap_ns += timestamp - last
            active += delta
            self.max_overlap = max(self.max_overlap, active)
            last = timestamp

    def step(self, scheduler, pc, stop, micros):
        t = scheduler.current
        if not scheduler.ready:
            return False
        self.runnable += 1
        if (micros < 2000 or t.finishing or t.jit_write or scheduler.block_profile
                or (not scheduler.main.wait and scheduler._interactive())
                or getattr(scheduler.vm, 'pending_graphics', None) is not None
                or self.gate <= pc < self.gate + 65536):
            return False
        if self.cooldown:
            self.cooldown -= 1
            return False
        group = [(t, pc)]
        for nxt in islice(scheduler.ready, self.workers - 1):
            if (nxt is scheduler.main or nxt.wait or nxt.exited or nxt.jit_write or nxt.finishing
                    or nxt.resume_value is not None or nxt.resume_object or nxt.suspensions
                    or nxt.parallel_done or self.gate <= nxt.pc < self.gate + 65536):
                break
            group.append((nxt, nxt.pc))
        if len(group) < 2:
            self.busy_peers += 1
            return False
        self.main_rounds += int(t is scheduler.main)
        begin = time.perf_counter_ns()
        uc = scheduler.vm.uc
        jobs = []
        for thread, start in group:
            if scheduler.publish_tsd:
                scheduler.ensure_tsd(thread)
            ctx = uc.context_save() if thread is t or thread.context is None else thread.context
            if thread is not t and thread.context is None:
                ctx.reg_write(X0, thread.arg)
                for index, value in enumerate(getattr(thread, 'initial_args', ()), 1):
                    ctx.reg_write(X0+index, value)
                ctx.reg_write(SP, thread.stack + thread.size - 256)
                ctx.reg_write(LR, stop)
            if scheduler.publish_tsd:
                ctx.reg_write(TPIDRRO, thread.tsd)
            jobs.append((ctx, start))
        snap = Snapshot(scheduler.vm)
        futures = []
        try:
            for ctx, start in jobs:
                worker = Slice(snap, self.gate, self.page_limit)
                futures.append(self.pool.submit(worker.execute, ctx, start, stop, micros))
        finally:
            # Do not resume the parent while a worker can still read its memory.
            wait(futures)
        results = [f.result() for f in futures]
        self.rounds += 1
        dirty = set()
        accepted = []
        for (thread, _), result in zip(group, results):
            # Preserve FIFO order even on failure. Every later thread must
            # start afresh after an uncommitted preceding slice.
            if result is None or not dirty.isdisjoint(result.reads):
                self.conflicts += int(result is not None)
                break
            for base, data in result.changes.items():
                uc.mem_write(base, data)
            dirty.update(result.changes)
            if thread is t:
                uc.context_restore(result.context)
            else:
                thread.pc = result.pc
                thread.context = result.context
                thread.parallel_done = True
            self.blocks += result.blocks
            accepted.append(result)
            # Returning from the primary callback ends this scheduler run.
            # Its peers must not publish work past that event.
            if thread is scheduler.main and result.pc == stop:
                self.main_returns += 1
                break
        self.pages += len(dirty)
        self.retries += len(results) - len(accepted)
        self.committed += len(accepted)
        self._record(accepted)
        self.wall_ns += time.perf_counter_ns() - begin
        if len(accepted) < 2 or sum(r.blocks for r in accepted) < 4096:
            self.cooldown = 16
        return bool(accepted)
