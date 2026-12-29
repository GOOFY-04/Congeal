"""Experimental resident ARM64 workers with a common native RAM view.

Only the scheduler can construct or refresh a view. The parent is parked
while register contexts execute. Services, mapping changes, Objective-C,
Metal and lock ownership stay on the parent. A worker never owns RAM.
"""
from concurrent.futures import ThreadPoolExecutor, wait
import ctypes as ct
from dataclasses import dataclass
import time

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0
from unicorn.unicorn_py3.unicorn import uclib

from guest_regions import intersecting
from image import require
from parallel_imports import WorkerHook
from runtime import GATE
from slice_clock import SliceClock, publish_bounds


def bind():
    """Require the matching vector engine and never use emulated atomics."""
    p, q, i = ct.c_void_p, ct.c_uint64, ct.c_uint
    for name, result, args in [('congeal_generation_v1', q, [p]),
                               ('congeal_worker_v1', i, [p]),
                               ('congeal_group_v1', i, [p, ct.POINTER(ct.c_uint32)]),
                               ('congeal_sync_v1', i, [p, p, q, q])]:
        function = getattr(uclib, name, None)
        require(function is not None, 'shared workers require an updated vector engine')
        function.restype = result
        function.argtypes = args
    sync = getattr(uclib, 'congeal_sync_v2', None)
    if sync is not None:
        sync.argtypes = [p, p, q, q, ct.POINTER(q), i]
        sync.restype = i


def buffer_views(vm):
    """Return a sorted, host-only identity table or reject the entire view."""
    metal = getattr(vm, 'metal_abi', None)
    if not metal:
        return ()
    rows = []
    for entry in metal.buffers.values():
        if not entry.get('address'):
            continue
        row = entry.get('_worker_mapping')
        if (not row or row[:2] != (entry['address'], entry['size']) or
                not entry.get('handle') or
                entry.get('_worker_storage') != (entry['handle'], entry.get('staging')) or
                entry.get('localSharedDevice') or entry.get('borrowed')):
            return None
        rows.append(row)
    if not rows:
        return ()
    encoder = getattr(vm, 'encoder', None)
    if (not hasattr(uclib, 'congeal_sync_v2') or len(rows) > 4096 or
            getattr(vm, 'pending_graphics', None) is not None or
            getattr(metal, '_transfer', None) is not None or
            getattr(encoder, '_presenting', None) is not None or
            getattr(encoder, 'readback_executor', None) is not None):
        return None
    # Heap aliasing and duplicate host ranges would break the one-to-one
    # backing assumption. Adjacent suballocations are permitted.
    end = 0
    for _, length, host in sorted(rows, key=lambda row: row[2]):
        if host < end or not length or not host or host & 15 or host+length >= 1 << 64:
            return None
        end = host+length
    return tuple(sorted(rows))


@dataclass
class Outcome:
    context: object
    pc: int
    start: int
    end: int
    cpu_ns: int
    blocks: int
    imports: object
    yields: int


