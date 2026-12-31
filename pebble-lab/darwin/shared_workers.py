"""Experimental resident ARM64 workers with a common native RAM view.

Only the scheduler can construct or refresh a view. The parent is parked
for ordinary groups. An MTTCG caller can also run beside compute-only
views with synchronous map and service barriers. Services, mapping changes, Objective-C,
Metal and wait queues stay on the parent. Shared CPUs may transition
published pthread owner words atomically. A worker never owns RAM.
"""
from array import array
from bisect import bisect_left, insort
from concurrent.futures import ThreadPoolExecutor, wait
import ctypes as ct
from dataclasses import dataclass
from itertools import chain
import time

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0
from unicorn.unicorn_py3.unicorn import uclib

from guest_regions import intersecting
from image import require
from parallel_imports import WorkerHook
from host_cpu import place_worker, worker_sets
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
    hint = getattr(uclib, 'congeal_generation_hint_v1', None)
    if hint:
        hint.argtypes = [p]
        hint.restype = q
    text = getattr(uclib, 'congeal_worker_text_v1', None)
    if text:
        text.argtypes = [p]
        text.restype = i
    fault = getattr(uclib, 'congeal_touch_v1', None)
    if fault:
        fault.argtypes = [p, ct.POINTER(q)]
        fault.restype = i
    sync = getattr(uclib, 'congeal_sync_v2', None)
    if sync is not None:
        sync.argtypes = [p, p, q, q, ct.POINTER(q), i]
        sync.restype = i


def buffers_idle(vm, metal):
    encoder = getattr(vm, 'encoder', None)
    return (hasattr(uclib, 'congeal_sync_v2') and
            getattr(vm, 'pending_graphics', None) is None and
            getattr(metal, '_transfer', None) is None and
            getattr(encoder, '_presenting', None) is None and
            getattr(encoder, 'readback_executor', None) is None)


@dataclass(frozen=True)
class _Ranges:
    """A validated disjoint set ordered by start address, with a lookup by token."""
    spans: list
    by_token: dict

    @classmethod
    def checked(cls, source, limit, changed, prior):
        if prior is None:
            spans = sorted((lo, hi, key) for key, (lo, hi) in source.items())
            end = 0
            for lo, hi, _ in spans:
                if lo < end or hi <= lo or hi > limit:
                    return None
                end = hi
            return cls(spans, source.copy())

        # Only called for an unbroken MetalABI journal against this exact
        # heap. Remove *all* old extents first, allowing two slots to swap.
        # Never edit a published snapshot on a failed refresh.
        spans = prior.spans.copy()
        by_token = prior.by_token.copy()
        for key in changed:
            old = by_token.pop(key, None)
            if old:
                spans.pop(bisect_left(spans, (*old, key)))
        for key in changed:
            if key not in source:
                continue
            lo, hi = source[key]
            pos = bisect_left(spans, (lo,))
            if (not 0 <= lo < hi <= limit or pos and lo < spans[pos-1][1]
                    or pos < len(spans) and hi > spans[pos][0]):
                return None
            spans.insert(pos, (lo, hi, key))
            by_token[key] = (lo, hi)
        return cls(spans, by_token) if len(by_token) == len(source) else None


@dataclass(frozen=True)
class _BufferIndex:
    rows: dict
    owners: dict
    hosts: object = None
    heaps: dict = None
    guest: tuple = ()
    ranged: bool = False


