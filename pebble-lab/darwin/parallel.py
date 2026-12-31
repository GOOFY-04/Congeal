"""Opt-in parallel slices for CPU-bound Darwin pthreads.

Only the scheduler owns the canonical machine. Ordinary shared groups park
it, while service windows let a parallel-capable caller execute alongside
private compute-only CPUs under a map barrier. Isolated slices use a
serialized page reader and commit in FIFO order, discarding conflicting
reads. Shared slices see live RAM and published lock owner words. Once a
shared round starts it must never be replayed.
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

from guest_regions import intersecting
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
    imports: object = None


class Slice:
    access = {u.UC_MEM_FETCH_UNMAPPED: 4, u.UC_MEM_READ_UNMAPPED: 1, u.UC_MEM_WRITE_UNMAPPED: 2}

    def __init__(self, snapshot, gate, page_limit, imports=None):
        self.imports = imports
        self.snapshot = snapshot
        self.gate = gate
        self.page_limit = page_limit
        self.reads = set()
        self.mapped = []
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
        self.map_page(uc, page)
        return True

    def map_word(self, uc, address):
        if len(self.reads) >= self.page_limit or address & 7:
            return False
        page = self.snapshot.fetch(address, 1)
        if page is None or page[0] in self.reads or page[2] != 3:
            return False
        self.map_page(uc, page)
        return True

    def map_page(self, uc, page):
        base, data, protection = page
        uc.mem_map(base, len(data), protection)
        self.mapped.append((base, len(data)))
        uc.mem_write(base, data)
        self.reads.add(base)
        if protection & 2:
            self.writable[base] = data

    def interrupt(self, uc, kind, data):
        # Replay traps (including raw syscalls) on the canonical engine.
        self.failed = True
        uc.emu_stop()

    @staticmethod
    def boundary(uc, pc, size, data):
        # Stop before the first instruction of an import or helper.
        uc.emu_stop()

    def execute(self, local, ctx, pc, stop, micros, resume=None):
        # Reuse CPU / timer setup on this worker thread only. The register
        # image comes from this slice. Never cache guest mappings between
        # snapshots, including read-only or previously executable pages.
        engine = getattr(local, 'engine', None)
        spec = self.imports.spec if self.imports is not None else None
        if engine is None or engine[2] is not spec:
            uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
            uc.ctl_set_cpu_model(self.snapshot.model)
            require(uc.ctl_get_page_size() == self.snapshot.page, 'inconsistent guest page size')
            clock = SliceClock(uc)
            hook = None
            if spec is not None:
                from parallel_imports import WorkerHook
                hook = WorkerHook(uc, spec)
            local.engine = uc, clock, spec, hook
        else:
            uc, clock, _, hook = engine
        before = clock.blocks
        uc.context_restore(ctx)
        if resume is not None:
            # Keep the scheduler's copy of a pending return until commit.
            uc.reg_write(X0, resume)
        hooks = [uc.hook_add(u.UC_HOOK_MEM_UNMAPPED, self.fault)]
        if self.imports is not None:
            self.imports.attach(hook, local, self)
        else:
            # The lower 32 KiB hold host service traps. The upper part
            # contains ARM64 memory helpers, which operate on this snapshot.
            # Their slow paths branch back to the lower half. Stack bounds
            # remain excluded and traps outside the service table abort.
            hooks.append(uc.hook_add(u.UC_HOOK_INTR, self.interrupt))
            hooks.append(uc.hook_add(u.UC_HOOK_CODE, self.boundary,
                                     begin=self.gate, end=self.gate + 32767))
        try:
            result = self.run(uc, clock, pc, stop, micros, before)
            if result is None:
                # Discard an interrupted engine rather than assuming that
                # the fault left all non-architectural state reusable.
                local.engine = None
            return result
        finally:
            if self.imports is not None:
                self.imports.detach(hook)
            for hook in hooks:
                uc.hook_del(hook)
            for base, length in self.mapped:
                uc.mem_unmap(base, length)

    def run(self, uc, clock, pc, stop, micros, before):
        start = time.perf_counter_ns()
        cpu = time.thread_time_ns()
        try:
            clock.run(uc, pc, stop, micros, hints=True)
        except u.UcError:
            return
        finally:
            cpu = time.thread_time_ns() - cpu
            end = time.perf_counter_ns()
        if self.failed or (self.imports is not None and self.imports.failed):
            return
        changed = {}
        for base, old in self.writable.items():
            data = bytes(uc.mem_read(base, len(old)))
            if data != old:
                changed[base] = data
        return Result(uc.context_save(), uc.reg_read(PC), self.reads, changed,
                      start, end, cpu, clock.blocks - before, self.imports)


# Parent-only wait calls. A trap here remains pending until the ordinary
# scheduler turn. Never infer a timeout, a wake or a lock release from it.
_WAIT_IMPORTS = frozenset(('_pthread_cond_wait', '_pthread_cond_timedwait',
                           '_pthread_cond_timedwait_relative_np', '_semaphore_wait',
                           '_semaphore_timedwait', '_usleep', '_nanosleep'))
# A failed native unlock can require the parked scheduler to deliver a
# handoff. These are prediction hints only, never parent-only wait calls.
_UNLOCK_IMPORTS = frozenset(('_pthread_mutex_unlock', '_pthread_rwlock_unlock',
                             '_os_unfair_lock_unlock'))


class Parallel:
    def __init__(self, workers, *, page_limit=256, shared=False, native=True):
        from runtime import GATE
        require(2 <= workers <= 8, 'parallel worker limit')
        self.gate = GATE
        self.shared = None
        if shared:
            from shared_workers import SharedWorkers
            self.shared = SharedWorkers(workers, native=native)
        self.workers = workers
        self.page_limit = page_limit
        self.local = threading.local()
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix='congeal')
        self.rounds = self.conflicts = self.retries = self.committed = self.blocks = 0
        self.runnable = self.main_rounds = self.busy_peers = self.main_returns = 0
        self.max_overlap = self.overlap_ns = self.cpu_ns = self.wall_ns = self.pages = 0
        self.cooldown = self.tiny_groups = self.avoided_groups = 0
        self.bypasses = self.spin_skips = self.busy_rounds = self.busy_ns = 0
        self.service_turns = self.partial_spins = 0
        self.wake_turns = self.wake_peers = self.wake_compute = 0
        self.joined_turns = self.joined_waits = 0
        self.compute_stops = self.compute_slices = self.compute_long = self.compute_blocks = 0
        self.unpaired_compute = self.compute_services = self.spin_extensions = 0
        self.early_stops = self.long_partners = self.long_matches = 0
        self.pair_stops = self.pair_slices = self.pair_long = self.pair_blocks = 0
        self.spin_compute_stops = self.spin_compute_slices = self.spin_compute_long = self.spin_compute_blocks = 0
        self.width_ns = [0] * 9
        self.large_width_ns = [0] * 9
        self.short_starts = {}
        self.short_skips = 0
        self.wait_samples = {}
        self.wait_backoffs = self.unlock_backoffs = self.long_selections = 0
        self.gate_returns = self.gate_calls = self.gate_stops = 0
        self.imports = None
        self.import_calls = 0
        self.window_rounds = self.window_slices = self.window_blocks = self.window_long = 0
        self.window_ns = self.window_long_ns = self.window_full_ns = self.window_traps = 0
        self.window_map_stops = self.window_service_stops = 0
        self.skips = {name: 0 for name in (
            'shortBudget', 'state', 'foreground', 'gate', 'cooldown', 'peerMain', 'peerGate',
            'peerResume', 'peerBusy')}

    def close(self):
        if self.shared:
            self.shared.close()
        self.pool.shutdown(wait=True)

    def report(self):
        return dict(**(self.shared.report() if self.shared else {}),
                    skipped=dict(self.skips), gateReturns=self.gate_returns, gateCalls=self.gate_calls,
                    gateStops=self.gate_stops, workers=self.workers, rounds=self.rounds, committedSlices=self.committed,
                    runnablePairs=self.runnable, mainRounds=self.main_rounds,
                    skippedPeer=self.busy_peers, mainReturns=self.main_returns,
                    conflictingSlices=self.conflicts, replayedSlices=self.retries,
                    committedScalarImports=self.import_calls,
                    serviceWindows=self.window_rounds, serviceWindowSlices=self.window_slices,
                    serviceWindowBlocks=self.window_blocks, serviceWindowLongSlices=self.window_long,
                    serviceWindowTraps=self.window_traps, serviceWindowMapStops=self.window_map_stops,
                    serviceWindowHostStops=self.window_service_stops,
                    serviceWindowOverlapNs=self.window_ns, serviceWindowLongOverlapNs=self.window_long_ns,
                    serviceWindowFullOverlapNs=self.window_full_ns,
                    committedNilImports=self.imports.nil_calls if self.imports else 0,
                    committedPoolImports=self.imports.pool_calls if self.imports else 0,
                    committedEmptyPools=self.imports.empty_pools if self.imports else 0,
                    committedHeapQueries=self.imports.heap_calls if self.imports else 0,
                    commandDescriptors=self.imports.descriptors if self.imports else 0,
                    commandDescriptorSends=self.imports.descriptor_calls if self.imports else 0,
                    committedResourceSends=self.imports.resource_calls if self.imports else 0,
                    committedTextureLinks=self.imports.texture_links if self.imports else 0,
                    committedTextureQueries=self.imports.texture_queries if self.imports else 0,
                    committedRenderSends=self.imports.render_sends if self.imports else 0,
                    committedPassSends=self.imports.pass_sends if self.imports else 0,
                    committedHeapPlacements=self.imports.placement_calls if self.imports else 0,
                    committedStorageQueries=self.imports.storage_queries if self.imports else 0,
                    committedBulkCalls=self.imports.bulk_calls if self.imports else 0,
                    committedEmptyNotifies=(self.imports.notify_calls - self.imports.queued_notifications
                                            if self.imports else 0),
                    committedQueuedNotifies=self.imports.queued_notifications if self.imports else 0,
                    committedBlockDisposals=self.imports.dispose_calls if self.imports else 0,
                    committedPatternCalls=self.imports.pattern_calls if self.imports else 0,
                    committedClockCalls=self.imports.clock_calls if self.imports else 0,
                    committedTimevalCalls=self.imports.wall_calls if self.imports else 0,
                    committedUnfairLockCalls=self.imports.unfair_calls if self.imports else 0,
                    committedMutexCalls=self.imports.lock_calls if self.imports else 0,
                    committedRWLockCalls=self.imports.rw_calls if self.imports else 0,
                    committedReaderJoins=self.imports.joined_readers if self.imports else 0,
                    committedBlockVisits=self.blocks, committedPages=self.pages,
                    maxConcurrentEngines=self.max_overlap,
                    overlapSeconds=round(self.overlap_ns / 1e9, 6),
                    engineWidthNanoseconds=self.width_ns[1:self.workers+1],
                    largeEngineWidthNanoseconds=self.large_width_ns[1:self.workers+1],
                    shortGroupSkips=self.avoided_groups, skippedSpinSlices=self.spin_skips,
                    selectedPastHead=self.bypasses, skippedShortStarts=self.short_skips,
                    repeatedWaitBackoffs=self.wait_backoffs, repeatedUnlockBackoffs=self.unlock_backoffs,
                    preferredLongPeers=self.long_selections,
                    wakeProbeTurns=self.wake_turns, wakeProbePeers=self.wake_peers,
                    wakeProbeStops=self.wake_compute,
                    shortServiceTurns=self.service_turns, skippedPartialSpins=self.partial_spins,
                    joinedServiceTurns=self.joined_turns, joinedWaitTurns=self.joined_waits,
                    unpairedCompute=self.unpaired_compute, computeServices=self.compute_services,
                    extendedSpinTurns=self.spin_extensions, earlyComputeStops=self.early_stops,
                    spinComputeStops=self.spin_compute_stops, spinComputeSlices=self.spin_compute_slices,
                    spinComputeLongSlices=self.spin_compute_long, spinComputeBlocks=self.spin_compute_blocks,
                    predictedPartners=self.long_partners, confirmedPartners=self.long_matches,
                    pairedProbeStops=self.pair_stops, pairedProbeSlices=self.pair_slices,
                    pairedProbeLongSlices=self.pair_long, pairedProbeBlocks=self.pair_blocks,
                    computeStops=self.compute_stops, computeSlices=self.compute_slices,
                    computeLongSlices=self.compute_long, computeBlocks=self.compute_blocks,
                    largeOverlapRounds=self.busy_rounds,
                    largeOverlapSeconds=round(self.busy_ns / 1e9, 6),
                    committedCPUSeconds=round(self.cpu_ns / 1e9, 6),
                    wallSeconds=round(self.wall_ns / 1e9, 6))

    def _record(self, results):
        # Count overlap only for committed work. CPU time is reported separately
        # since an in-flight engine may be descheduled by the OS.
        events = []
        large = []
        for result in results:
            self.cpu_ns += result.cpu_ns
            pair = [(result.start, 1), (result.end, -1)]
            events.extend(pair)
            if result.blocks >= 4096 and not getattr(result, 'yields', 0):
                large.extend(pair)
        # Ignore short returns and hint exits. Time in two long slices is
        # still an interval measurement, not a count of busy host cores.
        elapsed, peak = self._overlap(events, self.width_ns)
        self.overlap_ns += elapsed
        self.max_overlap = max(self.max_overlap, peak)
        if large:
            elapsed, _ = self._overlap(large, self.large_width_ns)
            self.busy_ns += elapsed
            self.busy_rounds += int(elapsed > 0)

    @staticmethod
    def _overlap(events, widths):
        last = active = elapsed = peak = 0
        for timestamp, delta in sorted(events):
            # Attribute each interval once, including when multiple engines
            # are live. Endpoints that touch contribute no overlap.
            if active > 0:
                widths[active] += timestamp - last
            if active >= 2:
                elapsed += timestamp - last
            active += delta
            peak = max(peak, active)
            last = timestamp
        return elapsed, peak

    def _start(self, scheduler, thread, pc, stop):
        if not self.gate <= pc < self.gate + 65536:
            return pc
        if pc == stop:
            self.gate_stops += 1
            return
        if self.gate + 0x9000 <= pc < self.gate + 0xb000:
            return pc
        vm = scheduler.vm
        # A timed stop may also land just before an allowlisted SVC. Only
        # resume one whose original code and private gate can be used. A
        # predicate miss at this PC must fall through to the serial engine.
        if pc in vm.imports and not thread.pending_return and thread.parallel_service != pc:
            spec = self._imports(vm)
            index = (pc - self.gate) // 8
            if spec and index in spec.entries and (self.shared or index not in spec.shared_only):
                return pc
        if pc - 4 in vm.imports and vm.timed_slices:
            # A timed import is an SVC followed by RET. The SVC has already
            # completed on the main engine. Execute from its return address
            # without repeating that call or speculating across a fresh one.
            context = vm.uc if thread is scheduler.current else thread.context
            if context is not None and vm.uc.mem_read(pc-4, 8) == bytes.fromhex('211000d4c0035fd6'):
                target = context.reg_read(LR)
                if not self.gate <= target < self.gate + 65536 and target != stop and target & 3 == 0:
                    self.gate_returns += 1
                    return target
        self.gate_calls += 1

    def _imports(self, vm):
        gate = getattr(vm, 'native_gate', None)
        if (not gate or not gate.inline or not vm.timed_slices or
                getattr(vm.extension, 'fork_state', None) is not None or
                getattr(vm.callbacks, 'deallocators', None)):
            return None
        if self.imports is None:
            from parallel_imports import ScalarImports
            self.imports = ScalarImports(gate)
        spec = self.imports
        # Only use an unmodified, contiguous RX stub table. The guest must
        # not be able to change any service instruction within this round.
        if not any(start <= spec.base and end >= spec.base+len(spec.code)-1 and prot == 5
                   for start, end, prot in intersecting(vm.uc, spec.base, spec.base+len(spec.code))):
            return None
        return spec if vm.uc.mem_read(spec.base, len(spec.code)) == spec.code else None

    def _short_start(self, pc):
        # A long serial slice can end immediately before an unavoidable
        # service. Do not keep mistaking that same continuation for CPU work.
        # Re-sample it after a bounded number of opportunities. A stale
        # prediction can only route a runnable thread to its normal turn.
        if (until := self.short_starts.get(pc, 0)) <= self.runnable:
            return False
        self.short_skips += 1
        return True

    def _sample_start(self, pc, result, imports=None):
        if result.blocks >= 512:
            self.short_starts.pop(pc, None)
            self.wait_samples.pop(pc, None)
        elif result.imports.trapped and not result.fault:
            if pc not in self.short_starts and len(self.short_starts) >= 256:
                self.short_starts.clear()
                self.wait_samples.clear()
            delay = 128
            # Resample a repeated wait less often. Apply a shorter cap to
            # *immediate* unlock misses as contention can disappear. Never
            # extend the delay on an import slot shared by unrelated callers.
            name = imports.get(result.pc) if imports else None
            unlock = result.blocks < 64 and name in _UNLOCK_IMPORTS
            if (unlock or name in _WAIT_IMPORTS) and not self.gate <= pc < self.gate + 65536:
                prev, span = self.wait_samples.get(pc, (None, 0))
                if prev == result.pc:
                    delay = min(1024 if unlock else 2048, 2 * span)
                    self.unlock_backoffs += unlock
                    self.wait_backoffs += not unlock
                self.wait_samples[pc] = (result.pc, delay)
            else:
                self.wait_samples.pop(pc, None)
            self.short_starts[pc] = self.runnable + delay

    def probe_compute(self, scheduler, thread, micros):
        """Let a long parent continuation meet other CPU-bound Metal workers."""
        if (not self.shared.mappings or not scheduler.ready or micros < 2000
                or thread.compute_ready or thread.jit_write
                or thread.finishing or thread.pending_return or thread.suspensions
                or thread.metal_stack or thread.releasing or thread.copy_stack
                or scheduler.block_profile or scheduler.vm.pending_graphics is not None
                or not scheduler.main.wait and scheduler._interactive()):
            return False
        # A queued continuation may still need its next service. Give it
        # its FIFO turn before pairing. No peer is moved or run twice.
        target = 0
        for peer in islice(scheduler.ready, 8):
            if (peer.parallel_done or peer.wait or peer.exited
                    or peer.finishing or peer.jit_write or peer.suspensions or peer.resume_object
                    or peer.resume_build or peer.pending_return):
                continue
            if peer.compute_ready:
                # One complete quiet interval suffices for the second
                # member. A spinner still has its independent hint quota.
                return 1
            # Several idle threads may receive work in one burst. A previous
            # YIELD exit does not describe the code after the queue wakes.
            # Observe the parent only. No spinner runs early on a worker.
            if (peer.parallel_blocks >= 8192 or (peer.probe_after_wait and not peer.parallel_spin) or
                    (thread.spin_streak >= 2 and peer.spin_streak >= 2 and scheduler.clock.hints)):
                target = 2
        return target

    def spin_budget(self, scheduler, t, micros):
        # A hint never substitutes for an instruction. Keep the normal
        # deadline and a finite quota, even if all peers are spinning.
        if (t.spin_streak < 2 or micros < 2000 or not self.shared.mappings
                or not scheduler.ready or t.pending_return or t.finishing or t.jit_write
                or scheduler.block_profile or not scheduler.main.wait and scheduler._interactive()):
            return 32
        self.spin_extensions += 1
        return 32 << min(4, t.spin_streak - 1)

    def _can_service(self, scheduler, pc, micros):
        t = scheduler.current
        return (self.shared and t.parallel_service and t.parallel_service == pc
                and micros >= 2000 and not (t.pending_return or t.finishing or t.jit_write
                or scheduler.block_profile or not scheduler.main.wait and scheduler._interactive()
                or scheduler.vm.pending_graphics is not None))

    def continue_compute(self, scheduler, pc, micros):
        if (not self._can_service(scheduler, pc, micros) or not self.shared.mappings
                or scheduler.vm.imports.get(pc) in _WAIT_IMPORTS):
            return False
        self.compute_services += 1
        return True

    def service_turn(self, scheduler, pc, micros, *, joined=False):
        """Finish an unexecuted SVC on its owning guest's parent context."""
        t = scheduler.current
        if not self._can_service(scheduler, pc, micros):
            return False
        # A stopped peer is now at the front of the ordinary FIFO. Enter
        # the wait through the canonical SVC before requeuing it. Its wait
        # may fail, release a mutex or make another guest runnable.
        if joined and scheduler.vm.imports.get(pc) in _WAIT_IMPORTS:
            self.joined_waits += 1
            return True
        if t.parallel_blocks < 4096 or self.cooldown:
            return False
        # Both services still run on their owning contexts. Re-enter only
        # through normal scheduling, including any wait or guest callback.
        for other in islice(scheduler.ready, 8):
            if (other.parallel_blocks >= 4096 and not other.parallel_spin
                    and not (other.exited or other.wait or other.finishing or other.jit_write
                             or other.suspensions or other.resume_object or other.resume_build or other.pending_return)
                    and (not other.parallel_done or other.parallel_service)):
                self.service_turns += 1
                self.joined_turns += int(joined)
                return True
        return False

    def _contexts(self, scheduler, group, stop):
        t = scheduler.current
        uc = scheduler.vm.uc
        jobs = []
        for thread, start in group:
            if scheduler.publish_tsd:
                scheduler.ensure_tsd(thread)
            ctx = thread.context
            if ctx is None:
                ctx = uc.context_save()
            elif thread is t:
                uc.context_update(ctx)
            if thread is not t and thread.context is None:
                ctx.reg_write(X0, thread.arg)
                for index, value in enumerate(getattr(thread, 'initial_args', ()), 1):
                    ctx.reg_write(X0+index, value)
                ctx.reg_write(SP, thread.stack + thread.size - 256)
                ctx.reg_write(LR, stop)
            if scheduler.publish_tsd:
                ctx.reg_write(TPIDRRO, thread.tsd)
            jobs.append((ctx, start, thread.resume_value if thread is not t else None))
        return jobs

    def _publish_shared(self, scheduler, group, rows, stop):
        t, uc = scheduler.current, scheduler.vm.uc
        for (thread, start), result in zip(group, rows, strict=True):
            if self.shared.mappings:
                self._sample_start(start, result, scheduler.vm.imports)
            thread.compute_service = bool(thread.compute_ready and result.imports.trapped)
            if thread.compute_ready:
                thread.compute_ready = False
                self.compute_slices += 1
                self.compute_long += result.blocks >= 4096 and not result.yields
                self.compute_blocks += result.blocks
                if thread.pair_probe:
                    thread.pair_probe = False
                    self.pair_slices += 1
                    self.pair_long += result.blocks >= 4096 and not result.yields
                    self.pair_blocks += result.blocks
                if thread.spin_compute:
                    thread.spin_compute = False
                    self.spin_compute_slices += 1
                    self.spin_compute_long += result.blocks >= 4096 and not result.yields
                    self.spin_compute_blocks += result.blocks
            if thread is t:
                uc.context_restore(result.context)
            else:
                thread.pc = result.pc
                thread.context = result.context
                thread.resume_value = None
                thread.parallel_done = True
            # A predicate miss may return to the same allowlisted
            # import while another lane keeps the group busy. Run it
            # once on the parent before selecting this thread again.
            thread.parallel_blocks = result.blocks
            thread.probe_after_wait = bool(result.yields)
            thread.parallel_spin = bool(result.yields and result.blocks < 256)
            thread.spin_streak = min(6, thread.spin_streak + 1) if thread.parallel_spin else 0
            if result.imports.trapped:
                thread.parallel_service = result.pc
            self.import_calls += result.imports.publish(scheduler.vm)
            self.blocks += result.blocks
            if thread is scheduler.main and result.pc == stop:
                self.main_returns += 1

    def wait_group(self, scheduler, stop, stats=None):
        # Preflight a bounded queue prefix while still in the commit SVC.
        # No worker can start, or mutate its context, until the SVC returns.
        if getattr(getattr(scheduler.vm, 'native_gate', None), 'window', None) is not None:
            # These FIFO entries have yet to publish their exact stopped PCs.
            return []
        group = []
        warm = None
        for thread in islice(scheduler.ready, 8):
            if (thread is scheduler.current or thread.exited or thread.jit_write or thread.wait
                    or thread.finishing or thread.suspensions or thread.parallel_done
                    or thread.resume_object or thread.resume_build or thread.parallel_spin
                    or thread.parallel_service or thread.pending_return):
                continue
            # A bounded wait can end before a service-heavy continuation
            # repays the cost of publishing a private CPU. Keep a first
            # sample for new threads. The normal FIFO refreshes the estimate.
            if not thread.compute_ready and 0 <= thread.parallel_blocks < 4096:
                if stats is not None:
                    stats.skipped_short += 1
                continue
            pc = self._start(scheduler, thread, thread.pc, stop)
            if pc is None or pc == stop or self._short_start(pc):
                continue
            if self.shared.mappings and not thread.compute_ready and thread.parallel_blocks >= 0:
                # A recent CPU burst can end at a resource import or spin.
                # Don't pay for a view refresh on this prediction alone.
                # Unseen work and threads stopped *in* compute remain eligible.
                if warm is None:
                    warm = self.shared.warm_lanes(scheduler.vm)
                if len(group) >= warm:
                    if stats is not None:
                        stats.skipped_cold += 1
                    continue
            group.append((thread, pc))
            if len(group) == self.workers - 1:
                break
        return group

    def wait_peers(self, scheduler, stop, submission):
        # Only a parked engine can enter the native group. Validate the
        # import code and every mapping after draining the parent's gate.
        group = submission.group
        spec = self._imports(scheduler.vm)
        if not spec or not group:
            return
        jobs = self._contexts(scheduler, group, stop)
        rows = self.shared.run(scheduler, spec, group, jobs, stop, 2200, submission=submission)
        if rows is not None:
            self._publish_shared(scheduler, group, rows, stop)
            submission.record(rows)

    def can_pair_service(self, scheduler, pc):
        # Don't consume quiet work on a wake path, or replace a full
        # shared group with a shorter compute-only round. In particular
        # avoid paying for map reconciliation for a speculative pairing.
        vm, t = scheduler.vm, scheduler.current
        if (not getattr(vm, 'parallel_caller', False) or not scheduler.ready
                or t.parallel_spin or t.probe_after_wait or scheduler.reslice
                or vm.imports.get(pc) != '_objc_msgSend'
                or not self.shared.warm_lanes(vm)):
            return False
        if sum(x.compute_ready and not x.parallel_done for x in islice(scheduler.ready, 8)) != 1:
            return False
        receiver, selector = vm.uc.reg_read_batch((X0, X0+1))
        return vm.native_gate.can_overlap_send(receiver, selector)

    def run_with_peers(self, scheduler, pc, stop, micros):
        """Lend an otherwise serial parent turn to ready compute threads.

        Normal shared groups have first choice. On a service-heavy turn the
        caller keeps its own context and all host state. The side CPUs can
        only run instructions and self-contained imports. They give up
        their normal FIFO turn, just as for a parked-parent group.
        """
        t, vm = scheduler.current, scheduler.vm
        if (not self.shared.pool or not self.shared.mappings or not scheduler.ready
                or not getattr(vm, 'parallel_caller', False) or micros < 2000 or pc == stop
                or scheduler.block_profile or vm.pending_graphics is not None
                or t.jit_write or t.finishing or t.pending_return or t.parallel_spin
                or t.suspensions or t.releasing or t.copy_stack or t.metal_stack
                or not scheduler.main.wait and scheduler._interactive()):
            return False
        # A stopped wait or an immediate unlock is unlikely to repay a
        # publication. Never race the host with the state of an in-flight
        # callback or let an execution window straddle a pending submission.
        name = vm.imports.get(pc)
        if name and name != '_objc_msgSend':
            return False
        group = []
        for peer in islice(scheduler.ready, 8):
            if (peer is t or not peer.compute_ready or peer.parallel_done
                    or peer.wait or peer.exited or peer.finishing or peer.jit_write or peer.suspensions
                    or peer.resume_object or peer.resume_build or peer.pending_return
                    or peer.parallel_service or peer.parallel_spin or peer.releasing or peer.copy_stack
                    or peer.metal_stack or peer.context is None):
                continue
            start = self._start(scheduler, peer, peer.pc, stop)
            if start is None or start == stop or self._short_start(start):
                continue
            group.append((peer, start))
            if len(group) == self.workers - 1:
                break
        if not group or not (spec := self._imports(vm)):
            return False
        from shared_pool import ServiceWindow
        jobs = self._contexts(scheduler, group, stop)
        caller = ServiceWindow(scheduler, pc, stop, micros)
        rows = self.shared.run(scheduler, spec, group, jobs, stop, min(micros, 5000), caller=caller)
        if rows is None:
            return False
        self._publish_shared(scheduler, group, rows, stop)
        self.window_rounds += 1
        self.window_slices += len(rows)
        self.window_map_stops += caller.barrier == 1
        self.window_service_stops += caller.barrier == 2
        # Measure only the intersection with the live caller. Never count
        # a tail while it waits in join_lanes or post-service bookkeeping.
        events, long = [], []
        for row in rows:
            self.window_blocks += row.blocks
            self.window_traps += row.imports.trapped
            a, b = max(row.start, caller.start_ns), min(row.end, caller.end_ns)
            if a >= b:
                continue
            events.extend(((a, 1), (b, -1)))
            if row.blocks >= 4096 and not row.yields:
                self.window_long += 1
                long.extend(((a, 1), (b, -1)))
        widths = [0] * self.workers
        self._overlap(events, widths)
        self.window_ns += sum(widths)
        if long:
            widths = [0] * self.workers
            self._overlap(long, widths)
            self.window_long_ns += sum(widths)
            self.window_full_ns += widths[-1]
        return True

    def step(self, scheduler, pc, stop, micros):
        t = scheduler.current
        if not scheduler.ready:
            return False
        self.runnable += 1
        if micros < 2000:
            self.skips['shortBudget'] += 1
            return False
        if (t.finishing or t.jit_write or scheduler.block_profile
                or getattr(scheduler.vm, 'pending_graphics', None) is not None):
            self.skips['state'] += 1
            return False
        if not scheduler.main.wait and scheduler._interactive():
            self.skips['foreground'] += 1
            return False
        # Do not wake the pool for a known short spinner. It still takes
        # its regular turn on the original engine, which refreshes the hint.
        shared = self.shared is not None
        mapped = shared and bool(self.shared.mappings)
        # With no peers left out, a spinner can wait for a running guest
        # to publish more work. Otherwise give the queued producer a turn.
        probe = mapped and len(scheduler.ready) < self.workers
        if mapped and t.parallel_spin and (not probe or t.spin_streak >= 2):
            self.spin_skips += 1
            return False
        # Do not pay for a fresh group on the strength of work completed
        # *before* a wait. Use this guest's ordinary FIFO turn to run the
        # wake path, including locks and any fresh services, until it has
        # either found more compute or stopped again.
        if mapped and t.probe_after_wait and not t.compute_ready:
            self.wake_turns += 1
            return False
        # A service-heavy pair should not throttle unrelated CPU jobs. In
        # a graphics workload, sample two long-running contexts even during
        # backoff. Every serial turn refreshes the estimate in either direction.
        busy = mapped and (t.compute_ready or t.parallel_blocks >= 4096 or probe)
        if not busy and self.tiny_groups >= 3 and self.cooldown:
            self.cooldown -= 1
            self.avoided_groups += 1
            return False
        pc = self._start(scheduler, t, pc, stop)
        if pc is None:
            self.skips['gate'] += 1
            return False
        # Many callers share one RET. Predict using its checked target,
        # never the import slot shared by unrelated continuations.
        if mapped and not (probe and t.parallel_spin) and self._short_start(pc):
            return False
        if self.cooldown and not busy:
            self.skips['cooldown'] += 1
            self.cooldown -= 1
            return False
        group = [(t, pc)]
        # Shared memory commits once. A peer may execute early without
        # moving its queue entry. Its exit or service is processed in turn.
        # Isolated snapshots must continue to commit a strict FIFO prefix.
        width = max(8, self.workers - 1) if shared else self.workers - 1
        reason = 'peerBusy'
        skipped = False
        # Keep short peers as alternatives until we know whether a long
        # current slice can be paired with other compute work. Inspect the
        # same bounded FIFO window, without moving any queue entries.
        prefer_long = mapped and not probe and t.parallel_blocks >= 4096
        short_slots = []
        partner = None
        for nxt in islice(scheduler.ready, width):
            if nxt is scheduler.main and not shared:
                reason = 'peerMain'
                break
            if nxt.wait or nxt.exited or nxt.jit_write or nxt.finishing or nxt.suspensions or nxt.parallel_done:
                reason = 'peerBusy'
            elif nxt.resume_object or nxt.resume_build:
                reason = 'peerResume'
            elif mapped and nxt.probe_after_wait and not nxt.compute_ready:
                self.wake_peers += 1
                reason = 'peerBusy'
            elif mapped and t.compute_ready != nxt.compute_ready:
                # Prefer confirmed work. Keep one long, ordinary continuation
                # as a last resort before a confirmed slice runs alone. No
                # pending SVC, ARC handoff or backoff is bypassed.
                if (partner is None and t.compute_ready and len(group) == 1
                        and nxt.parallel_blocks >= 16384 and not nxt.parallel_spin
                        and not nxt.parallel_service and not nxt.pending_return
                        and (start := self._start(scheduler, nxt, nxt.pc, stop)) is not None
                        and start != stop and not self._short_start(start)):
                    partner = (nxt, start)
                reason = 'peerBusy'
            elif mapped and nxt.parallel_spin and nxt.spin_streak >= 2:
                reason = 'peerBusy'
            elif mapped and not probe and (nxt.parallel_spin or self.cooldown and not nxt.compute_ready and nxt.parallel_blocks < 4096):
                reason = 'cooldown' if self.cooldown else 'peerBusy'
            elif len(group) == self.workers and nxt.parallel_blocks < 4096:
                continue
            elif (start := self._start(scheduler, nxt, nxt.pc, stop)) is None:
                reason = 'peerGate'
            elif mapped and not (probe and nxt.parallel_spin) and self._short_start(start):
                reason = 'peerBusy'
            else:
                if len(group) == self.workers:
                    # Only short slots keep the scan open. Drop the last
                    # such peer so the selected jobs remain in FIFO order.
                    group.pop(short_slots.pop())
                    self.long_selections += 1
                    skipped = True
                if prefer_long and 0 <= nxt.parallel_blocks < 4096:
                    short_slots.append(len(group))
                group.append((nxt, start))
                if len(group) == self.workers and not short_slots:
                    break
                continue
            if not shared:
                break
            skipped = True
        predicted = partner is not None and len(group) == 1
        if predicted:
            group.append(partner)
        if probe and len(group) < len(scheduler.ready)+1:
            # Capacity alone is insufficient. A suspended, service-bound
            # or already committed peer left out of the group forces native
            # YIELD to stop. Do not launch known short spinners in that case.
            if t.parallel_spin:
                self.partial_spins += 1
                return False
            active = [pair for pair in group if not pair[0].parallel_spin]
            if len(active) != len(group):
                self.partial_spins += len(group) - len(active)
                group = active
                skipped = True
        if len(group) < 2:
            if self.cooldown:
                self.cooldown -= 1
            self.skips[reason] += 1
            self.busy_peers += 1
            return False
        self.main_rounds += int(t is scheduler.main)
        begin = time.perf_counter_ns()
        uc = scheduler.vm.uc
        jobs = self._contexts(scheduler, group, stop)
        imports = self._imports(scheduler.vm)
        if self.shared:
            rows = self.shared.run(scheduler, imports, group, jobs, stop, micros)
            if rows is not None:
                self.rounds += 1
                self.committed += len(rows)
                if predicted:
                    self.long_partners += 1
                    self.long_matches += rows[1].blocks >= 4096 and not rows[1].yields
                self.bypasses += int(skipped and group[1][0] is not scheduler.ready[0])
                self._record(rows)
                self._publish_shared(scheduler, group, rows, stop)
                self.wall_ns += time.perf_counter_ns()-begin
                if (self.shared.mappings and sum(row.blocks for row in rows) < 4096
                        and any(row.imports.trapped for row in rows)
                        and not any(row.fault for row in rows)):
                    self.tiny_groups = min(6, self.tiny_groups+1)
                    self.cooldown = 1 << self.tiny_groups
                else:
                    self.tiny_groups = self.cooldown = 0
                    if sum(row.blocks for row in rows) < 4096 and not any(row.yields for row in rows):
                        self.cooldown = min(4, len(rows))
                return True
            # A non-prefix group is never eligible for speculative replay.
            if skipped or any(thread is scheduler.main for thread, _ in group[1:]):
                return False
        snap = Snapshot(scheduler.vm)
        futures = []
        try:
            for (thread, _), (ctx, start, resume) in zip(group, jobs, strict=True):
                dispatch = imports.worker(thread, scheduler) if imports is not None else None
                worker = Slice(snap, self.gate, self.page_limit, dispatch)
                futures.append(self.pool.submit(worker.execute, self.local, ctx, start, stop, micros, resume))
        finally:
            # Do not resume the parent while a worker can still read its memory.
            wait(futures)
        results = [f.result() for f in futures]
        self.rounds += 1
        dirty = set()
        accepted = []
        for (thread, pc), result in zip(group, results):
            # Preserve FIFO order even on failure. Every later thread must
            # start afresh after an uncommitted preceding slice.
            if result is None:
                break
            if (result.pc == pc and result.imports is not None and
                    pc in scheduler.vm.imports and not result.imports.calls()):
                break
            if not dirty.isdisjoint(result.reads):
                self.conflicts += 1
                break
            for base, data in result.changes.items():
                uc.mem_write(base, data)
            dirty.update(result.changes)
            if thread is t:
                uc.context_restore(result.context)
            else:
                thread.resume_value = None
                thread.pc = result.pc
                thread.context = result.context
                thread.parallel_done = True
            if result.imports is not None:
                self.import_calls += result.imports.publish(scheduler.vm)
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