class View:
    """Resident per-lane engine. No worker may enter a stale mapping."""

    def __init__(self, parent, spec, generation, group_end, pool=None, buffers=None):
        self.parent = parent
        self.generation = None
        uc = self.uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        uc.ctl_set_cpu_model(parent.ctl_get_cpu_model())
        require(uc.ctl_get_page_size() == parent.ctl_get_page_size(), 'shared page mismatch')
        require(uclib.congeal_worker_v1(uc._uch), 'shared ARM64 atomics unavailable')
        uc._congeal_group_end = group_end
        require(uclib.congeal_group_v1(uc._uch, ct.byref(group_end)), 'shared stop word unavailable')
        self.clock = SliceClock(uc)
        self.hook = WorkerHook(uc, spec, lane=pool.cookie(uc) if pool else None)
        if pool:
            # uc_hook_add keeps a raw pointer. The cookie must also survive
            # a retired View when a diagnostic still references the CPU.
            uc._congeal_worker_cookie = self.hook.lane
        # The host rewrites the stack-bound words at every context switch.
        # The helper code and its bounds are the only private mapping here.
        uc.mem_map(GATE, 65536, 5)
        uc.mem_write(GATE, bytes(parent.mem_read(GATE, 65536)))
        if not self.sync(generation, buffers):
            self.close()
            raise UnsupportedView

    def sync(self, generation, buffers=None):
        if generation != self.generation:
            args = self.uc._uch, self.parent._uch, generation, GATE
            if buffers is not None:
                ok = uclib.congeal_sync_v2(*args, buffers, len(buffers)//3)
            else:
                ok = uclib.congeal_sync_v1(*args)
            if not ok:
                return False
            self.generation = generation
        return True

    def close(self):
        # Break the callback reference cycle before dropping this CPU.
        self.hook.callback = None
        self.hook = self.uc = None

    def map_word(self, uc, address):
        # All permitted pages are already mapped. A transfer miss requires
        # the standard import service.
        return False

    def execute(self, ctx, pc, resume, stop, micros, dispatch, bounds):
        uc, clock = self.uc, self.clock
        uc.context_restore(ctx)
        if resume is not None:
            uc.reg_write(X0, resume)
        if bounds:
            publish_bounds(uc, GATE+0xb000, *bounds)
        dispatch.attach(self.hook, self, self)
        try:
            before, y0 = clock.blocks, clock.yields
            start = time.perf_counter_ns()
            cpu = time.thread_time_ns()
            # A simultaneously running peer can satisfy a spin barrier
            # without a trip through the serial scheduler.
            clock.run(uc, pc, stop, micros, hints=True)
            cpu = time.thread_time_ns()-cpu
            end = time.perf_counter_ns()
            require(not dispatch.failed, 'invalid shared ARM64 service trap')
            return Outcome(uc.context_save(), uc.reg_read(PC), start, end, cpu,
                           clock.blocks-before, dispatch, clock.yields-y0)
        finally:
            dispatch.detach(self.hook)


class UnsupportedView(Exception):
    pass


class SharedWorkers:
    """Host views are valid only during a parked scheduler epoch."""

    def __init__(self, count, *, native=True):
        bind()
        self.native = native
        self.pool = None
        self.count = count
        self.views = []
        self.group_end = ct.c_uint32(1)
        self.generation = None
        self.disabled = False
        self.mappings = ()
        self.buffer_rounds = self.buffer_slices = self.buffer_peak = 0
        self.rebuilds = self.refreshes = self.rounds = self.slices = self.yields = self.fallbacks = 0
        self.blocks = self.build_ns = 0
        self.executor = ThreadPoolExecutor(count, thread_name_prefix='congeal-ram')

    def close(self):
        self.disabled = True
        if self.pool:
            self.pool.close()
        self.executor.shutdown(wait=True)
        self.clear()

    def clear(self):
        for view in self.views:
            view.close()
        self.views.clear()

    def report(self):
        return dict(sharedRounds=self.rounds, sharedSlices=self.slices,
                    mappedRounds=self.buffer_rounds, mappedSlices=self.buffer_slices,
                    peakSharedMappings=self.buffer_peak, nativeRounds=self.pool.rounds if self.pool else 0,
                    nativeTraps=self.pool.traps if self.pool else 0,
                    sharedRebuilds=self.rebuilds, sharedRefreshes=self.refreshes, sharedHints=self.yields,
                    sharedFallbacks=self.fallbacks, sharedBlocks=self.blocks,
                    sharedBuildSeconds=round(self.build_ns/1e9, 6))

    def prepare(self, vm, spec, count):
        if not spec or self.disabled:
            return False
        parent = vm.uc
        # External mappings require an exact proof of origin on every
        # refresh. Do not enter shared memory during asynchronous work.
        if (getattr(vm, 'pending_graphics', None) is not None or
                getattr(vm.extension, 'guest_jit', False) or
                getattr(vm.extension, 'borrowed', None) or
                getattr(vm.extension, 'sparse', None) is not None or
                getattr(vm, 'stack_bounds_address', GATE+0xb000) not in (None, GATE+0xb000)):
            return False
        if getattr(vm, 'stack_bounds_address', None) and self.generation is None:
            cell = getattr(uclib, 'congeal_stack_cell_v1', None)
            if cell is not None:
                cell.argtypes = [ct.c_void_p, ct.c_uint64]
                cell.restype = ct.c_int
                require(cell(parent._uch, GATE+0xb000), 'cannot isolate stack bounds')
        generation = uclib.congeal_generation_v1(parent._uch)
        if not generation:
            return False
        mappings = buffer_views(vm)
        if mappings is None:
            return False
        if self.generation == generation:
            if self.mappings != mappings or (self.views and self.views[0].parent is not parent):
                return False
            if len(self.views) >= count:
                return True
        buffers = ((ct.c_uint64*(len(mappings)*3))(*(n for row in mappings for n in row))
                   if mappings else None)
        begin = time.perf_counter_ns()
        try:
            if self.generation != generation:
                if not any(start == GATE and end == GATE+65535 and mode == 5
                           for start, end, mode in intersecting(parent, GATE, GATE+65536)):
                    return False
                if self.views and all(view.sync(generation, buffers) for view in self.views):
                    self.refreshes += 1
                else:
                    self.clear()
                    self.rebuilds += 1
                self.generation = generation
                self.mappings = mappings
            if self.native and self.pool is None:
                from shared_pool import NativePool
                pool = NativePool(self.count)
                if pool.handle:
                    self.pool = pool
                else:
                    self.native = False
            while len(self.views) < count:
                self.views.append(View(parent, spec, generation, self.group_end, self.pool, buffers))
        except UnsupportedView:
            self.clear()
            self.disabled = True
            return False
        finally:
            self.build_ns += time.perf_counter_ns()-begin
        return True

    def run(self, scheduler, spec, group, jobs, stop, micros):
        # Prepare the complete group first. No fallback or replay is safe
        # after even one CPU has entered shared guest memory.
        if not all(not t.pending_return for t, _ in group) or not self.prepare(scheduler.vm, spec, len(group)):
            self.fallbacks += 1
            return
        bounds = getattr(scheduler.vm, 'stack_bounds_address', None)
        requests = []
        for (thread, _), (ctx, pc, resume), view in zip(group, jobs, self.views):
            limits = (thread.stack, thread.stack+thread.size) if bounds else None
            requests.append((view, ctx, pc, resume, spec.worker(thread, scheduler, shared=True), limits))
        self.group_end.value = int(len(group) < len(scheduler.ready)+1)
        if self.pool:
            outcomes = self.pool.run(requests, stop, micros, Outcome)
        else:
            outcomes = self._threaded(requests, stop, micros)
        self.rounds += 1
        self.slices += len(outcomes)
        if self.mappings:
            self.buffer_rounds += 1
            self.buffer_slices += len(outcomes)
            self.buffer_peak = max(self.buffer_peak, len(self.mappings))
        self.yields += sum(row.yields for row in outcomes)
        self.blocks += sum(row.blocks for row in outcomes)
        return outcomes

    def _threaded(self, requests, stop, micros):
        futures = []
        try:
            for view, ctx, pc, resume, dispatch, limits in requests:
                futures.append(self.executor.submit(view.execute, ctx, pc, resume, stop, micros, dispatch, limits))
        finally:
            wait(futures)
        return [job.result() for job in futures]