def _buffer_index(vm, previous=None, edits=None):
    """Validate storage identities, every visible heap and all host ranges."""
    metal = getattr(vm, 'metal_abi', None)
    if not metal:
        return (), _BufferIndex({}, {})
    rows, owners = ({}, {}) if previous is None else (previous.rows.copy(), previous.owners.copy())
    placements = getattr(metal, 'placements', {})
    targets = metal.buffers if previous is None else set(edits)
    # Large batches are cheaper to rebuild. Only an unchanged journal
    # owner and a previously accepted set can supply the old boundaries.
    delta = previous is not None and previous.hosts is not None and len(targets) <= 32
    if delta:
        guest = list(previous.guest)
        host_spans = previous.hosts.by_token.copy()
    else:
        guest, host_spans = None, {}
    for ptr in targets:
        entry = metal.buffers.get(ptr)
        owners.pop(ptr, None)
        if not entry or not entry.get('address'):
            rows.pop(ptr, None)
            continue
        row = entry.get('_worker_mapping')
        if (not row or row[:2] != (entry['address'], entry['size']) or
                not entry.get('handle') or
                entry.get('_worker_storage') != (entry['handle'], entry.get('staging')) or
                entry.get('localSharedDevice') or entry.get('borrowed')):
            return None, None
        owner = placements.get(ptr)
        record = entry.get('_worker_heap')
        if owner is not None or record is not None:
            if not owner or not record or entry.get('staging') or owner not in metal.heaps:
                return None, None
            span = vm.handle(owner, 'MTLHeap')['ranges'].get(ptr)
            if (not span or span[0] % metal.page_size or row[1] % metal.page_size or
                    span[1]-span[0] < row[1] or record != (owner, metal.heaps[owner], span)):
                return None, None
            owners[ptr] = owner
        rows[ptr] = row
    if not rows:
        return (), _BufferIndex(rows, owners)
    if len(rows) > 4096 or not buffers_idle(vm, metal):
        return None, None
    heaps = {}
    for owner in set(owners.values()):
        desc = vm.handle(owner, 'MTLHeap')
        if desc.get('storageMode') != 0:
            return None, None
        # Include placements without a CPU mapping. A new unmapped texture
        # can alias an old visible buffer even if the view count is unchanged.
        source = desc['ranges']
        old = previous.heaps.get(owner) if delta else None
        prior = None
        if old and old[0] is source and old[1:3] == (metal.heaps[owner], desc['size']):
            prior = old[3]
        ranges = _Ranges.checked(source, desc['size'], targets, prior)
        if ranges is None:
            return None, None
        heaps[owner] = (source, metal.heaps[owner], desc['size'], ranges)
    for ptr in targets if delta else rows:
        if delta:
            old = previous.rows.get(ptr)
            if old is not None:
                guest.pop(bisect_left(guest, old))
                del host_spans[ptr]
            if ptr not in rows:
                continue
            insort(guest, rows[ptr])
        _, length, host = rows[ptr]
        if not host or host & 15:
            return None, None
        host_spans[ptr] = host, host+length
    hosts = _Ranges.checked(host_spans, (1 << 64) - 1, targets, previous.hosts if delta else None)
    if hosts is None:
        return None, None
    mappings = tuple(guest if delta else sorted(rows.values()))
    return mappings, _BufferIndex(rows, owners, hosts, heaps, mappings, delta)


def buffer_views(vm):
    """Validate a complete view without consulting the worker cache."""
    return _buffer_index(vm)[0]


def _pack(mappings):
    if mappings:
        # ctypes keeps the writable array alive for native sync.
        words = array('Q', chain.from_iterable(mappings))
        return (ct.c_uint64*len(words)).from_buffer(words)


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
    fault: tuple | None = None


def pending_access(view, error):
    """Record a precise data abort. No mapping changes while peers run."""
    read = getattr(uclib, 'congeal_touch_v1', None)
    address = ct.c_uint64()
    if read and error in (u.UC_ERR_READ_UNMAPPED, u.UC_ERR_WRITE_UNMAPPED):
        tag = read(view.uc._uch, ct.byref(address))
        mode = 1 if error == u.UC_ERR_READ_UNMAPPED else 2
        if tag & 255 == mode and tag >> 8 in (1, 2, 4, 8):
            return error, address.value, tag >> 8, mode
    raise u.UcError(error)


def resolve_access(vm, sparse, outcome):
    """Only retry a complete, aligned, single-access ARM64 instruction.

    An STP, a vector structure store or a split access might already have
    written part of its destination. A simple load/store has no such prefix.
    Check the encoded address against the stopped registers as well.
    """
    error, address, size, mode = outcome.fault
    if sparse is None or address % size or not sparse.contains(address, size):
        raise u.UcError(error)
    ctx, pc = outcome.context, outcome.pc
    if pc & 3 or not any(lo <= pc and hi >= pc+3 and prot == 5
                         for lo, hi, prot in intersecting(vm.uc, pc, pc+4)):
        raise u.UcError(error)
    from unicorn.arm64_const import UC_ARM64_REG_FP, UC_ARM64_REG_LR, UC_ARM64_REG_SP
    ins = int.from_bytes(vm.uc.mem_read(pc, 4), 'little')
    rn = (ins >> 5) & 31
    base = ctx.reg_read(X0+rn if rn < 29 else (UC_ARM64_REG_FP, UC_ARM64_REG_LR, UC_ARM64_REG_SP)[rn-29])
    opc = (ins >> 22) & 3
    if (ins >> 30) != size.bit_length()-1 or opc != (mode == 1):
        raise u.UcError(error)
    if ins & 0x3b000000 == 0x39000000:  # LDR / STR, unsigned immediate
        base += ((ins >> 10) & 4095) * size
    elif ins & 0x3b200c00 == 0x38000000:  # LDUR / STUR, signed immediate
        base += (((ins >> 12) + 256) & 511) - 256
    else:
        raise u.UcError(error)
    if address != base or not sparse.touch(address, size, mode):
        raise u.UcError(error)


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
        # Register only on a fresh CPU, after validating every mapping.
        # A changed executable generation retires the view and its TBs.
        register = getattr(uclib, 'congeal_worker_text_v1', None)
        self.linked_text = register(uc._uch) if register else 0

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
            fault = None
            try:
                clock.run(uc, pc, stop, micros, hints=True)
            except u.UcError as exc:
                if clock.state.status or clock.state.stopped_at or dispatch.trapped:
                    raise
                fault = pending_access(self, exc.errno)
            cpu = time.thread_time_ns()-cpu
            end = time.perf_counter_ns()
            require(not dispatch.failed, 'invalid shared ARM64 service trap')
            return Outcome(uc.context_save(), uc.reg_read(PC), start, end, cpu,
                           clock.blocks-before, dispatch, clock.yields-y0, fault)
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
        self.linked_text = []
        self.locations = {}
        self.reused_engines = self.moved_jobs = 0
        self.fresh = self.deferred_syncs = 0
        self.group_end = ct.c_uint32(1)
        self.generation = None
        self.disabled = False
        self.mappings = ()
        self.sparse_rounds = self.sparse_touches = self.data_rounds = 0
        self.jit_key = None
        self.jit_rounds = self.jit_retires = self.jit_checks = 0
        self.heap_rounds = self.heap_peak = self.heap_views = self.table_hits = self.table_updates = 0
        self.range_updates = 0
        self.table_key = self.table = self.index = self.edits = None
        self.buffer_rounds = self.buffer_slices = self.buffer_peak = 0
        self.arc_slices = 0
        self.rebuilds = self.refreshes = self.rounds = self.slices = self.yields = self.fallbacks = 0
        self.blocks = self.build_ns = self.close_ns = self.parallel_closes = 0
        self.rejections = {}
        self.last_rejection = None
        # Fallback workers are private to this guest and exit with it.
        self.executor = ThreadPoolExecutor(count, thread_name_prefix='congeal-ram',
                                           initializer=place_worker, initargs=(worker_sets(),))

    def close(self):
        if self.disabled and not self.views and not (self.pool and self.pool.handle):
            self.executor.shutdown(wait=True)
            return
        self.disabled = True
        begin = time.perf_counter_ns()
        if self.pool:
            self.pool.close()
        try:
            self.clear()
        finally:
            self.executor.shutdown(wait=True)
            self.close_ns += time.perf_counter_ns() - begin

    def clear(self):
        # All lanes have joined. Native engines have private translation
        # caches and C hook cookies, and only borrow the parked parent's
        # backing. Keep the parent alive until every private release returns.
        # Python callback workers retain the original serial destruction.
        if self.pool and len(self.views) > 1 and self.rounds:
            jobs = []
            try:
                for view in self.views[1:]:
                    jobs.append(self.executor.submit(view.close))
                self.views[0].close()
            finally:
                wait(jobs)
            for job in jobs:
                job.result()
            self.parallel_closes += len(self.views)
        else:
            for view in self.views:
                view.close()
        self.views.clear()
        self.locations.clear()
        self.fresh = 0
        self.generation = self.jit_key = None
        self.table_key = self.table = self.index = self.edits = None

    def report(self):
        return dict(sharedRounds=self.rounds, sharedSlices=self.slices, pendingArcSlices=self.arc_slices,
                    sparseRounds=self.sparse_rounds, sparseTouches=self.sparse_touches,
                    dispatchDataRounds=self.data_rounds,
                    jitRounds=self.jit_rounds, jitRetirements=self.jit_retires, jitChecks=self.jit_checks,
                    mappedHeapRounds=self.heap_rounds, peakHeapMappings=self.heap_peak,
                    reusedBufferTables=self.table_hits, updatedBufferTables=self.table_updates,
                    incrementalRangeChecks=self.range_updates,
                    mappedRounds=self.buffer_rounds, mappedSlices=self.buffer_slices,
                    peakSharedMappings=self.buffer_peak, nativeRounds=self.pool.rounds if self.pool else 0,
                    nativeTraps=self.pool.traps if self.pool else 0,
                    parallelRefreshes=self.pool.refreshes if self.pool else 0,
                    parallelRefreshViews=self.pool.refresh_views if self.pool else 0,
                    refreshNanoseconds=self.pool.refresh_ns if self.pool else 0,
                    refreshOverlapNanoseconds=self.pool.refresh_overlap_ns if self.pool else 0,
                    nativeWorkerPreferences=self.pool.placed if self.pool else 0,
                    privateWorkerCPUNanoseconds=self.pool.worker_times() if self.pool else [],
                    workerTextRegions=self.linked_text.copy(),
                    sameEngineSlices=self.reused_engines, reassignedSlices=self.moved_jobs,
                    sharedRebuilds=self.rebuilds, sharedRefreshes=self.refreshes, sharedHints=self.yields,
                    deferredViewSyncs=self.deferred_syncs,
                    sharedFallbacks=self.fallbacks, sharedFallbackReasons=dict(self.rejections),
                    sharedBlocks=self.blocks,
                    parallelViewCloses=self.parallel_closes, sharedCloseNanoseconds=self.close_ns,
                    sharedBuildSeconds=round(self.build_ns/1e9, 6))

    def _reject(self, reason):
        # Only run() counts an actual scheduling attempt. A direct probe of
        # prepare() must not change the published fallback totals.
        self.last_rejection = reason
        return False

    def _jit_snapshot(self, vm, generation):
        """Bind the view to the complete, sealed guest JIT and its flush epoch."""
        system = vm.extension
        if not getattr(system, 'guest_jit', False):
            return None
        if not system.jit_ranges or system.threads.current.jit_write:
            return False
        # No mapping edits or instruction invalidations can occur in a
        # worker. A write-protect request traps before changing any page.
        spans = tuple((p, system.mapped.get(p, 0)) for p in sorted(system.jit_ranges))
        key = (system, system.jit_flushes, spans)
        if generation == self.generation and self.jit_key == key:
            return key
        self.jit_checks += 1
        for base, size in spans:
            if (not size or (base | size) & 16383 or
                    intersecting(vm.uc, base, base+size) != [(base, base+size-1, 5)]):
                return False
        return key

    def warm_lanes(self, vm):
        """Cheap scheduling hint only. prepare() still validates every view."""
        # The commit SVC is still active here. The authoritative API
        # intentionally returns zero until the parent has stopped.
        hint = getattr(uclib, 'congeal_generation_hint_v1', uclib.congeal_generation_v1)
        if (self.fresh < 2 or self.generation is None or self.table_key is None
                or self.table_key[0] is not getattr(vm, 'metal_abi', None)
                or self.table_key[1] != getattr(vm.metal_abi, 'worker_epoch', None)
                or self.generation != hint(vm.uc._uch)):
            return 0
        # Lane zero is reserved for the Vulkan wait.
        return self.fresh - 1

    def _refresh(self, generation, buffers, count):
        limit = min(count, len(self.views))
        if self.pool and self.pool.refresh_api and limit - self.fresh >= 2:
            return self.pool.refresh(self.views, self.fresh, limit, generation, buffers)
        return all(view.sync(generation, buffers) for view in self.views[self.fresh:limit])

    def prepare(self, vm, spec, count):
        self.last_rejection = None
        if not spec or self.disabled:
            return self._reject('disabled' if self.disabled else 'imports')
        parent = vm.uc
        if self.views and self.views[0].parent is not parent:
            return self._reject('identity')
        # External mappings require an exact proof of origin on every
        # refresh. Do not enter shared memory during asynchronous work.
        if getattr(vm, 'pending_graphics', None) is not None:
            return self._reject('graphics')
        if getattr(vm.extension, 'borrowed', None):
            # Dispatch owns ordinary guest RAM. Only the parked parent can
            # release it. Check all loans even on a cached mapping generation.
            # A Metal no-copy loan or an unknown owner still excludes the group.
            data = getattr(vm.extension, 'dispatch_data', None)
            if data is None or not data.owns_loans(vm.extension):
                return self._reject('borrowed')
        if getattr(vm.extension, 'sparse', None) is not None and not hasattr(uclib, 'congeal_touch_v1'):
            return self._reject('sparse')
        if getattr(vm, 'stack_bounds_address', GATE+0xb000) not in (None, GATE+0xb000):
            return self._reject('stackBounds')
        if getattr(vm, 'stack_bounds_address', None) and self.generation is None:
            cell = getattr(uclib, 'congeal_stack_cell_v1', None)
            if cell is not None:
                cell.argtypes = [ct.c_void_p, ct.c_uint64]
                cell.restype = ct.c_int
                require(cell(parent._uch, GATE+0xb000), 'cannot isolate stack bounds')
        generation = uclib.congeal_generation_v1(parent._uch)
        if not generation:
            return self._reject('generation')
        key = self._jit_snapshot(vm, generation)
        if key is False:
            return self._reject('guestJit')
        if self.views and key != self.jit_key:
            # An explicit sys_icache_invalidate can leave every mapping
            # untouched. Never let translated code survive this change.
            self.clear()
            self.jit_retires += 1
        # Only MetalABI maintains a revision covering every exposed view,
        # including placement changes without an address-space edit. Always
        # recheck asynchronous operations. Native sync independently checks
        # the underlying host pointers on each CPU mapping generation.
        metal = getattr(vm, 'metal_abi', None)
        epoch = getattr(metal, 'worker_epoch', None)
        reuse = (epoch is not None and self.table_key is not None and
                 self.table_key[0] is metal and self.table_key[1] == epoch)
        if reuse:
            if self.mappings and not buffers_idle(vm, metal):
                return self._reject('busyBuffers')
            mappings, buffers, index = self.mappings, self.table, self.index
            self.table_hits += 1
        else:
            # Consume only an unbroken sequence from this exact MetalABI
            # instance. Never mutate a published index on a rejected refresh.
            incremental = (self.edits is not None and self.table_key is not None and
                           self.table_key[0] is metal and self.edits is metal._worker_edits and
                           epoch == self.table_key[1] + len(self.edits))
            mappings, index = _buffer_index(vm, self.index if incremental else None, self.edits)
            if mappings is None:
                return self._reject('bufferViews' if buffers_idle(vm, metal) else 'busyBuffers')
            if self.generation == generation and self.mappings != mappings:
                return self._reject('changedMappings')
            buffers = self.table if self.table_key and mappings == self.mappings else _pack(mappings)
        if self.generation == generation:
            if self.mappings != mappings:
                return self._reject('identity')
            if reuse and self.fresh >= count:
                return True
        begin = time.perf_counter_ns()
        try:
            if self.generation != generation:
                if not any(start == GATE and end == GATE+65535 and mode == 5
                           for start, end, mode in intersecting(parent, GATE, GATE+65536)):
                    return self._reject('gate')
                self.fresh = 0
            # Every submission uses a prefix of the pool. The engine also
            # rejects stale views at emu_start. Refresh a parked lane only
            # when it re-enters the prefix, even on an unchanged generation.
            if not self.views or not self._refresh(generation, buffers, count):
                self.clear()
                self.rebuilds += 1
            elif self.generation != generation:
                # Only a successful in-place sync is a refresh. Replacing
                # every view after an executable edit defers no stale CPUs.
                self.refreshes += 1
                self.deferred_syncs += max(0, len(self.views)-count)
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
                if not self.views:
                    # Final counters are read after close() releases the CPUs.
                    self.linked_text.clear()
                self.views.append(View(parent, spec, generation, self.group_end, self.pool, buffers))
                self.linked_text.append(self.views[-1].linked_text)
            self.fresh = max(self.fresh, count)
        except UnsupportedView:
            self.clear()
            self.disabled = True
            return self._reject('unsupportedView')
        finally:
            self.build_ns += time.perf_counter_ns()-begin
        self.jit_key = key
        if not reuse or self.table_key is None:
            # Publish the cache key only after a full successful refresh.
            self.table_key = (metal, epoch) if epoch is not None else None
            self.table = buffers
            self.index = index
            self.heap_views = len(index.owners)
            self.range_updates += int(not reuse and index.ranged)
            self.table_updates += int(not reuse and incremental)
            self.edits = None
            if epoch is not None and hasattr(metal, '_worker_edits'):
                metal._worker_edits = self.edits = []
        return True

    def _placement(self, group):
        """Select a permutation of the synchronized prefix, in guest order."""
        count = len(group)
        free = (1 << count) - 1
        slots = [-1] * count
        for i, (thread, _) in enumerate(group):
            lane = self.locations.get(thread.ident)
            if lane is not None and free & (1 << lane):
                free ^= 1 << lane
                slots[i] = lane
                self.reused_engines += 1
        if free:
            for i, lane in enumerate(slots):
                if lane == -1:
                    slots[i] = (free & -free).bit_length() - 1
                    free &= free - 1
        return slots

    def run(self, scheduler, spec, group, jobs, stop, micros, *, submission=None, caller=None):
        # Prepare the complete group first. No fallback or replay is safe
        # after even one CPU has entered shared guest memory.
        writer = any(getattr(t, 'jit_write', False) for t, _ in group)
        base = int(submission is not None or caller is not None)
        if writer or not self.prepare(scheduler.vm, spec, len(group)+base):
            if base:
                # Failed preflight leaves the command on the ordinary wait.
                return
            reason = 'jitWriter' if writer else self.last_rejection or 'unknown'
            self.rejections[reason] = self.rejections.get(reason, 0) + 1
            self.fallbacks += 1
            return
        bounds = getattr(scheduler.vm, 'stack_bounds_address', None)
        # Keep an engine and its code cache on the same native lane.
        # Reserve previous placements before filling gaps in queue order.
        if base:
            if not self.pool or (submission is not None and not self.pool.guarded):
                return
            # The submitter needs the original thread for backend TLS.
            # Skip the parent's lane and retain each private engine's cache.
            slots = list(range(len(group)))
        else:
            slots = self._placement(group)
        requests = [None] * len(group)
        waiting = spec.waiting_conditions(scheduler) if caller is None else None
        byrefs = spec.byref_snapshot(scheduler.vm) if caller is None else None
        # Submission-wait groups may still have GPU work in flight.
        # Ordinary groups share a single, bounded reservation budget.
        budget = scheduler.vm.native_gate.placement_budget() if not base and spec.allow_pools else None
        for (thread, _), (ctx, pc, resume), lane in zip(group, jobs, slots, strict=True):
            view = self.views[lane+base]
            limits = (thread.stack, thread.stack+thread.size) if bounds else None
            dispatch = (spec.compute_worker(thread, scheduler) if caller is not None
                        else spec.worker(thread, scheduler, shared=True, waiting=waiting))
            if budget is not None:
                dispatch.allow_placements(budget)
            if waiting is not None and waiting[0]:
                dispatch.state.wake_group = ct.addressof(self.group_end)
            if byrefs is not None:
                dispatch.state.byrefs = byrefs
            requests[lane] = (view, ctx, pc, resume, dispatch, limits)
        self.group_end.value = int(caller is not None or len(group) < len(scheduler.ready)+1)
        if caller is not None:
            outcomes = self.pool.run(requests, stop, micros, Outcome, caller=caller)
        elif base:
            outcomes = self.pool.run(requests, stop, micros, Outcome, submission)
        elif self.pool:
            outcomes = self.pool.run(requests, stop, micros, Outcome)
        else:
            outcomes = self._threaded(requests, stop, micros)
        # The parent must still resolve faults and publish outcomes in the
        # original scheduler order, including a trapped SVC on a moved job.
        outcomes = [outcomes[lane] for lane in slots]
        for i, ((thread, _), lane) in enumerate(zip(group, slots)):
            self.locations[thread.ident] = lane+base
            if not base:
                self.moved_jobs += lane != i
        if len(self.locations) > 128:
            self.locations = {tid: lane for tid, lane in self.locations.items() if tid in scheduler.threads}
        spec.deliver_notifications(scheduler, waiting)
        if byrefs is not None:
            # The real wait queues and block table stayed frozen throughout.
            cells = scheduler.vm.callbacks.byrefs
            for i in range(byrefs[0]):
                cells[byrefs[1+2*i]] = byrefs[2+2*i]
        # Only here is every engine stopped. A successful first touch
        # advances the mapping generation before the next group starts.
        sparse = getattr(scheduler.vm.extension, 'sparse', None)
        if sparse is not None and not base:
            self.sparse_rounds += 1
        for outcome in outcomes:
            if outcome.fault:
                resolve_access(scheduler.vm, sparse, outcome)
                self.sparse_touches += 1
        if base:
            # Service windows and single-peer waits have their own accounting.
            return outcomes
        self.rounds += 1
        if getattr(scheduler.vm.extension, 'borrowed', None):
            self.data_rounds += 1
        if self.jit_key is not None:
            self.jit_rounds += 1
        self.slices += len(outcomes)
        self.arc_slices += sum(not row.imports.state.enabled for row in outcomes)
        if self.mappings:
            self.buffer_rounds += 1
            self.buffer_slices += len(outcomes)
            self.buffer_peak = max(self.buffer_peak, len(self.mappings))
            if self.heap_views:
                self.heap_rounds += 1
                self.heap_peak = max(self.heap_peak, self.heap_views)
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
